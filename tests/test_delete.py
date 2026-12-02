"""``onedrive_delete`` (M5, D30–D33): Papierkorb, Sperren, Ordnerinhalt in der Vorschau, Bindung an den Stand,
If-Match, Tageslimit, Audit-Log."""

from __future__ import annotations

import asyncio
import json
from http import HTTPStatus
from typing import Any

import pytest
from aiohttp import ClientError
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.onedrive_mcp.client.graph import children_url, item_url
from custom_components.onedrive_mcp.const import (
    CONF_ENABLED_TOOLS,
    CONF_MAX_DELETE_PER_DAY,
    CONF_TOOLS_WITHOUT_CONFIRMATION,
    GRAPH_BASE_URL,
)
from custom_components.onedrive_mcp.limits import DeleteCounter, delete_limit
from custom_components.onedrive_mcp.mcp.protocol import REQUEST_USER
from custom_components.onedrive_mcp.mcp.registry import TOOL_NAMES, default_enabled_tools
from custom_components.onedrive_mcp.mcp.tools import delete as delete_tool

from .conftest import rpc

ITEMS = f"{GRAPH_BASE_URL}/me/drive/items"
FILE = {
    "id": "F1",
    "name": "a.txt",
    "size": 3,
    "lastModifiedDateTime": "2026-12-01T10:00:00Z",
    "file": {},
    "eTag": '"{F1},1"',
    "parentReference": {"id": "ROOT", "path": "/drive/root:"},
}
FOLDER = {"id": "D1", "name": "Alt", "size": 300, "folder": {"childCount": 4}, "eTag": '"{D1},5"'}


@pytest.fixture(autouse=True)
def all_tools(hass: HomeAssistant, loaded_entry: MockConfigEntry) -> None:
    hass.config_entries.async_update_entry(loaded_entry, options={CONF_ENABLED_TOOLS: sorted(TOOL_NAMES)})


def _set_options(hass: HomeAssistant, entry: MockConfigEntry, **options: Any) -> None:
    hass.config_entries.async_update_entry(entry, options={**entry.options, **options})


async def _call(entry: MockConfigEntry, arguments: dict[str, Any], name: str = "onedrive_delete") -> dict[str, Any]:
    token = REQUEST_USER.set("user-id")
    try:
        outcome = await entry.runtime_data.server.handle_message(rpc("tools/call", {"name": name, "arguments": arguments}))
    finally:
        REQUEST_USER.reset(token)
    assert outcome.body is not None
    result: dict[str, Any] = outcome.body["result"]
    return result


def _ok(result: dict[str, Any]) -> dict[str, Any]:
    assert result["isError"] is False, result
    payload: dict[str, Any] = json.loads(result["content"][0]["text"])
    return payload


def _err(result: dict[str, Any]) -> str:
    assert result["isError"] is True, result
    text: str = result["content"][0]["text"]
    return text


def _audit(entry: MockConfigEntry, n: int = 1) -> list[dict[str, Any]]:
    return entry.runtime_data.audit.audit.latest(n)


def _deletes(mock: AiohttpClientMocker) -> list[tuple[str, Any]]:
    return [(str(url), headers) for method, url, _data, headers in mock.mock_calls if method.upper() == "DELETE"]


def _used(entry: MockConfigEntry) -> int:
    return entry.runtime_data.audit.deletes.used()


def _folder_tree(mock: AiohttpClientMocker) -> None:
    """/Alt: a.txt, b.txt, S/ (c.txt, T/ leer), E/ (leer) – 3 Dateien, 3 Ordner."""
    mock.get(str(item_url("/Alt")), json=FOLDER)
    mock.get(
        f"{ITEMS}/D1/children",
        json={
            "value": [
                {"id": "C1", "name": "a.txt", "size": 1, "file": {}},
                {"id": "C2", "name": "b.txt", "size": 1, "file": {}},
                {"id": "S1", "name": "S", "folder": {"childCount": 2}},
                {"id": "E1", "name": "E", "folder": {"childCount": 0}},
            ]
        },
    )
    mock.get(
        f"{ITEMS}/S1/children",
        json={"value": [{"id": "C3", "name": "c.txt", "size": 1, "file": {}}, {"id": "T1", "name": "T", "folder": {"childCount": 0}}]},
    )


# --------------------------------------------------------------------------- Grundablauf


async def test_delete_is_off_by_default_and_level_delete() -> None:
    assert "onedrive_delete" not in default_enabled_tools()
    assert delete_tool.SPEC.level.value == "delete"
    assert delete_tool.SPEC.confirmable is True


async def test_delete_file_preview_then_code(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    aioclient_mock.get(str(item_url("/a.txt")), json=FILE)
    aioclient_mock.delete(f"{ITEMS}/F1", status=HTTPStatus.NO_CONTENT)

    preview = _ok(await _call(loaded_entry, {"path": "/a.txt"}))

    assert preview["preview"] == {
        "action": "delete",
        "path": "/a.txt",
        "type": "file",
        "size": 3,
        "modified": "2026-12-01T10:00:00Z",
        "to": "recycle_bin",
        "count": 1,
        "count_complete": True,
    }
    assert _deletes(aioclient_mock) == []
    entry = _audit(loaded_entry)[0]
    assert (entry["level"], entry["outcome"], entry["count"], entry["item_id"]) == ("delete", "preview", 1, "F1")
    url = aioclient_mock.mock_calls[0][1]
    assert url.query["$select"] == "id,name,size,lastModifiedDateTime,folder,file,eTag,specialFolder,root,parentReference"

    payload = _ok(await _call(loaded_entry, {"path": "/a.txt", "confirm_token": preview["confirm_token"]}))

    assert (payload["to"], payload["count"], payload["confirmation"]) == ("recycle_bin", 1, "code")
    assert payload["deleted"]["path"] == "/a.txt"
    deletes = _deletes(aioclient_mock)
    assert len(deletes) == 1
    assert deletes[0][0] == f"{ITEMS}/F1"
    assert deletes[0][1]["If-Match"] == '"{F1},1"'
    entry = _audit(loaded_entry)[0]
    assert (entry["outcome"], entry["detail"], entry["count"], entry["item_id"]) == ("ok", "confirmed_by_code", 1, "F1")
    assert entry["parent_id"] == "ROOT"  # D45: Elternordner für onedrive_restore
    assert _used(loaded_entry) == 1


async def test_delete_uses_id_found_by_fallback(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    """Pfad nicht auffindbar (D22): Element über den übergeordneten Ordner, gelöscht wird über seine ID."""
    aioclient_mock.get(str(item_url("/Docs/a.txt")), status=HTTPStatus.NOT_FOUND)
    aioclient_mock.get(str(children_url("/Docs")), json={"value": [{"id": "F1", "name": "a.txt"}]})
    aioclient_mock.get(f"{ITEMS}/F1", json=FILE)
    aioclient_mock.delete(f"{ITEMS}/F1", status=HTTPStatus.NO_CONTENT)

    preview = _ok(await _call(loaded_entry, {"path": "/Docs/a.txt"}))
    _ok(await _call(loaded_entry, {"path": "/Docs/a.txt", "confirm_token": preview["confirm_token"]}))

    assert [url for url, _headers in _deletes(aioclient_mock)] == [f"{ITEMS}/F1"]


async def test_skip_confirmation_deletes_at_once(
    hass: HomeAssistant, loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    _set_options(hass, loaded_entry, **{CONF_TOOLS_WITHOUT_CONFIRMATION: ["onedrive_delete"]})
    aioclient_mock.get(str(item_url("/a.txt")), json=FILE)
    aioclient_mock.delete(f"{ITEMS}/F1", status=HTTPStatus.NO_CONTENT)

    payload = _ok(await _call(loaded_entry, {"path": "/a.txt"}))

    assert payload["confirmation"] == "skipped"
    assert len(_deletes(aioclient_mock)) == 1
    assert _audit(loaded_entry)[0]["detail"] == "confirmation_skipped"


# --------------------------------------------------------------------------- Sperren und Fehler


async def test_root_cannot_be_deleted(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    assert "root cannot be deleted" in _err(await _call(loaded_entry, {"path": "/"}))
    assert aioclient_mock.call_count == 0
    assert _audit(loaded_entry)[0]["error"] == "protected_item"


async def test_root_facet_cannot_be_deleted(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    aioclient_mock.get(str(item_url("/x")), json={**FOLDER, "root": {}})

    assert "root cannot be deleted" in _err(await _call(loaded_entry, {"path": "/x"}))
    assert _deletes(aioclient_mock) == []


async def test_special_folder_cannot_be_deleted(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    aioclient_mock.get(str(item_url("/Dokumente")), json={**FOLDER, "name": "Dokumente", "specialFolder": {"name": "documents"}})

    text = _err(await _call(loaded_entry, {"path": "/Dokumente"}))

    assert "special OneDrive folder (documents)" in text
    assert _deletes(aioclient_mock) == []
    assert _audit(loaded_entry)[0]["error"] == "protected_item"


@pytest.mark.parametrize("arguments", [{}, {"path": 5}, {"path": "/a.txt", "permanent": True}, {"path": "/a:b"}])
async def test_invalid_arguments(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker, arguments: dict[str, Any]) -> None:
    _err(await _call(loaded_entry, arguments))
    assert aioclient_mock.call_count == 0


async def test_missing_etag_refused(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    aioclient_mock.get(str(item_url("/a.txt")), json={k: v for k, v in FILE.items() if k != "eTag"})

    assert "without id or eTag" in _err(await _call(loaded_entry, {"path": "/a.txt"}))
    assert _deletes(aioclient_mock) == []


async def test_not_found(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    aioclient_mock.get(str(item_url("/weg.txt")), status=HTTPStatus.NOT_FOUND)
    aioclient_mock.get(str(children_url("/")), json={"value": []})

    assert "Not found" in _err(await _call(loaded_entry, {"path": "/weg.txt"}))
    assert _audit(loaded_entry)[0]["error"] == "not_found"


# --------------------------------------------------------------------------- Ordner mit Inhalt


async def test_folder_preview_counts_all_levels(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    _folder_tree(aioclient_mock)

    preview = _ok(await _call(loaded_entry, {"path": "/Alt"}))["preview"]

    assert (preview["type"], preview["count"], preview["count_complete"], preview["size"]) == ("folder", 7, True, 300)
    assert preview["contents"] == {
        "files": 3,
        "folders": 3,
        "complete": True,
        "first": ["a.txt", "b.txt", "S", "E", "S/c.txt", "S/T"],
    }
    listed = [str(url).split("?")[0] for _m, url, _d, _h in aioclient_mock.mock_calls if url.path.endswith("/children")]
    assert listed == [f"{ITEMS}/D1/children", f"{ITEMS}/S1/children"]  # leere Ordner werden nicht abgefragt
    assert _audit(loaded_entry)[0]["count"] == 7


async def test_flat_folder_over_item_limit_is_incomplete(
    loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ein Element mehr als die Grenze in einem einzigen Ordner: unvollständig, nur bis zur Grenze gezählt."""
    monkeypatch.setattr(delete_tool, "DELETE_COUNT_MAX_ITEMS", 3)
    aioclient_mock.get(str(item_url("/Alt")), json=FOLDER)
    files = [{"id": f"C{n}", "name": f"{n}.txt", "file": {}} for n in range(4)]
    aioclient_mock.get(f"{ITEMS}/D1/children", json={"value": files})

    preview = _ok(await _call(loaded_entry, {"path": "/Alt"}))["preview"]

    assert (preview["count"], preview["count_complete"], preview["contents"]["files"]) == (4, False, 3)
    assert aioclient_mock.mock_calls[1][1].query["$top"] == "4"  # höchstens ein Element über der Grenze


async def test_folder_names_are_limited(
    loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(delete_tool, "DELETE_PREVIEW_NAMES", 2)
    _folder_tree(aioclient_mock)

    preview = _ok(await _call(loaded_entry, {"path": "/Alt"}))["preview"]

    assert preview["contents"]["first"] == ["a.txt", "b.txt"]
    assert preview["count"] == 7


@pytest.mark.parametrize(("constant", "value"), [("DELETE_COUNT_MAX_ITEMS", 3), ("DELETE_COUNT_MAX_LISTINGS", 1)])
async def test_folder_count_stops_at_limits(
    loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker, monkeypatch: pytest.MonkeyPatch, constant: str, value: int
) -> None:
    monkeypatch.setattr(delete_tool, constant, value)
    _folder_tree(aioclient_mock)

    preview = _ok(await _call(loaded_entry, {"path": "/Alt"}))["preview"]

    assert preview["count_complete"] is False
    assert preview["contents"]["complete"] is False
    assert preview["count"] <= 1 + 4


# --------------------------------------------------------------------------- Bindung an den Stand der Vorschau (D31)


async def test_changed_etag_after_preview(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    aioclient_mock.get(str(item_url("/a.txt")), json=FILE)
    token = _ok(await _call(loaded_entry, {"path": "/a.txt"}))["confirm_token"]
    aioclient_mock.clear_requests()
    aioclient_mock.get(str(item_url("/a.txt")), json={**FILE, "eTag": '"{F1},2"'})
    aioclient_mock.delete(f"{ITEMS}/F1", status=HTTPStatus.NO_CONTENT)

    text = _err(await _call(loaded_entry, {"path": "/a.txt", "confirm_token": token}))

    assert "changed since the preview" in text
    assert _deletes(aioclient_mock) == []
    assert _audit(loaded_entry)[0]["error"] == "changed_since_preview"
    assert _used(loaded_entry) == 0


async def test_changed_folder_contents_after_preview(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    """Gleicher eTag, aber neue Datei im Ordner: die Zählung weicht ab, nichts wird gelöscht."""
    _folder_tree(aioclient_mock)
    token = _ok(await _call(loaded_entry, {"path": "/Alt"}))["confirm_token"]
    aioclient_mock.clear_requests()
    _folder_tree(aioclient_mock)
    aioclient_mock.clear_requests()
    aioclient_mock.get(str(item_url("/Alt")), json=FOLDER)
    aioclient_mock.get(
        f"{ITEMS}/D1/children", json={"value": [{"id": "C1", "name": "a.txt", "file": {}}, {"id": "C9", "name": "neu.txt", "file": {}}]}
    )
    aioclient_mock.delete(f"{ITEMS}/D1", status=HTTPStatus.NO_CONTENT)

    assert "changed since the preview" in _err(await _call(loaded_entry, {"path": "/Alt", "confirm_token": token}))
    assert _deletes(aioclient_mock) == []


async def test_graph_precondition_failed(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    """Ändert sich das Element zwischen Plan und Löschen, lehnt Graph mit 412 ab; der Zähler wird zurückgesetzt."""
    aioclient_mock.get(str(item_url("/a.txt")), json=FILE)
    aioclient_mock.delete(f"{ITEMS}/F1", status=HTTPStatus.PRECONDITION_FAILED)
    token = _ok(await _call(loaded_entry, {"path": "/a.txt"}))["confirm_token"]

    text = _err(await _call(loaded_entry, {"path": "/a.txt", "confirm_token": token}))

    assert "changed in OneDrive in the meantime" in text
    assert _audit(loaded_entry)[0]["error"] == "changed"
    assert _used(loaded_entry) == 0


async def test_unknown_outcome_still_counts(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    """Verbindungsfehler: Ob Graph gelöscht hat, ist unbekannt; die Vormerkung bleibt (sicher für das Limit)."""
    aioclient_mock.get(str(item_url("/a.txt")), json=FILE)
    aioclient_mock.delete(f"{ITEMS}/F1", exc=ClientError())
    token = _ok(await _call(loaded_entry, {"path": "/a.txt"}))["confirm_token"]

    assert "Could not reach" in _err(await _call(loaded_entry, {"path": "/a.txt", "confirm_token": token}))
    assert _used(loaded_entry) == 1


async def test_code_bound_to_path(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    aioclient_mock.get(str(item_url("/a.txt")), json=FILE)
    aioclient_mock.get(str(item_url("/b.txt")), json={**FILE, "id": "F2", "name": "b.txt"})
    token = _ok(await _call(loaded_entry, {"path": "/a.txt"}))["confirm_token"]

    assert "confirm_token is invalid" in _err(await _call(loaded_entry, {"path": "/b.txt", "confirm_token": token}))
    assert _deletes(aioclient_mock) == []


# --------------------------------------------------------------------------- Tageslimit (D32)


async def test_daily_limit(hass: HomeAssistant, loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    _set_options(hass, loaded_entry, **{CONF_MAX_DELETE_PER_DAY: 8})
    _folder_tree(aioclient_mock)
    aioclient_mock.delete(f"{ITEMS}/D1", status=HTTPStatus.NO_CONTENT)
    aioclient_mock.get(str(item_url("/a.txt")), json=FILE)
    aioclient_mock.get(str(item_url("/b.txt")), json={**FILE, "id": "F2", "name": "b.txt", "eTag": "x"})
    aioclient_mock.delete(f"{ITEMS}/F1", status=HTTPStatus.NO_CONTENT)

    preview = _ok(await _call(loaded_entry, {"path": "/Alt"}))
    assert preview["preview"]["daily_limit"] == {"limit": 8, "used_today": 0, "remaining_after": 1}
    _ok(await _call(loaded_entry, {"path": "/Alt", "confirm_token": preview["confirm_token"]}))
    assert _used(loaded_entry) == 7

    preview = _ok(await _call(loaded_entry, {"path": "/a.txt"}))  # 7 + 1 = 8: genau am Limit erlaubt
    _ok(await _call(loaded_entry, {"path": "/a.txt", "confirm_token": preview["confirm_token"]}))
    assert _used(loaded_entry) == 8

    text = _err(await _call(loaded_entry, {"path": "/b.txt"}))  # Vorschau schon abgelehnt, kein Code
    assert "daily delete limit" in text
    entry = _audit(loaded_entry)[0]
    assert (entry["error"], entry["count"]) == ("daily_delete_limit", 1)  # D37: Anzahl auch im Fehler


async def test_daily_limit_error_counts_folder_contents(
    hass: HomeAssistant, loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    _set_options(hass, loaded_entry, **{CONF_MAX_DELETE_PER_DAY: 3})
    _folder_tree(aioclient_mock)

    assert "would move 7 items" in _err(await _call(loaded_entry, {"path": "/Alt"}))
    entry = _audit(loaded_entry)[0]
    assert (entry["error"], entry["count"], entry["path"]) == ("daily_delete_limit", 7, "/Alt")


async def test_daily_limit_checked_again_on_confirmation(
    hass: HomeAssistant, loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    """Zwei Vorschauen passen einzeln ins Limit, zusammen nicht: die spätere Bestätigung wird abgelehnt."""
    _set_options(hass, loaded_entry, **{CONF_MAX_DELETE_PER_DAY: 1})
    aioclient_mock.get(str(item_url("/a.txt")), json=FILE)
    aioclient_mock.get(str(item_url("/b.txt")), json={**FILE, "id": "F2", "name": "b.txt"})
    aioclient_mock.delete(f"{ITEMS}/F1", status=HTTPStatus.NO_CONTENT)
    aioclient_mock.delete(f"{ITEMS}/F2", status=HTTPStatus.NO_CONTENT)
    token_a = _ok(await _call(loaded_entry, {"path": "/a.txt"}))["confirm_token"]
    _set_options(hass, loaded_entry, **{CONF_TOOLS_WITHOUT_CONFIRMATION: ["onedrive_delete"]})
    _ok(await _call(loaded_entry, {"path": "/b.txt"}))  # ohne Code sofort ausgeführt, Limit erreicht
    _set_options(hass, loaded_entry, **{CONF_TOOLS_WITHOUT_CONFIRMATION: []})

    assert "daily delete limit" in _err(await _call(loaded_entry, {"path": "/a.txt", "confirm_token": token_a}))
    assert [url for url, _headers in _deletes(aioclient_mock)] == [f"{ITEMS}/F2"]
    entry = _audit(loaded_entry)[0]
    assert (entry["error"], entry["count"]) == ("daily_delete_limit", 1)


async def test_limit_checked_again_right_before_delete(
    hass: HomeAssistant, loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Löscht ein anderer Aufruf zwischen Plan und Ausführung, greift die Prüfung unmittelbar vor dem Löschen (D32)."""
    _set_options(hass, loaded_entry, **{CONF_MAX_DELETE_PER_DAY: 1})
    aioclient_mock.get(str(item_url("/a.txt")), json=FILE)
    aioclient_mock.delete(f"{ITEMS}/F1", status=HTTPStatus.NO_CONTENT)
    token = _ok(await _call(loaded_entry, {"path": "/a.txt"}))["confirm_token"]

    real_check = delete_tool._check_limit
    calls = 0

    def check_then_delete_elsewhere(context: Any, path: str, count: int, *, complete: bool) -> dict[str, int] | None:
        nonlocal calls
        calls += 1
        info = real_check(context, path, count, complete=complete)
        if calls == 1:  # nach der Prüfung im Plan: ein gleichzeitiger Aufruf verbraucht das Limit
            context.deletes.add(1)
        return info

    monkeypatch.setattr(delete_tool, "_check_limit", check_then_delete_elsewhere)

    assert "daily delete limit" in _err(await _call(loaded_entry, {"path": "/a.txt", "confirm_token": token}))
    assert _deletes(aioclient_mock) == []
    assert _used(loaded_entry) == 1


async def test_concurrent_confirmations_respect_limit(
    hass: HomeAssistant, loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    """Gleichzeitig bestätigt: Die Vormerkung vor dem Löschaufruf verhindert, dass beide durchkommen."""
    _set_options(hass, loaded_entry, **{CONF_MAX_DELETE_PER_DAY: 1})
    aioclient_mock.get(str(item_url("/a.txt")), json=FILE)
    aioclient_mock.get(str(item_url("/b.txt")), json={**FILE, "id": "F2", "name": "b.txt"})
    aioclient_mock.delete(f"{ITEMS}/F1", status=HTTPStatus.NO_CONTENT)
    aioclient_mock.delete(f"{ITEMS}/F2", status=HTTPStatus.NO_CONTENT)
    token_a = _ok(await _call(loaded_entry, {"path": "/a.txt"}))["confirm_token"]
    token_b = _ok(await _call(loaded_entry, {"path": "/b.txt"}))["confirm_token"]

    results = await asyncio.gather(
        _call(loaded_entry, {"path": "/a.txt", "confirm_token": token_a}),
        _call(loaded_entry, {"path": "/b.txt", "confirm_token": token_b}),
    )

    assert sorted(result["isError"] for result in results) == [False, True]
    assert len(_deletes(aioclient_mock)) == 1
    assert _used(loaded_entry) == 1


async def test_incomplete_count_refused_only_with_limit(
    hass: HomeAssistant, loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(delete_tool, "DELETE_COUNT_MAX_ITEMS", 2)
    _folder_tree(aioclient_mock)

    assert _ok(await _call(loaded_entry, {"path": "/Alt"}))["preview"]["count_complete"] is False
    _set_options(hass, loaded_entry, **{CONF_MAX_DELETE_PER_DAY: 1000})
    text = _err(await _call(loaded_entry, {"path": "/Alt"}))
    assert "more than can be counted" in text
    entry = _audit(loaded_entry)[0]
    assert (entry["error"], entry["count"]) == ("daily_delete_limit", 3)  # Untergrenze: Ordner plus 2 gezählte


async def test_without_limit_deletions_are_still_counted(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    aioclient_mock.get(str(item_url("/a.txt")), json=FILE)
    aioclient_mock.delete(f"{ITEMS}/F1", status=HTTPStatus.NO_CONTENT)
    token = _ok(await _call(loaded_entry, {"path": "/a.txt"}))["confirm_token"]
    assert "daily_limit" not in _ok(await _call(loaded_entry, {"path": "/a.txt"}))["preview"]

    _ok(await _call(loaded_entry, {"path": "/a.txt", "confirm_token": token}))

    log = _ok(await _call(loaded_entry, {"limit": 1}, name="onedrive_get_audit_log"))
    assert (log["deleted_today"], log["max_delete_per_day"]) == (1, None)


async def test_counter_is_saved_with_audit_log(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    aioclient_mock.get(str(item_url("/a.txt")), json=FILE)
    aioclient_mock.delete(f"{ITEMS}/F1", status=HTTPStatus.NO_CONTENT)
    token = _ok(await _call(loaded_entry, {"path": "/a.txt"}))["confirm_token"]
    _ok(await _call(loaded_entry, {"path": "/a.txt", "confirm_token": token}))

    snapshot = loaded_entry.runtime_data.audit.snapshot()

    assert snapshot["deletes"]["count"] == 1
    assert isinstance(snapshot["entries"], list)


def test_delete_counter_day_and_stored_values() -> None:
    day = ["2026-12-01"]
    changes: list[int] = []
    counter = DeleteCounter(today=lambda: day[0], stored={"day": "2026-12-01", "count": 4}, on_change=lambda: changes.append(1))
    assert counter.used() == 4
    counter.add(2)
    assert counter.used() == 6
    counter.add(-10)
    assert counter.used() == 0  # nie negativ
    day[0] = "2026-12-02"
    counter.add(3)
    assert (counter.used(), counter.snapshot()) == (3, {"day": "2026-12-02", "count": 3})
    assert len(changes) == 3
    for stored in ({"day": "2026-12-02", "count": -1}, {"day": 5, "count": 1}, {"day": "2026-12-02", "count": True}, "x"):
        assert DeleteCounter(today=lambda: "2026-12-02", stored=stored).used() == 0


def test_counter_from_another_day_is_not_used() -> None:
    assert DeleteCounter(today=lambda: "2026-12-02", stored={"day": "2026-12-01", "count": 9}).used() == 0


@pytest.mark.parametrize(
    ("value", "expected"),
    [(None, 0), (0, 0), (5, 5), (5.0, 5), (2.5, 0), (-1, 0), (100_001, 0), (True, 0), ("7", 0), (100_000, 100_000)],
)
def test_delete_limit_option(value: Any, expected: int) -> None:
    options = {} if value is None else {CONF_MAX_DELETE_PER_DAY: value}
    assert delete_limit(options) == expected
