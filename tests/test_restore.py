"""``onedrive_restore`` (M7, D38–D45): Papierkorb-Prüfung, ursprünglicher Ordner über die ID aus dem Löscheintrag,
Konflikte, Verschieben/Umbenennen nach dem Wiederherstellen, Bindung an den Stand, Audit-Log, Tageszähler.

Grundlage sind die Live-Tests 0.6.0–0.6.2: Graph meldet Elemente im Papierkorb nicht über die ID (404, auch mit
``includeDeletedItems=true``) und stellt sie unabhängig vom Body immer im ursprünglichen Ordner unter dem ursprünglichen
Namen wieder her; ist der Name vergeben, benennt Graph das vorhandene Element um.
"""

from __future__ import annotations

import json
from http import HTTPStatus
from typing import Any

import pytest
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.onedrive_mcp.client.graph import item_url
from custom_components.onedrive_mcp.const import CONF_ENABLED_TOOLS, CONF_TOOLS_WITHOUT_CONFIRMATION, GRAPH_BASE_URL
from custom_components.onedrive_mcp.mcp.protocol import REQUEST_USER
from custom_components.onedrive_mcp.mcp.registry import CONFIRMABLE_TOOLS, TOOL_NAMES, default_enabled_tools
from custom_components.onedrive_mcp.mcp.tools import restore as restore_tool

from .conftest import rpc

ITEMS = f"{GRAPH_BASE_URL}/me/drive/items"
# Von Graph gemeldetes Element im Papierkorb (im Live-Test nie beobachtet, aber dokumentiert).
DELETED = {
    "id": "R1",
    "name": "a.txt",
    "size": 3,
    "lastModifiedDateTime": "2026-12-01T10:00:00Z",
    "file": {},
    "eTag": '"{R1},4"',
    "deleted": {"state": "deleted"},
}
DOCS = {"id": "D1", "name": "Docs", "folder": {"childCount": 2}, "parentReference": {"path": "/drive/root:"}}
ARCHIVE = {"id": "D2", "name": "Archiv", "folder": {"childCount": 0}, "parentReference": {"path": "/drive/root:"}}
RESTORED = {"id": "R1", "name": "a.txt", "size": 3, "file": {}, "parentReference": {"id": "D1", "path": "/drive/root:/Docs"}}


@pytest.fixture(autouse=True)
def all_tools(hass: HomeAssistant, loaded_entry: MockConfigEntry) -> None:
    hass.config_entries.async_update_entry(loaded_entry, options={CONF_ENABLED_TOOLS: sorted(TOOL_NAMES)})


async def _call(entry: MockConfigEntry, arguments: dict[str, Any]) -> dict[str, Any]:
    token = REQUEST_USER.set("user-id")
    try:
        message = rpc("tools/call", {"name": "onedrive_restore", "arguments": arguments})
        outcome = await entry.runtime_data.server.handle_message(message)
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


def _audit(entry: MockConfigEntry) -> dict[str, Any]:
    return entry.runtime_data.audit.audit.latest(1)[0]


def _calls(mock: AiohttpClientMocker, method: str) -> list[tuple[str, Any]]:
    return [(str(url), data) for m, url, data, _headers in mock.mock_calls if m.upper() == method]


def _log_delete(
    entry: MockConfigEntry,
    *,
    path: str = "/Docs/a.txt",
    count: int = 1,
    item_id: str = "R1",
    parent_id: str | None = "D1",
    outcome: str = "ok",
) -> None:
    entry.runtime_data.audit.audit.record(
        tool="onedrive_delete", level="delete", outcome=outcome, path=path, count=count, user="u", item_id=item_id, parent_id=parent_id
    )


def _not_reported(mock: AiohttpClientMocker, item_id: str = "R1") -> None:
    """Live-Verhalten: Graph antwortet ohne und mit ``includeDeletedItems=true`` mit 404 (Mock mit Parameter zuerst)."""
    mock.get(f"{ITEMS}/{item_id}?includeDeletedItems=true", status=HTTPStatus.NOT_FOUND)
    mock.get(f"{ITEMS}/{item_id}", status=HTTPStatus.NOT_FOUND)


def _in_bin(mock: AiohttpClientMocker, item: dict[str, Any] | None = None) -> None:
    """Graph meldet das Element nur mit ``includeDeletedItems=true``."""
    mock.get(f"{ITEMS}/R1?includeDeletedItems=true", json=item or DELETED)
    mock.get(f"{ITEMS}/R1", status=HTTPStatus.NOT_FOUND)


def _restorable(mock: AiohttpClientMocker, *, restored: dict[str, Any] | None = None, reported: bool = False) -> None:
    """Standardfall: R1 im Papierkorb, ursprünglicher Ordner D1 = /Docs vorhanden, a.txt dort frei."""
    if reported:
        _in_bin(mock)
    else:
        _not_reported(mock)
    mock.get(f"{ITEMS}/D1", json=DOCS)
    mock.get(str(item_url("/Docs/a.txt")), status=HTTPStatus.NOT_FOUND)
    mock.post(f"{ITEMS}/R1/restore", json=restored or RESTORED)


# --------------------------------------------------------------------------- Grundablauf


async def test_restore_is_off_by_default_organize_and_confirmable() -> None:
    assert "onedrive_restore" not in default_enabled_tools()
    assert restore_tool.SPEC.level.value == "organize"
    assert "onedrive_restore" in CONFIRMABLE_TOOLS


async def test_restore_to_original_folder(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    """Der Fall aus dem Live-Test: Graph meldet das Element nicht; Ordner-ID und Name kommen aus dem Löscheintrag."""
    _log_delete(loaded_entry)
    deleted_at = _audit(loaded_entry)["time"]
    _restorable(aioclient_mock)

    preview = _ok(await _call(loaded_entry, {"item_id": "R1"}))

    assert preview["preview"] == {
        "action": "restore",
        "item_id": "R1",
        "name": "a.txt",
        "type": None,
        "size": None,
        "deleted_path": "/Docs/a.txt",
        "deleted_at": deleted_at,
        "count": 1,
        "restored_at": "/Docs/a.txt",
        "to": "/Docs/a.txt",
        "target_from": "audit_log",
        "item_from": "audit_log",
    }
    assert _calls(aioclient_mock, "POST") == []
    entry = _audit(loaded_entry)
    assert (entry["tool"], entry["level"], entry["outcome"]) == ("onedrive_restore", "organize", "preview")
    assert (entry["path"], entry["item_id"], entry["target"], entry["count"]) == ("/Docs/a.txt", "R1", "/Docs/a.txt", 1)
    # Der ursprüngliche Ordner wird über seine ID geholt, nicht über den Pfad.
    assert any(str(url).startswith(f"{ITEMS}/D1") for _m, url, _d, _h in aioclient_mock.mock_calls)

    payload = _ok(await _call(loaded_entry, {"item_id": "R1", "confirm_token": preview["confirm_token"]}))

    assert (payload["to"], payload["from"], payload["confirmation"]) == ("/Docs/a.txt", "recycle_bin", "code")
    assert payload["restored"]["path"] == "/Docs/a.txt"
    assert _calls(aioclient_mock, "POST") == [(f"{ITEMS}/R1/restore", {"parentReference": {"id": "D1"}})]  # nie "name"
    assert _calls(aioclient_mock, "PATCH") == []
    entry = _audit(loaded_entry)
    assert (entry["outcome"], entry["detail"], entry["item_id"], entry["target"]) == ("ok", "confirmed_by_code", "R1", "/Docs/a.txt")
    assert (entry["path"], entry["count"]) == ("/Docs/a.txt", 1)


async def test_item_reported_by_graph_without_audit_entry(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    """Meldet Graph das Element samt ``parentReference``, geht es auch ohne Löscheintrag (z. B. im Web gelöscht)."""
    _in_bin(aioclient_mock, {**DELETED, "parentReference": {"id": "D1"}})
    aioclient_mock.get(f"{ITEMS}/D1", json=DOCS)
    aioclient_mock.get(str(item_url("/Docs/a.txt")), status=HTTPStatus.NOT_FOUND)
    aioclient_mock.post(f"{ITEMS}/R1/restore", json=RESTORED)

    preview = _ok(await _call(loaded_entry, {"item_id": "R1"}))
    p = preview["preview"]
    assert (p["type"], p["size"], p["count"], p["deleted_path"], p["deleted_at"]) == ("file", 3, 1, None, None)
    assert (p["to"], p["target_from"], p["item_from"]) == ("/Docs/a.txt", "graph", "graph")
    _ok(await _call(loaded_entry, {"item_id": "R1", "confirm_token": preview["confirm_token"]}))

    entry = _audit(loaded_entry)
    assert (entry["path"], entry["target"], entry["item_id"]) == (None, "/Docs/a.txt", "R1")


async def test_original_folder_is_root(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    _log_delete(loaded_entry, path="/a.txt", parent_id="ROOT")
    _not_reported(aioclient_mock)
    aioclient_mock.get(f"{ITEMS}/ROOT", json={"id": "ROOT", "name": "root", "folder": {}, "root": {}})
    aioclient_mock.get(str(item_url("/a.txt")), status=HTTPStatus.NOT_FOUND)

    preview = _ok(await _call(loaded_entry, {"item_id": "R1"}))["preview"]

    assert (preview["restored_at"], preview["to"]) == ("/a.txt", "/a.txt")


async def test_restore_does_not_change_daily_delete_counter(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    loaded_entry.runtime_data.audit.deletes.add(5)
    _log_delete(loaded_entry)
    _restorable(aioclient_mock)
    token = _ok(await _call(loaded_entry, {"item_id": "R1"}))["confirm_token"]
    _ok(await _call(loaded_entry, {"item_id": "R1", "confirm_token": token}))
    assert loaded_entry.runtime_data.audit.deletes.used() == 5


async def test_restore_without_confirmation(
    hass: HomeAssistant, loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    hass.config_entries.async_update_entry(
        loaded_entry, options={**loaded_entry.options, CONF_TOOLS_WITHOUT_CONFIRMATION: ["onedrive_restore"]}
    )
    _log_delete(loaded_entry)
    _restorable(aioclient_mock)

    payload = _ok(await _call(loaded_entry, {"item_id": "R1"}))

    assert payload["confirmation"] == "skipped"
    assert len(_calls(aioclient_mock, "POST")) == 1
    assert _audit(loaded_entry)["detail"] == "confirmation_skipped"


async def test_folder_count_from_audit_log(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    _log_delete(loaded_entry, path="/Docs/Alt", count=7)
    _not_reported(aioclient_mock)
    aioclient_mock.get(f"{ITEMS}/D1", json=DOCS)
    aioclient_mock.get(str(item_url("/Docs/Alt")), status=HTTPStatus.NOT_FOUND)

    preview = _ok(await _call(loaded_entry, {"item_id": "R1"}))["preview"]

    assert (preview["name"], preview["count"], preview["to"]) == ("Alt", 7, "/Docs/Alt")


async def test_newest_successful_delete_entry_counts(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    """Nur erfolgreiche Löscheinträge dieser ID zählen; Vorschauen und andere IDs werden ignoriert."""
    _log_delete(loaded_entry, path="/Docs/a.txt")
    _log_delete(loaded_entry, path="/Woanders/a.txt", parent_id="W1", outcome="preview")
    _log_delete(loaded_entry, path="/Fremd/a.txt", parent_id="F1", item_id="R2")
    _restorable(aioclient_mock)

    preview = _ok(await _call(loaded_entry, {"item_id": "R1"}))["preview"]

    assert (preview["deleted_path"], preview["to"]) == ("/Docs/a.txt", "/Docs/a.txt")


# --------------------------------------------------------------------------- Papierkorb-Prüfung


async def test_item_not_in_recycle_bin(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    live = {**DELETED, "deleted": None, "parentReference": {"path": "/drive/root:/Docs"}}
    aioclient_mock.get(f"{ITEMS}/R1", json=live)

    text = _err(await _call(loaded_entry, {"item_id": "R1"}))

    assert text == "This item is not in the recycle bin; it is at /Docs/a.txt (code: not_in_recycle_bin)"
    assert _calls(aioclient_mock, "POST") == []
    assert len(aioclient_mock.mock_calls) == 1
    entry = _audit(loaded_entry)
    assert (entry["outcome"], entry["error"], entry["item_id"]) == ("error", "not_in_recycle_bin", "R1")


async def test_deleted_facet_without_include_parameter_counts_as_in_bin(
    loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    _log_delete(loaded_entry)
    aioclient_mock.get(f"{ITEMS}/R1", json=DELETED)
    aioclient_mock.get(f"{ITEMS}/D1", json=DOCS)
    aioclient_mock.get(str(item_url("/Docs/a.txt")), status=HTTPStatus.NOT_FOUND)

    preview = _ok(await _call(loaded_entry, {"item_id": "R1"}))["preview"]

    assert (preview["to"], preview["item_from"]) == ("/Docs/a.txt", "graph")


async def test_item_not_found_anywhere(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    """Graph meldet das Element nicht, und es gibt keinen Löscheintrag dieser ID: not_found mit Hinweis aufs Web."""
    _log_delete(loaded_entry, item_id="R2")
    _not_reported(aioclient_mock)

    text = _err(await _call(loaded_entry, {"item_id": "R1"}))

    assert text.startswith("No item with this item_id is in the OneDrive recycle bin")
    assert "only items deleted with onedrive_delete" in text
    assert len(aioclient_mock.mock_calls) == 2  # ohne und mit includeDeletedItems
    entry = _audit(loaded_entry)
    assert (entry["error"], entry["item_id"], entry["path"]) == ("not_found", "R1", None)


async def test_truncated_audit_path_counts_as_unknown(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    """Ein gekürzter Pfad (…) ist kein gültiger Pfad: ohne Graph-Meldung kein Name bekannt."""
    _log_delete(loaded_entry, path="/" + "x" * 500)
    _not_reported(aioclient_mock)

    assert _err(await _call(loaded_entry, {"item_id": "R1"})).startswith("No item with this item_id")
    assert _calls(aioclient_mock, "POST") == []


async def test_other_graph_error_is_not_retried_with_include_parameter(
    loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    _log_delete(loaded_entry)
    aioclient_mock.get(f"{ITEMS}/R1", status=HTTPStatus.FORBIDDEN)

    _err(await _call(loaded_entry, {"item_id": "R1"}))

    assert len(aioclient_mock.mock_calls) == 1
    entry = _audit(loaded_entry)
    # Der Pfad aus dem Löscheintrag steht auch bei einem frühen Fehler im Audit-Log (D41, D43).
    assert (entry["error"], entry["item_id"], entry["path"]) == ("forbidden", "R1", "/Docs/a.txt")


async def test_other_error_with_include_parameter_is_not_a_fallback(
    loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    """Nur ein 404 heißt „Graph meldet das Element nicht“; jeder andere Fehler bricht ohne Rückfall ab."""
    _log_delete(loaded_entry)
    aioclient_mock.get(f"{ITEMS}/R1?includeDeletedItems=true", status=HTTPStatus.BAD_GATEWAY)
    aioclient_mock.get(f"{ITEMS}/R1", status=HTTPStatus.NOT_FOUND)
    aioclient_mock.get(f"{ITEMS}/D1", json=DOCS)
    aioclient_mock.get(str(item_url("/Docs/a.txt")), status=HTTPStatus.NOT_FOUND)

    _err(await _call(loaded_entry, {"item_id": "R1"}))

    assert _audit(loaded_entry)["error"] == "server_error"


# --------------------------------------------------------------------------- Argumente und Code


@pytest.mark.parametrize(
    ("arguments", "code"),
    [
        ({}, "invalid_arguments"),
        ({"item_id": ""}, "invalid_arguments"),
        ({"item_id": 5}, "invalid_arguments"),
        ({"item_id": "../R1"}, "invalid_item_id"),
        ({"item_id": "R1/children"}, "invalid_item_id"),
        ({"item_id": "R1", "destination": 3}, "invalid_arguments"),
        ({"item_id": "R1", "destination": "/a/../b"}, "invalid_path"),
        ({"item_id": "R1", "new_name": "a/b"}, "invalid_arguments"),
        ({"item_id": "R1", "new_name": "a:b"}, "invalid_path"),
        ({"item_id": "R1", "path": "/a"}, "invalid_arguments"),
    ],
)
async def test_invalid_arguments(
    loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker, arguments: dict[str, Any], code: str
) -> None:
    _err(await _call(loaded_entry, arguments))
    assert aioclient_mock.mock_calls == []
    entry = _audit(loaded_entry)
    assert entry["error"] == code
    # Argumentfehler stehen ohne item_id im Audit-Log – eine unbrauchbare ID wird so nie protokolliert.
    assert entry.get("item_id") is None


async def test_invalid_token_is_rejected_before_graph(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    text = _err(await _call(loaded_entry, {"item_id": "R1", "confirm_token": "erfunden.abc"}))

    assert "confirm_token is invalid" in text
    assert aioclient_mock.mock_calls == []
    entry = _audit(loaded_entry)
    assert (entry["error"], entry["item_id"]) == ("confirm_token_invalid", "R1")


async def test_token_is_bound_to_arguments(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    _log_delete(loaded_entry)
    _restorable(aioclient_mock)
    token = _ok(await _call(loaded_entry, {"item_id": "R1"}))["confirm_token"]

    _err(await _call(loaded_entry, {"item_id": "R1", "new_name": "b.txt", "confirm_token": token}))

    assert _calls(aioclient_mock, "POST") == []
    assert _audit(loaded_entry)["error"] == "confirm_token_invalid"


async def test_token_used_once(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    _log_delete(loaded_entry)
    _restorable(aioclient_mock)
    token = _ok(await _call(loaded_entry, {"item_id": "R1"}))["confirm_token"]
    _ok(await _call(loaded_entry, {"item_id": "R1", "confirm_token": token}))

    assert "confirm_token is invalid" in _err(await _call(loaded_entry, {"item_id": "R1", "confirm_token": token}))
    assert len(_calls(aioclient_mock, "POST")) == 1


# --------------------------------------------------------------------------- Ursprünglicher Ordner (D45)


@pytest.mark.parametrize("reported", [None, {**DELETED}])
async def test_original_folder_unknown(
    loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker, reported: dict[str, Any] | None
) -> None:
    """Löscheintrag ohne Ordner-ID (vor 0.6.3) bzw. Graph-Meldung ohne parentReference: nur im Web wiederherstellbar."""
    if reported is None:
        _log_delete(loaded_entry, parent_id=None)
        _not_reported(aioclient_mock)
    else:
        _in_bin(aioclient_mock, reported)

    text = _err(await _call(loaded_entry, {"item_id": "R1", "destination": "/Archiv"}))

    assert text.startswith("The original folder of this item is not known")
    assert "OneDrive website" in text
    assert _calls(aioclient_mock, "POST") == []
    assert _audit(loaded_entry)["error"] == "original_folder_unknown"


@pytest.mark.parametrize(
    "folder",
    [
        {"status": HTTPStatus.NOT_FOUND},
        {"json": {**DOCS, "deleted": {"state": "deleted"}}},  # selbst im Papierkorb
        {"json": {"id": "D1", "name": "Docs", "file": {}, "parentReference": {"path": "/drive/root:"}}},  # kein Ordner
    ],
)
async def test_original_folder_missing(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker, folder: dict[str, Any]) -> None:
    """Hilft auch destination nicht: Graph stellt nur in den ursprünglichen Ordner wieder her."""
    _log_delete(loaded_entry)
    _not_reported(aioclient_mock)
    aioclient_mock.get(f"{ITEMS}/D1", **folder)

    result = await _call(loaded_entry, {"item_id": "R1", "destination": "/Archiv"})
    text = _err(result)

    assert text.startswith("The original folder /Docs no longer exists or is in the recycle bin itself")
    assert "restore that folder first" in text
    assert "confirm_token" not in result["content"][0]["text"]
    assert _calls(aioclient_mock, "POST") == []
    entry = _audit(loaded_entry)
    assert (entry["error"], entry["item_id"], entry["path"]) == ("original_folder_missing", "R1", "/Docs/a.txt")


async def test_original_folder_moved(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    """Liegt der ursprüngliche Ordner (gleiche ID) heute woanders, ist unklar, was Graph tut: nichts tun."""
    _log_delete(loaded_entry)
    _not_reported(aioclient_mock)
    aioclient_mock.get(f"{ITEMS}/D1", json={**DOCS, "name": "Docs neu"})

    text = _err(await _call(loaded_entry, {"item_id": "R1"}))

    assert text.startswith("The original folder /Docs was moved or renamed to /Docs neu")
    assert _calls(aioclient_mock, "POST") == []
    assert _audit(loaded_entry)["error"] == "original_folder_moved"


async def test_original_folder_case_only_is_not_moved(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    """OneDrive unterscheidet Groß-/Kleinschreibung in Pfaden nicht (D26a)."""
    _log_delete(loaded_entry, path="/docs/a.txt")
    _restorable(aioclient_mock)

    assert _ok(await _call(loaded_entry, {"item_id": "R1"}))["preview"]["restored_at"] == "/Docs/a.txt"


# --------------------------------------------------------------------------- Konflikte (D45)


@pytest.mark.parametrize(
    "extra",
    [{}, {"new_name": "b.txt"}, {"destination": "/Archiv"}, {"destination": "/Archiv", "new_name": "b.txt"}],
)
async def test_original_name_taken(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker, extra: dict[str, Any]) -> None:
    """Der Fall aus dem Live-Test: Graph würde das vorhandene Element umbenennen – weder new_name noch destination helfen."""
    _log_delete(loaded_entry)
    _not_reported(aioclient_mock)
    aioclient_mock.get(f"{ITEMS}/D1", json=DOCS)
    aioclient_mock.get(str(item_url("/Archiv")), json=ARCHIVE)
    aioclient_mock.get(str(item_url("/Docs/a.txt")), json={"id": "NEU", "name": "a.txt", "file": {}})

    text = _err(await _call(loaded_entry, {"item_id": "R1", **extra}))

    assert text == (
        "/Docs/a.txt already exists; OneDrive restores items only into their original folder under their original name, "
        "so rename or move that item first (code: conflict)"
    )
    assert _calls(aioclient_mock, "POST") == []
    entry = _audit(loaded_entry)
    assert (entry["error"], entry["target"], entry["path"], entry["item_id"]) == ("conflict", "/Docs/a.txt", "/Docs/a.txt", "R1")


@pytest.mark.parametrize(
    ("extra", "target"),
    [
        ({"new_name": "b.txt"}, "/Docs/b.txt"),
        ({"destination": "/Archiv"}, "/Archiv/a.txt"),
        ({"destination": "/Archiv", "new_name": "b.txt"}, "/Archiv/b.txt"),
    ],
)
async def test_final_target_taken(
    loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker, extra: dict[str, Any], target: str
) -> None:
    _log_delete(loaded_entry)
    _restorable(aioclient_mock)
    aioclient_mock.get(str(item_url("/Archiv")), json=ARCHIVE)
    aioclient_mock.get(str(item_url(target)), json={"id": "NEU", "name": target.rpartition("/")[2], "file": {}})

    text = _err(await _call(loaded_entry, {"item_id": "R1", **extra}))

    assert text == f"{target} already exists; give another new_name or destination (code: conflict)"
    assert _calls(aioclient_mock, "POST") == []
    assert (_audit(loaded_entry)["error"], _audit(loaded_entry)["target"]) == ("conflict", target)


async def test_name_taken_between_preview_and_confirmation(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    _log_delete(loaded_entry)
    _restorable(aioclient_mock)
    token = _ok(await _call(loaded_entry, {"item_id": "R1"}))["confirm_token"]
    aioclient_mock.clear_requests()
    _not_reported(aioclient_mock)
    aioclient_mock.get(f"{ITEMS}/D1", json=DOCS)
    aioclient_mock.get(str(item_url("/Docs/a.txt")), json={"id": "NEU", "name": "a.txt", "file": {}})

    assert "already exists" in _err(await _call(loaded_entry, {"item_id": "R1", "confirm_token": token}))
    assert _calls(aioclient_mock, "POST") == []


# --------------------------------------------------------------------------- destination und new_name (D45)


@pytest.mark.parametrize(
    ("extra", "change", "target"),
    [
        ({"new_name": " b.txt "}, {"name": "b.txt"}, "/Docs/b.txt"),
        ({"destination": "/Archiv/"}, {"parentReference": {"id": "D2"}}, "/Archiv/a.txt"),
        ({"destination": "/Archiv", "new_name": "b.txt"}, {"parentReference": {"id": "D2"}, "name": "b.txt"}, "/Archiv/b.txt"),
    ],
)
async def test_move_or_rename_after_restore(
    loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker, extra: dict[str, Any], change: dict[str, Any], target: str
) -> None:
    """Graph stellt im ursprünglichen Ordner wieder her; danach wird verschoben/umbenannt (beide Namen vorher geprüft)."""
    _log_delete(loaded_entry)
    _restorable(aioclient_mock)
    aioclient_mock.get(str(item_url("/Archiv")), json=ARCHIVE)
    aioclient_mock.get(str(item_url(target)), status=HTTPStatus.NOT_FOUND)
    folder, _, name = target.rpartition("/")
    aioclient_mock.patch(f"{ITEMS}/R1", json={**RESTORED, "name": name, "parentReference": {"path": f"/drive/root:{folder}"}})

    preview = _ok(await _call(loaded_entry, {"item_id": "R1", **extra}))
    p = preview["preview"]
    assert (p["restored_at"], p["to"]) == ("/Docs/a.txt", target)
    assert p["target_from"] == ("destination" if "destination" in extra else "audit_log")
    payload = _ok(await _call(loaded_entry, {"item_id": "R1", **extra, "confirm_token": preview["confirm_token"]}))

    assert (payload["to"], payload["restored"]["path"]) == (target, target)
    assert _calls(aioclient_mock, "POST") == [(f"{ITEMS}/R1/restore", {"parentReference": {"id": "D1"}})]
    assert _calls(aioclient_mock, "PATCH") == [(f"{ITEMS}/R1", change)]
    assert _audit(loaded_entry)["target"] == target


@pytest.mark.parametrize("extra", [{"new_name": "a.txt"}, {"destination": "/Docs"}])
async def test_no_change_needed_after_restore(
    loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker, extra: dict[str, Any]
) -> None:
    """new_name = ursprünglicher Name bzw. destination = ursprünglicher Ordner: kein PATCH."""
    _log_delete(loaded_entry)
    _restorable(aioclient_mock)
    aioclient_mock.get(str(item_url("/Docs")), json=DOCS)
    token = _ok(await _call(loaded_entry, {"item_id": "R1", **extra}))["confirm_token"]

    _ok(await _call(loaded_entry, {"item_id": "R1", **extra, "confirm_token": token}))

    assert len(_calls(aioclient_mock, "POST")) == 1
    assert _calls(aioclient_mock, "PATCH") == []


async def test_move_after_restore_fails(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    """Wiederhergestellt, aber nicht verschoben: Fehler mit dem tatsächlichen Ort, auch im Audit-Log."""
    _log_delete(loaded_entry)
    _restorable(aioclient_mock)
    aioclient_mock.get(str(item_url("/Archiv")), json=ARCHIVE)
    aioclient_mock.get(str(item_url("/Archiv/a.txt")), status=HTTPStatus.NOT_FOUND)
    aioclient_mock.patch(f"{ITEMS}/R1", status=HTTPStatus.CONFLICT)
    token = _ok(await _call(loaded_entry, {"item_id": "R1", "destination": "/Archiv"}))["confirm_token"]

    text = _err(await _call(loaded_entry, {"item_id": "R1", "destination": "/Archiv", "confirm_token": token}))

    assert text.startswith("Restored to /Docs/a.txt, but moving or renaming it to /Archiv/a.txt failed:")
    entry = _audit(loaded_entry)
    assert (entry["outcome"], entry["error"], entry["target"], entry["item_id"]) == ("error", "conflict", "/Docs/a.txt", "R1")


@pytest.mark.parametrize(
    ("folder", "code", "message"),
    [
        ({"status": HTTPStatus.NOT_FOUND}, "not_found", "/Archiv does not exist"),
        ({"json": {"id": "X", "name": "Archiv", "file": {}}}, "not_a_folder", "/Archiv is not a folder"),
    ],
)
async def test_destination_unusable(
    loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker, folder: dict[str, Any], code: str, message: str
) -> None:
    _log_delete(loaded_entry)
    _restorable(aioclient_mock)
    aioclient_mock.get(str(item_url("/Archiv")), **folder)
    aioclient_mock.get(f"{GRAPH_BASE_URL}/me/drive/root/children", json={"value": []})  # Rückfall D22

    assert _err(await _call(loaded_entry, {"item_id": "R1", "destination": "/Archiv"})) == f"{message} (code: {code})"
    assert _audit(loaded_entry)["error"] == code


# --------------------------------------------------------------------------- Ausführung


async def test_actual_path_from_graph_response(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    """Antwort und Audit-Log nennen den Ort, den Graph meldet – nicht den geplanten (Fehler aus dem Live-Test 0.6.2)."""
    _log_delete(loaded_entry)
    _restorable(aioclient_mock, restored={**RESTORED, "name": "a(1).txt", "parentReference": {"path": "/drive/root:/Anders%20wo"}})
    token = _ok(await _call(loaded_entry, {"item_id": "R1"}))["confirm_token"]

    payload = _ok(await _call(loaded_entry, {"item_id": "R1", "confirm_token": token}))

    assert (payload["to"], payload["restored"]["path"]) == ("/Anders wo/a(1).txt", "/Anders wo/a(1).txt")
    assert _audit(loaded_entry)["target"] == "/Anders wo/a(1).txt"


async def test_path_falls_back_to_original_folder(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    """Ohne parentReference in der Antwort gilt der ursprüngliche Ordner, mit dem Namen aus der Antwort."""
    _log_delete(loaded_entry)
    _restorable(aioclient_mock, restored={"id": "R1", "name": "a (2).txt", "file": {}})
    token = _ok(await _call(loaded_entry, {"item_id": "R1"}))["confirm_token"]

    assert _ok(await _call(loaded_entry, {"item_id": "R1", "confirm_token": token}))["to"] == "/Docs/a (2).txt"


@pytest.mark.parametrize("reported", [False, True])
async def test_restore_not_found_when_executing(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker, reported: bool) -> None:
    """Antwortet Graph beim Wiederherstellen mit 404, liegt das Element nicht (mehr) im Papierkorb."""
    _log_delete(loaded_entry)
    if reported:
        _in_bin(aioclient_mock)
    else:
        _not_reported(aioclient_mock)
    aioclient_mock.get(f"{ITEMS}/D1", json=DOCS)
    aioclient_mock.get(str(item_url("/Docs/a.txt")), status=HTTPStatus.NOT_FOUND)
    aioclient_mock.post(f"{ITEMS}/R1/restore", status=HTTPStatus.NOT_FOUND)
    token = _ok(await _call(loaded_entry, {"item_id": "R1"}))["confirm_token"]

    text = _err(await _call(loaded_entry, {"item_id": "R1", "confirm_token": token}))

    assert text == f"{restore_tool.NOT_IN_BIN_MESSAGE} (code: not_found)"
    entry = _audit(loaded_entry)
    assert (entry["error"], entry["item_id"], entry["path"], entry["target"]) == ("not_found", "R1", "/Docs/a.txt", "/Docs/a.txt")


async def test_graph_conflict_on_restore(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    _log_delete(loaded_entry)
    _not_reported(aioclient_mock)
    aioclient_mock.get(f"{ITEMS}/D1", json=DOCS)
    aioclient_mock.get(str(item_url("/Docs/a.txt")), status=HTTPStatus.NOT_FOUND)
    aioclient_mock.post(f"{ITEMS}/R1/restore", status=HTTPStatus.CONFLICT)
    token = _ok(await _call(loaded_entry, {"item_id": "R1"}))["confirm_token"]

    _err(await _call(loaded_entry, {"item_id": "R1", "confirm_token": token}))

    entry = _audit(loaded_entry)
    assert (entry["error"], entry["target"], entry["item_id"], entry["path"]) == ("conflict", "/Docs/a.txt", "R1", "/Docs/a.txt")


# --------------------------------------------------------------------------- Bindung an den Stand


def _restorable_again(mock: AiohttpClientMocker, *, item: dict[str, Any] | None = None, folder: dict[str, Any] | None = None) -> None:
    mock.clear_requests()
    if item is None:
        _not_reported(mock)
    else:
        _in_bin(mock, item)
    mock.get(f"{ITEMS}/D1", json=DOCS)
    mock.get(str(item_url("/Archiv")), json=folder or ARCHIVE)
    mock.get(str(item_url("/Docs/a.txt")), status=HTTPStatus.NOT_FOUND)
    mock.get(str(item_url("/Docs/c.txt")), status=HTTPStatus.NOT_FOUND)
    mock.get(str(item_url("/Archiv/a.txt")), status=HTTPStatus.NOT_FOUND)
    mock.post(f"{ITEMS}/R1/restore", json=RESTORED)


async def test_changed_destination_folder(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    _log_delete(loaded_entry)
    _restorable_again(aioclient_mock)
    token = _ok(await _call(loaded_entry, {"item_id": "R1", "destination": "/Archiv"}))["confirm_token"]
    _restorable_again(aioclient_mock, folder={**ARCHIVE, "id": "D9"})  # anderer Ordner unter demselben Pfad

    text = _err(await _call(loaded_entry, {"item_id": "R1", "destination": "/Archiv", "confirm_token": token}))

    assert "changed since the preview" in text
    assert _calls(aioclient_mock, "POST") == []


async def test_changed_etag(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    _log_delete(loaded_entry)
    _restorable_again(aioclient_mock, item=DELETED)
    token = _ok(await _call(loaded_entry, {"item_id": "R1"}))["confirm_token"]
    _restorable_again(aioclient_mock, item={**DELETED, "eTag": '"{R1},5"'})

    assert "changed since the preview" in _err(await _call(loaded_entry, {"item_id": "R1", "confirm_token": token}))
    assert _calls(aioclient_mock, "POST") == []


async def test_changed_name_without_etag(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    no_etag = {k: v for k, v in DELETED.items() if k != "eTag"}
    _log_delete(loaded_entry)
    _restorable_again(aioclient_mock, item=no_etag)
    token = _ok(await _call(loaded_entry, {"item_id": "R1"}))["confirm_token"]
    _restorable_again(aioclient_mock, item={**no_etag, "name": "c.txt"})

    assert "changed since the preview" in _err(await _call(loaded_entry, {"item_id": "R1", "confirm_token": token}))
    assert _calls(aioclient_mock, "POST") == []


async def test_changed_original_folder(
    loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Neuer Löscheintrag derselben ID mit anderem Elternordner unter demselben Pfad -> anderer Stand."""
    _log_delete(loaded_entry)
    _restorable_again(aioclient_mock)
    token = _ok(await _call(loaded_entry, {"item_id": "R1"}))["confirm_token"]
    audit = loaded_entry.runtime_data.audit.audit
    later = audit._clock() + 5
    monkeypatch.setattr(audit, "_clock", lambda: later)
    _log_delete(loaded_entry, parent_id="D7")
    _restorable_again(aioclient_mock)
    aioclient_mock.get(f"{ITEMS}/D7", json={**DOCS, "id": "D7"})

    assert "changed since the preview" in _err(await _call(loaded_entry, {"item_id": "R1", "confirm_token": token}))
    assert _calls(aioclient_mock, "POST") == []


async def test_changed_origin_reported_by_graph(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    """Meldet Graph (ohne eTag) einen anderen ursprünglichen Ordner unter demselben Pfad, gilt der Code nicht mehr."""
    no_etag = {k: v for k, v in DELETED.items() if k != "eTag"}
    _restorable_again(aioclient_mock, item={**no_etag, "parentReference": {"id": "D1"}})
    token = _ok(await _call(loaded_entry, {"item_id": "R1", "destination": "/Archiv"}))["confirm_token"]
    _restorable_again(aioclient_mock, item={**no_etag, "parentReference": {"id": "D7"}})
    aioclient_mock.get(f"{ITEMS}/D7", json={**DOCS, "id": "D7"})

    text = _err(await _call(loaded_entry, {"item_id": "R1", "destination": "/Archiv", "confirm_token": token}))

    assert "changed since the preview" in text
    assert _calls(aioclient_mock, "POST") == []


async def test_changed_delete_entry_time(
    loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ohne eTag bindet die Zeit des Löscheintrags: neuer Löscheintrag derselben ID -> anderer Stand."""
    _log_delete(loaded_entry)
    _restorable_again(aioclient_mock)
    token = _ok(await _call(loaded_entry, {"item_id": "R1"}))["confirm_token"]
    audit = loaded_entry.runtime_data.audit.audit
    later = audit._clock() + 5
    monkeypatch.setattr(audit, "_clock", lambda: later)
    _log_delete(loaded_entry)

    assert "changed since the preview" in _err(await _call(loaded_entry, {"item_id": "R1", "confirm_token": token}))
    assert _calls(aioclient_mock, "POST") == []
