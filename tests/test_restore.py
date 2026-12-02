"""``onedrive_restore`` (M7, D38–D41): Papierkorb-Prüfung, Zielordner (destination, Audit-Log, Graph), Konflikte,
neuer Name, Bindung an den Stand, Audit-Log, Tageszähler."""

from __future__ import annotations

import json
from http import HTTPStatus
from typing import Any

import pytest
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.onedrive_mcp.client.graph import drive_root_url, item_url
from custom_components.onedrive_mcp.const import CONF_ENABLED_TOOLS, CONF_TOOLS_WITHOUT_CONFIRMATION, GRAPH_BASE_URL
from custom_components.onedrive_mcp.mcp.protocol import REQUEST_USER
from custom_components.onedrive_mcp.mcp.registry import CONFIRMABLE_TOOLS, TOOL_NAMES, default_enabled_tools
from custom_components.onedrive_mcp.mcp.tools import restore as restore_tool

from .conftest import rpc

ITEMS = f"{GRAPH_BASE_URL}/me/drive/items"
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


def _posts(mock: AiohttpClientMocker) -> list[tuple[str, Any]]:
    return [(str(url), data) for method, url, data, _headers in mock.mock_calls if method.upper() == "POST"]


def _patches(mock: AiohttpClientMocker) -> list[tuple[str, Any]]:
    return [(str(url), data) for method, url, data, _headers in mock.mock_calls if method.upper() == "PATCH"]


def _log_delete(entry: MockConfigEntry, *, path: str = "/Docs/a.txt", count: int = 1, item_id: str = "R1", outcome: str = "ok") -> None:
    entry.runtime_data.audit.audit.record(
        tool="onedrive_delete", level="delete", outcome=outcome, path=path, count=count, user="u", item_id=item_id
    )


def _in_bin(mock: AiohttpClientMocker, item: dict[str, Any] | None = None, item_id: str = "R1") -> None:
    """Gelöschtes Element: nur mit ``includeDeletedItems=true`` zu finden (Mock mit Parameter zuerst registriert)."""
    mock.get(f"{ITEMS}/{item_id}?includeDeletedItems=true", json=item or DELETED)
    mock.get(f"{ITEMS}/{item_id}", status=HTTPStatus.NOT_FOUND)


def _restorable(mock: AiohttpClientMocker, *, restored: dict[str, Any] | None = None) -> None:
    """Standardfall: R1 im Papierkorb, ursprünglicher Ordner /Docs vorhanden, Name dort frei."""
    _in_bin(mock)
    mock.get(str(item_url("/Docs")), json=DOCS)
    mock.get(str(item_url("/Docs/a.txt")), status=HTTPStatus.NOT_FOUND)
    mock.post(f"{ITEMS}/R1/restore", json=restored or {**DELETED, "deleted": None})


# --------------------------------------------------------------------------- Grundablauf


async def test_restore_is_off_by_default_organize_and_confirmable() -> None:
    assert "onedrive_restore" not in default_enabled_tools()
    assert restore_tool.SPEC.level.value == "organize"
    assert "onedrive_restore" in CONFIRMABLE_TOOLS


async def test_restore_to_original_folder_from_audit_log(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    _log_delete(loaded_entry, count=1)
    deleted_at = _audit(loaded_entry)["time"]
    _restorable(aioclient_mock)

    preview = _ok(await _call(loaded_entry, {"item_id": "R1"}))

    assert preview["preview"] == {
        "action": "restore",
        "item_id": "R1",
        "name": "a.txt",
        "type": "file",
        "size": 3,
        "deleted_path": "/Docs/a.txt",
        "deleted_at": deleted_at,
        "count": 1,
        "to": "/Docs/a.txt",
        "target_from": "audit_log",
        "item_from": "graph",
    }
    assert _posts(aioclient_mock) == []
    entry = _audit(loaded_entry)
    assert (entry["tool"], entry["level"], entry["outcome"]) == ("onedrive_restore", "organize", "preview")
    assert (entry["path"], entry["item_id"], entry["target"], entry["count"]) == ("/Docs/a.txt", "R1", "/Docs/a.txt", 1)
    # Das gelöschte Element wird über die ID mit includeDeletedItems=true geholt, der Ordner über seinen Pfad.
    first, second = aioclient_mock.mock_calls[0][1], aioclient_mock.mock_calls[1][1]
    assert "includeDeletedItems" not in first.query
    assert second.query["includeDeletedItems"] == "true"
    assert "deleted" in second.query["$select"].split(",")

    payload = _ok(await _call(loaded_entry, {"item_id": "R1", "confirm_token": preview["confirm_token"]}))

    assert (payload["to"], payload["from"], payload["confirmation"]) == ("/Docs/a.txt", "recycle_bin", "code")
    assert payload["restored"]["path"] == "/Docs/a.txt"
    posts = _posts(aioclient_mock)
    assert posts == [(f"{ITEMS}/R1/restore", {"parentReference": {"id": "D1"}})]  # Zielordner ausdrücklich, kein Name
    entry = _audit(loaded_entry)
    assert (entry["outcome"], entry["detail"], entry["item_id"], entry["target"]) == ("ok", "confirmed_by_code", "R1", "/Docs/a.txt")
    assert (entry["path"], entry["count"]) == ("/Docs/a.txt", 1)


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
    assert len(_posts(aioclient_mock)) == 1
    assert _audit(loaded_entry)["detail"] == "confirmation_skipped"


async def test_folder_count_from_audit_log(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    folder = {"id": "R1", "name": "Alt", "folder": {"childCount": 4}, "eTag": "e", "deleted": {}}
    _log_delete(loaded_entry, path="/Docs/Alt", count=7)
    _in_bin(aioclient_mock, folder)
    aioclient_mock.get(str(item_url("/Docs")), json=DOCS)
    aioclient_mock.get(str(item_url("/Docs/Alt")), status=HTTPStatus.NOT_FOUND)

    preview = _ok(await _call(loaded_entry, {"item_id": "R1"}))["preview"]

    assert (preview["type"], preview["count"], preview["to"]) == ("folder", 7, "/Docs/Alt")


async def test_newest_successful_delete_entry_counts(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    """Nur erfolgreiche Löscheinträge zählen; eine spätere Vorschau mit anderem Pfad wird ignoriert."""
    _log_delete(loaded_entry, path="/Docs/a.txt")
    _log_delete(loaded_entry, path="/Woanders/a.txt", outcome="preview")
    _log_delete(loaded_entry, path="/Fremd/a.txt", item_id="R2")
    _restorable(aioclient_mock)

    preview = _ok(await _call(loaded_entry, {"item_id": "R1"}))["preview"]

    assert (preview["deleted_path"], preview["to"]) == ("/Docs/a.txt", "/Docs/a.txt")


# --------------------------------------------------------------------------- Papierkorb-Prüfung


async def test_item_not_in_recycle_bin(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    live = {**DELETED, "deleted": None, "parentReference": {"path": "/drive/root:/Docs"}}
    aioclient_mock.get(f"{ITEMS}/R1", json=live)

    text = _err(await _call(loaded_entry, {"item_id": "R1"}))

    assert text == "This item is not in the recycle bin; it is at /Docs/a.txt"
    assert _posts(aioclient_mock) == []
    assert len(aioclient_mock.mock_calls) == 1
    entry = _audit(loaded_entry)
    assert (entry["outcome"], entry["error"], entry["item_id"]) == ("error", "not_in_recycle_bin", "R1")


async def test_deleted_facet_without_include_parameter_counts_as_in_bin(
    loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    """Liefert Graph das Element schon ohne Parameter, aber mit Facette ``deleted``, liegt es im Papierkorb."""
    _log_delete(loaded_entry)
    aioclient_mock.get(f"{ITEMS}/R1", json=DELETED)
    aioclient_mock.get(str(item_url("/Docs")), json=DOCS)
    aioclient_mock.get(str(item_url("/Docs/a.txt")), status=HTTPStatus.NOT_FOUND)

    preview = _ok(await _call(loaded_entry, {"item_id": "R1"}))["preview"]

    assert preview["to"] == "/Docs/a.txt"


async def test_item_not_found_anywhere(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    """Graph meldet das Element nicht, und es gibt keinen Löscheintrag: not_found mit Hinweis aufs OneDrive-Web (D43)."""
    _log_delete(loaded_entry, item_id="R2")  # Löscheintrag einer anderen ID zählt nicht
    aioclient_mock.get(f"{ITEMS}/R1", status=HTTPStatus.NOT_FOUND)

    text = _err(await _call(loaded_entry, {"item_id": "R1"}))

    assert text.startswith("No item with this item_id is in the OneDrive recycle bin")
    assert "only items deleted with onedrive_delete" in text
    assert len(aioclient_mock.mock_calls) == 2  # ohne und mit includeDeletedItems
    assert _posts(aioclient_mock) == []
    entry = _audit(loaded_entry)
    assert (entry["error"], entry["item_id"], entry["path"]) == ("not_found", "R1", None)


# --------------------------------------------------------------------------- Graph meldet das Element nicht (D43)


def _not_reported(mock: AiohttpClientMocker) -> None:
    """Live-Test 0.6.0: Graph antwortet ohne und mit ``includeDeletedItems=true`` mit 404."""
    mock.get(f"{ITEMS}/R1?includeDeletedItems=true", status=HTTPStatus.NOT_FOUND)
    mock.get(f"{ITEMS}/R1", status=HTTPStatus.NOT_FOUND)


async def test_restore_from_audit_log_when_graph_does_not_report_item(
    loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    _log_delete(loaded_entry, count=1)
    deleted_at = _audit(loaded_entry)["time"]
    _not_reported(aioclient_mock)
    aioclient_mock.get(str(item_url("/Docs")), json=DOCS)
    aioclient_mock.get(str(item_url("/Docs/a.txt")), status=HTTPStatus.NOT_FOUND)
    aioclient_mock.post(f"{ITEMS}/R1/restore", json={**DELETED, "deleted": None})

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
        "to": "/Docs/a.txt",
        "target_from": "audit_log",
        "item_from": "audit_log",
    }
    assert _posts(aioclient_mock) == []
    assert _audit(loaded_entry)["outcome"] == "preview"

    payload = _ok(await _call(loaded_entry, {"item_id": "R1", "confirm_token": preview["confirm_token"]}))

    assert (payload["to"], payload["restored"]["path"]) == ("/Docs/a.txt", "/Docs/a.txt")
    assert _posts(aioclient_mock) == [(f"{ITEMS}/R1/restore", {"parentReference": {"id": "D1"}})]
    entry = _audit(loaded_entry)
    assert (entry["outcome"], entry["detail"], entry["item_id"]) == ("ok", "confirmed_by_code", "R1")
    assert (entry["path"], entry["target"], entry["count"]) == ("/Docs/a.txt", "/Docs/a.txt", 1)


async def test_fallback_with_destination_and_new_name(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    _log_delete(loaded_entry, path="/Docs/Alt", count=4)
    _not_reported(aioclient_mock)
    aioclient_mock.get(str(item_url("/Archiv")), json=ARCHIVE)
    aioclient_mock.get(str(item_url("/Archiv/Alt")), status=HTTPStatus.NOT_FOUND)
    aioclient_mock.get(str(item_url("/Archiv/Neu")), status=HTTPStatus.NOT_FOUND)
    aioclient_mock.post(f"{ITEMS}/R1/restore", json={"id": "R1", "name": "Alt", "folder": {}})
    aioclient_mock.patch(f"{ITEMS}/R1", json={"id": "R1", "name": "Neu", "folder": {}})
    arguments = {"item_id": "R1", "destination": "/Archiv", "new_name": "Neu"}

    preview = _ok(await _call(loaded_entry, arguments))
    p = preview["preview"]
    assert (p["name"], p["count"], p["to"], p["target_from"], p["item_from"]) == ("Alt", 4, "/Archiv/Neu", "destination", "audit_log")
    _ok(await _call(loaded_entry, {**arguments, "confirm_token": preview["confirm_token"]}))

    assert _posts(aioclient_mock) == [(f"{ITEMS}/R1/restore", {"parentReference": {"id": "D2"}})]
    assert _patches(aioclient_mock) == [(f"{ITEMS}/R1", {"name": "Neu"})]
    assert _audit(loaded_entry)["target"] == "/Archiv/Neu"


async def test_fallback_name_taken_at_target(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    _log_delete(loaded_entry)
    _not_reported(aioclient_mock)
    aioclient_mock.get(str(item_url("/Docs")), json=DOCS)
    aioclient_mock.get(str(item_url("/Docs/a.txt")), json={"id": "NEU", "name": "a.txt", "file": {}})

    text = _err(await _call(loaded_entry, {"item_id": "R1"}))

    assert text == "/Docs/a.txt already exists; give destination"
    entry = _audit(loaded_entry)
    assert (entry["error"], entry["target"], entry["path"]) == ("conflict", "/Docs/a.txt", "/Docs/a.txt")


async def test_fallback_original_folder_missing(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    """Der ursprüngliche Ordner liegt selbst im Papierkorb: wie bisher original_folder_missing (Testfall 1 im Live-Test)."""
    _log_delete(loaded_entry, path="/Alt/Sub/a.txt")
    _not_reported(aioclient_mock)
    aioclient_mock.get(str(item_url("/Alt/Sub")), status=HTTPStatus.NOT_FOUND)
    aioclient_mock.get(f"{GRAPH_BASE_URL}/me/drive/root:/Alt:/children", json={"value": []})  # Rückfall D22

    assert _err(await _call(loaded_entry, {"item_id": "R1"})).startswith("The original folder /Alt/Sub no longer exists")
    assert _audit(loaded_entry)["error"] == "original_folder_missing"


@pytest.mark.parametrize("reported", [False, True])
async def test_restore_not_found_when_executing(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker, reported: bool) -> None:
    """Antwortet Graph beim Wiederherstellen mit 404, liegt das Element nicht (mehr) im Papierkorb."""
    _log_delete(loaded_entry)
    if reported:
        _in_bin(aioclient_mock)
    else:
        _not_reported(aioclient_mock)
    aioclient_mock.get(str(item_url("/Docs")), json=DOCS)
    aioclient_mock.get(str(item_url("/Docs/a.txt")), status=HTTPStatus.NOT_FOUND)
    aioclient_mock.post(f"{ITEMS}/R1/restore", status=HTTPStatus.NOT_FOUND)
    token = _ok(await _call(loaded_entry, {"item_id": "R1"}))["confirm_token"]

    text = _err(await _call(loaded_entry, {"item_id": "R1", "confirm_token": token}))

    assert text == restore_tool.NOT_IN_BIN_MESSAGE
    entry = _audit(loaded_entry)
    assert (entry["error"], entry["item_id"], entry["path"], entry["target"]) == ("not_found", "R1", "/Docs/a.txt", "/Docs/a.txt")


async def test_fallback_token_bound_to_delete_entry(
    loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ohne eTag bindet die Zeit des Löscheintrags: neuer Löscheintrag derselben ID -> changed_since_preview."""
    _log_delete(loaded_entry)
    _not_reported(aioclient_mock)
    aioclient_mock.get(str(item_url("/Docs")), json=DOCS)
    aioclient_mock.get(str(item_url("/Docs/a.txt")), status=HTTPStatus.NOT_FOUND)
    aioclient_mock.post(f"{ITEMS}/R1/restore", json=DELETED)
    token = _ok(await _call(loaded_entry, {"item_id": "R1"}))["confirm_token"]
    audit = loaded_entry.runtime_data.audit.audit
    later = audit._clock() + 5
    monkeypatch.setattr(audit, "_clock", lambda: later)
    _log_delete(loaded_entry)  # gleicher Pfad, gleiche ID, spätere Zeit

    text = _err(await _call(loaded_entry, {"item_id": "R1", "confirm_token": token}))

    assert "changed since the preview" in text
    assert _posts(aioclient_mock) == []


async def test_other_error_with_include_parameter_is_not_a_fallback(
    loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    """Nur ein 404 heißt „Graph meldet das Element nicht“; jeder andere Fehler bricht ohne Rückfall ab."""
    _log_delete(loaded_entry)
    aioclient_mock.get(f"{ITEMS}/R1?includeDeletedItems=true", status=HTTPStatus.BAD_GATEWAY)
    aioclient_mock.get(f"{ITEMS}/R1", status=HTTPStatus.NOT_FOUND)
    aioclient_mock.get(str(item_url("/Docs")), json=DOCS)
    aioclient_mock.get(str(item_url("/Docs/a.txt")), status=HTTPStatus.NOT_FOUND)

    _err(await _call(loaded_entry, {"item_id": "R1"}))

    assert _audit(loaded_entry)["error"] == "server_error"


async def test_error_names_original_path_before_graph(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    """Der Pfad aus dem Löscheintrag steht auch bei einem frühen Graph-Fehler im Audit-Log (D41, D43)."""
    _log_delete(loaded_entry)
    aioclient_mock.get(f"{ITEMS}/R1", status=HTTPStatus.FORBIDDEN)

    _err(await _call(loaded_entry, {"item_id": "R1"}))

    entry = _audit(loaded_entry)
    assert (entry["error"], entry["item_id"], entry["path"]) == ("forbidden", "R1", "/Docs/a.txt")


async def test_other_graph_error_is_not_retried_with_include_parameter(
    loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(f"{ITEMS}/R1", status=HTTPStatus.FORBIDDEN)

    _err(await _call(loaded_entry, {"item_id": "R1"}))

    assert len(aioclient_mock.mock_calls) == 1
    assert _audit(loaded_entry)["error"] == "forbidden"


# --------------------------------------------------------------------------- Argumente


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

    assert _posts(aioclient_mock) == []
    assert _audit(loaded_entry)["error"] == "confirm_token_invalid"


# --------------------------------------------------------------------------- Zielordner und Konflikte


async def test_original_folder_missing(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    """Der ursprüngliche Ordner liegt selbst im Papierkorb (oder wurde verschoben): Fehler mit Hinweis, kein Code."""
    _log_delete(loaded_entry, path="/Alt/Sub/a.txt")
    _in_bin(aioclient_mock)
    aioclient_mock.get(str(item_url("/Alt/Sub")), status=HTTPStatus.NOT_FOUND)
    aioclient_mock.get(f"{GRAPH_BASE_URL}/me/drive/root:/Alt:/children", json={"value": []})  # Rückfall D22

    result = await _call(loaded_entry, {"item_id": "R1"})
    text = _err(result)

    assert text.startswith("The original folder /Alt/Sub no longer exists")
    assert "give destination" in text
    assert "confirm_token" not in result["content"][0]["text"]
    entry = _audit(loaded_entry)
    assert (entry["error"], entry["item_id"], entry["path"]) == ("original_folder_missing", "R1", "/Alt/Sub/a.txt")
    assert "target" not in entry


@pytest.mark.parametrize(
    "at_path",
    [
        {"id": "X", "name": "Docs", "file": {}},  # dort liegt jetzt eine Datei
        {**DOCS, "deleted": {"state": "deleted"}},  # Graph meldet einen gelöschten Ordner
    ],
)
async def test_original_folder_is_not_a_usable_folder(
    loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker, at_path: dict[str, Any]
) -> None:
    _log_delete(loaded_entry)
    _in_bin(aioclient_mock)
    aioclient_mock.get(str(item_url("/Docs")), json=at_path)

    assert "is not a folder" in _err(await _call(loaded_entry, {"item_id": "R1"}))
    assert _audit(loaded_entry)["error"] == "not_a_folder"


async def test_name_taken_at_target(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    _log_delete(loaded_entry)
    _in_bin(aioclient_mock)
    aioclient_mock.get(str(item_url("/Docs")), json=DOCS)
    aioclient_mock.get(str(item_url("/Docs/a.txt")), json={"id": "NEU", "name": "a.txt", "file": {}})

    text = _err(await _call(loaded_entry, {"item_id": "R1"}))

    assert text == "/Docs/a.txt already exists; give destination"
    assert _posts(aioclient_mock) == []
    entry = _audit(loaded_entry)
    assert (entry["error"], entry["target"], entry["path"], entry["item_id"]) == ("conflict", "/Docs/a.txt", "/Docs/a.txt", "R1")


async def test_original_name_taken_even_with_new_name(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    """Graph stellt unter dem ursprünglichen Namen wieder her und benennt sonst das vorhandene Element um (D44):
    Der ursprüngliche Name muss auch mit new_name frei sein."""
    _log_delete(loaded_entry)
    _in_bin(aioclient_mock)
    aioclient_mock.get(str(item_url("/Docs")), json=DOCS)
    aioclient_mock.get(str(item_url("/Docs/a.txt")), json={"id": "NEU", "name": "a.txt", "file": {}})
    aioclient_mock.get(str(item_url("/Docs/b.txt")), status=HTTPStatus.NOT_FOUND)

    text = _err(await _call(loaded_entry, {"item_id": "R1", "new_name": "b.txt"}))

    assert text == "/Docs/a.txt already exists; give destination (OneDrive restores under the original name)"
    assert _posts(aioclient_mock) == []
    entry = _audit(loaded_entry)
    assert (entry["error"], entry["target"]) == ("conflict", "/Docs/a.txt")


async def test_new_name_taken(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    _log_delete(loaded_entry)
    _in_bin(aioclient_mock)
    aioclient_mock.get(str(item_url("/Docs")), json=DOCS)
    aioclient_mock.get(str(item_url("/Docs/a.txt")), status=HTTPStatus.NOT_FOUND)
    aioclient_mock.get(str(item_url("/Docs/b.txt")), json={"id": "NEU", "name": "b.txt", "file": {}})

    text = _err(await _call(loaded_entry, {"item_id": "R1", "new_name": "b.txt"}))

    assert text == "/Docs/b.txt already exists; give another new_name or destination"
    assert _posts(aioclient_mock) == []
    assert (_audit(loaded_entry)["error"], _audit(loaded_entry)["target"]) == ("conflict", "/Docs/b.txt")


async def test_new_name(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    _log_delete(loaded_entry)
    _in_bin(aioclient_mock)
    aioclient_mock.get(str(item_url("/Docs")), json=DOCS)
    aioclient_mock.get(str(item_url("/Docs/a.txt")), status=HTTPStatus.NOT_FOUND)
    aioclient_mock.get(str(item_url("/Docs/b.txt")), status=HTTPStatus.NOT_FOUND)
    # Graph ignoriert "name" und stellt unter dem ursprünglichen Namen wieder her (D44); danach wird umbenannt.
    aioclient_mock.post(f"{ITEMS}/R1/restore", json={**DELETED, "deleted": None})
    aioclient_mock.patch(f"{ITEMS}/R1", json={**DELETED, "deleted": None, "name": "b.txt"})

    preview = _ok(await _call(loaded_entry, {"item_id": "R1", "new_name": " b.txt "}))
    assert (preview["preview"]["to"], preview["preview"]["name"]) == ("/Docs/b.txt", "a.txt")
    payload = _ok(await _call(loaded_entry, {"item_id": "R1", "new_name": " b.txt ", "confirm_token": preview["confirm_token"]}))

    assert (payload["to"], payload["restored"]["path"], payload["restored"]["name"]) == ("/Docs/b.txt", "/Docs/b.txt", "b.txt")
    assert _posts(aioclient_mock) == [(f"{ITEMS}/R1/restore", {"parentReference": {"id": "D1"}})]  # nie "name"
    assert _patches(aioclient_mock) == [(f"{ITEMS}/R1", {"name": "b.txt"})]
    assert _audit(loaded_entry)["target"] == "/Docs/b.txt"


async def test_new_name_equal_to_original_needs_no_rename(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    _log_delete(loaded_entry)
    _restorable(aioclient_mock)
    token = _ok(await _call(loaded_entry, {"item_id": "R1", "new_name": "a.txt"}))["confirm_token"]

    _ok(await _call(loaded_entry, {"item_id": "R1", "new_name": "a.txt", "confirm_token": token}))

    assert len(_posts(aioclient_mock)) == 1
    assert _patches(aioclient_mock) == []


async def test_rename_after_restore_fails(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    """Wiederhergestellt, aber nicht umbenannt: Fehler mit dem tatsächlichen Pfad, auch im Audit-Log."""
    _log_delete(loaded_entry)
    _restorable(aioclient_mock)
    aioclient_mock.get(str(item_url("/Docs/b.txt")), status=HTTPStatus.NOT_FOUND)
    aioclient_mock.patch(f"{ITEMS}/R1", status=HTTPStatus.CONFLICT)
    token = _ok(await _call(loaded_entry, {"item_id": "R1", "new_name": "b.txt"}))["confirm_token"]

    text = _err(await _call(loaded_entry, {"item_id": "R1", "new_name": "b.txt", "confirm_token": token}))

    assert text.startswith("Restored to /Docs/a.txt, but renaming it to b.txt failed:")
    entry = _audit(loaded_entry)
    assert (entry["outcome"], entry["error"], entry["target"], entry["item_id"]) == ("error", "conflict", "/Docs/a.txt", "R1")


async def test_destination(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    _log_delete(loaded_entry)
    _restorable(aioclient_mock)
    aioclient_mock.get(str(item_url("/Archiv")), json=ARCHIVE)
    aioclient_mock.get(str(item_url("/Archiv/a.txt")), status=HTTPStatus.NOT_FOUND)

    preview = _ok(await _call(loaded_entry, {"item_id": "R1", "destination": "/Archiv/"}))
    assert (preview["preview"]["to"], preview["preview"]["target_from"]) == ("/Archiv/a.txt", "destination")
    _ok(await _call(loaded_entry, {"item_id": "R1", "destination": "/Archiv/", "confirm_token": preview["confirm_token"]}))

    assert _posts(aioclient_mock) == [(f"{ITEMS}/R1/restore", {"parentReference": {"id": "D2"}})]
    entry = _audit(loaded_entry)
    assert (entry["path"], entry["target"]) == ("/Docs/a.txt", "/Archiv/a.txt")


async def test_destination_root(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    _in_bin(aioclient_mock)
    aioclient_mock.get(str(drive_root_url()), json={"id": "ROOT", "name": "root", "folder": {}, "root": {}})
    aioclient_mock.get(str(item_url("/a.txt")), status=HTTPStatus.NOT_FOUND)

    preview = _ok(await _call(loaded_entry, {"item_id": "R1", "destination": "/"}))["preview"]

    assert (preview["to"], preview["deleted_path"], preview["count"]) == ("/a.txt", None, 1)


async def test_destination_missing(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    _in_bin(aioclient_mock)
    aioclient_mock.get(str(item_url("/Gibtsnicht")), status=HTTPStatus.NOT_FOUND)
    aioclient_mock.get(f"{GRAPH_BASE_URL}/me/drive/root/children", json={"value": []})  # Rückfall D22

    text = _err(await _call(loaded_entry, {"item_id": "R1", "destination": "/Gibtsnicht"}))

    assert text == "/Gibtsnicht does not exist"
    assert _audit(loaded_entry)["error"] == "not_found"


async def test_original_folder_from_graph_without_audit_entry(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    """Im Web gelöscht (kein Audit-Eintrag): ursprünglicher Ordner aus ``parentReference`` von Graph."""
    _in_bin(aioclient_mock, {**DELETED, "parentReference": {"id": "D1"}})
    aioclient_mock.get(f"{ITEMS}/D1", json=DOCS)
    aioclient_mock.get(str(item_url("/Docs/a.txt")), status=HTTPStatus.NOT_FOUND)
    aioclient_mock.post(f"{ITEMS}/R1/restore", json=DELETED)

    preview = _ok(await _call(loaded_entry, {"item_id": "R1"}))
    p = preview["preview"]
    assert (p["to"], p["target_from"], p["deleted_path"], p["deleted_at"], p["count"]) == ("/Docs/a.txt", "graph", None, None, 1)
    _ok(await _call(loaded_entry, {"item_id": "R1", "confirm_token": preview["confirm_token"]}))

    assert _posts(aioclient_mock) == [(f"{ITEMS}/R1/restore", {"parentReference": {"id": "D1"}})]
    entry = _audit(loaded_entry)
    assert (entry["path"], entry["target"], entry["item_id"]) == (None, "/Docs/a.txt", "R1")


async def test_graph_parent_is_root(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    _in_bin(aioclient_mock, {**DELETED, "parentReference": {"id": "ROOT"}})
    aioclient_mock.get(f"{ITEMS}/ROOT", json={"id": "ROOT", "name": "root", "folder": {}, "root": {}})
    aioclient_mock.get(str(item_url("/a.txt")), status=HTTPStatus.NOT_FOUND)

    assert _ok(await _call(loaded_entry, {"item_id": "R1"}))["preview"]["to"] == "/a.txt"


@pytest.mark.parametrize(
    ("parent", "code"),
    [
        ({"status": HTTPStatus.NOT_FOUND}, "original_folder_missing"),
        ({"json": {**DOCS, "deleted": {}}}, "original_folder_missing"),
        ({"json": {"id": "D1", "name": "Docs", "folder": {}}}, "destination_required"),  # Pfad unbekannt
    ],
)
async def test_graph_parent_unusable(
    loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker, parent: dict[str, Any], code: str
) -> None:
    _in_bin(aioclient_mock, {**DELETED, "parentReference": {"id": "D1"}})
    aioclient_mock.get(f"{ITEMS}/D1", **parent)

    text = _err(await _call(loaded_entry, {"item_id": "R1"}))

    assert "give destination" in text
    assert _posts(aioclient_mock) == []
    assert _audit(loaded_entry)["error"] == code


async def test_unknown_original_location_requires_destination(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    _in_bin(aioclient_mock)  # weder Audit-Eintrag noch parentReference

    text = _err(await _call(loaded_entry, {"item_id": "R1"}))

    assert text.startswith("The original location of this item is unknown")
    assert _audit(loaded_entry)["error"] == "destination_required"


async def test_truncated_audit_path_falls_back_to_graph(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    """Ein gekürzter Pfad im Audit-Log (…) ist kein gültiger Pfad und wird nicht als Ziel benutzt."""
    _log_delete(loaded_entry, path="/" + "x" * 500)
    _in_bin(aioclient_mock, {**DELETED, "parentReference": {"id": "D1"}})
    aioclient_mock.get(f"{ITEMS}/D1", json=DOCS)
    aioclient_mock.get(str(item_url("/Docs/a.txt")), status=HTTPStatus.NOT_FOUND)

    preview = _ok(await _call(loaded_entry, {"item_id": "R1"}))["preview"]

    assert (preview["to"], preview["target_from"], preview["deleted_path"]) == ("/Docs/a.txt", "graph", None)


# --------------------------------------------------------------------------- Bindung an den Stand und Ausführung


@pytest.mark.parametrize(
    "change",
    [
        {"folder": {**DOCS, "id": "D9"}},  # anderer Ordner unter demselben Pfad
        {"item": {**DELETED, "eTag": '"{R1},5"'}},  # Element im Papierkorb verändert
    ],
)
async def test_changed_since_preview(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker, change: dict[str, Any]) -> None:
    _log_delete(loaded_entry)
    _restorable(aioclient_mock)
    token = _ok(await _call(loaded_entry, {"item_id": "R1"}))["confirm_token"]
    aioclient_mock.clear_requests()
    _in_bin(aioclient_mock, change.get("item"))
    aioclient_mock.get(str(item_url("/Docs")), json=change.get("folder", DOCS))
    aioclient_mock.get(str(item_url("/Docs/a.txt")), status=HTTPStatus.NOT_FOUND)
    aioclient_mock.post(f"{ITEMS}/R1/restore", json=DELETED)

    text = _err(await _call(loaded_entry, {"item_id": "R1", "confirm_token": token}))

    assert "changed since the preview" in text
    assert _posts(aioclient_mock) == []
    assert _audit(loaded_entry)["error"] == "changed_since_preview"


async def test_token_bound_to_name_without_etag(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    """Ohne eTag bindet der Name: heißt das Element bei der Bestätigung anders, wird nichts getan."""
    no_etag = {k: v for k, v in DELETED.items() if k != "eTag"}
    _in_bin(aioclient_mock, {**no_etag, "parentReference": {"id": "D1"}})
    aioclient_mock.get(f"{ITEMS}/D1", json=DOCS)
    aioclient_mock.get(str(item_url("/Docs/a.txt")), status=HTTPStatus.NOT_FOUND)
    token = _ok(await _call(loaded_entry, {"item_id": "R1"}))["confirm_token"]
    aioclient_mock.clear_requests()
    _in_bin(aioclient_mock, {**no_etag, "name": "c.txt", "parentReference": {"id": "D1"}})
    aioclient_mock.get(f"{ITEMS}/D1", json=DOCS)
    aioclient_mock.get(str(item_url("/Docs/c.txt")), status=HTTPStatus.NOT_FOUND)
    aioclient_mock.post(f"{ITEMS}/R1/restore", json=DELETED)

    text = _err(await _call(loaded_entry, {"item_id": "R1", "confirm_token": token}))

    assert "changed since the preview" in text
    assert _posts(aioclient_mock) == []


async def test_name_taken_between_preview_and_confirmation(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    _log_delete(loaded_entry)
    _restorable(aioclient_mock)
    token = _ok(await _call(loaded_entry, {"item_id": "R1"}))["confirm_token"]
    aioclient_mock.clear_requests()
    _in_bin(aioclient_mock)
    aioclient_mock.get(str(item_url("/Docs")), json=DOCS)
    aioclient_mock.get(str(item_url("/Docs/a.txt")), json={"id": "NEU", "name": "a.txt", "file": {}})

    assert "already exists" in _err(await _call(loaded_entry, {"item_id": "R1", "confirm_token": token}))
    assert _posts(aioclient_mock) == []


async def test_graph_conflict_on_restore(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    """Lehnt Graph beim Wiederherstellen ab (z. B. Name inzwischen vergeben), steht das Ziel trotzdem im Audit-Log."""
    _log_delete(loaded_entry)
    _in_bin(aioclient_mock)
    aioclient_mock.get(str(item_url("/Docs")), json=DOCS)
    aioclient_mock.get(str(item_url("/Docs/a.txt")), status=HTTPStatus.NOT_FOUND)
    aioclient_mock.post(f"{ITEMS}/R1/restore", status=HTTPStatus.CONFLICT)
    token = _ok(await _call(loaded_entry, {"item_id": "R1"}))["confirm_token"]

    _err(await _call(loaded_entry, {"item_id": "R1", "confirm_token": token}))

    entry = _audit(loaded_entry)
    assert (entry["error"], entry["target"], entry["item_id"], entry["path"]) == ("conflict", "/Docs/a.txt", "R1", "/Docs/a.txt")


async def test_restored_path_uses_name_from_graph(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    """Meldet Graph einen anderen Namen zurück, nennt die Antwort den tatsächlichen Pfad."""
    _log_delete(loaded_entry)
    _restorable(aioclient_mock, restored={**DELETED, "name": "a (1).txt"})
    token = _ok(await _call(loaded_entry, {"item_id": "R1"}))["confirm_token"]

    payload = _ok(await _call(loaded_entry, {"item_id": "R1", "confirm_token": token}))

    assert (payload["to"], payload["restored"]["path"]) == ("/Docs/a (1).txt", "/Docs/a (1).txt")
    assert _audit(loaded_entry)["target"] == "/Docs/a (1).txt"  # D44: tatsächlicher Pfad, nicht der geplante


async def test_token_used_once(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    _log_delete(loaded_entry)
    _restorable(aioclient_mock)
    token = _ok(await _call(loaded_entry, {"item_id": "R1"}))["confirm_token"]
    _ok(await _call(loaded_entry, {"item_id": "R1", "confirm_token": token}))

    text = _err(await _call(loaded_entry, {"item_id": "R1", "confirm_token": token}))

    assert "confirm_token is invalid" in text
    assert len(_posts(aioclient_mock)) == 1
