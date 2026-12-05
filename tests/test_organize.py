"""Ordnende Tools (M4): Zwei-Schritt-Ablauf mit Bestätigungscode, Ordner, Upload, Verschieben, Umbenennen."""

from __future__ import annotations

import base64
import json
import unicodedata
from http import HTTPStatus
from typing import Any

import pytest
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.onedrive_mcp.client.graph import children_url, content_upload_url, item_url, upload_session_url
from custom_components.onedrive_mcp.const import (
    CONF_CREATE_MISSING_FOLDERS,
    CONF_DIRECT_UPLOAD_TYPES,
    CONF_ENABLED_TOOLS,
    CONF_MAX_UPLOAD_MB,
    CONF_TOOLS_WITHOUT_CONFIRMATION,
    GRAPH_BASE_URL,
    UPLOAD_CHUNK_BYTES,
)
from custom_components.onedrive_mcp.mcp.protocol import REQUEST_USER
from custom_components.onedrive_mcp.mcp.registry import TOOL_NAMES

from .conftest import rpc

ROOT = f"{GRAPH_BASE_URL}/me/drive/root"
FOLDER = {"id": "D1", "name": "Archiv", "folder": {"childCount": 0}}
FILE = {"id": "F1", "name": "a.txt", "size": 3, "lastModifiedDateTime": "2026-12-01T10:00:00Z", "file": {}}
UPLOAD_HOST = "https://api.onedrive.com/rup/abc123"


@pytest.fixture(autouse=True)
def all_tools(hass: HomeAssistant, loaded_entry: MockConfigEntry) -> None:
    """Alle Tools eingeschaltet (ändernde Tools sind sonst aus, D10)."""
    hass.config_entries.async_update_entry(loaded_entry, options={CONF_ENABLED_TOOLS: sorted(TOOL_NAMES)})


def _set_options(hass: HomeAssistant, entry: MockConfigEntry, **options: Any) -> None:
    hass.config_entries.async_update_entry(entry, options={**entry.options, **options})


async def _call(entry: MockConfigEntry, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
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


def _writes(mock: AiohttpClientMocker) -> list[tuple[str, str, Any]]:
    return [(method.upper(), str(url).split("?")[0], data) for method, url, data, _headers in mock.mock_calls if method.upper() != "GET"]


async def _confirmed(entry: MockConfigEntry, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """Vorschau holen, dann mit Code bestätigen; gibt das Ergebnis der Ausführung zurück."""
    preview = _ok(await _call(entry, name, arguments))
    assert "confirm_token" in preview
    return await _call(entry, name, {**arguments, "confirm_token": preview["confirm_token"]})


# --------------------------------------------------------------------------- Zwei-Schritt-Ablauf (am Beispiel Ordner)


async def test_create_folder_preview_changes_nothing(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    aioclient_mock.get(str(item_url("/Neu")), status=HTTPStatus.NOT_FOUND)

    payload = _ok(await _call(loaded_entry, "onedrive_create_folder", {"path": "/Neu/Sub"}))

    assert payload["preview"] == {"action": "create_folder", "path": "/Neu/Sub", "creates": ["/Neu", "/Neu/Sub"]}
    assert payload["expires_in_seconds"] == 300
    assert _writes(aioclient_mock) == []
    entry = _audit(loaded_entry)[0]
    assert (entry["tool"], entry["level"], entry["outcome"], entry["path"], entry["count"]) == (
        "onedrive_create_folder",
        "organize",
        "preview",
        "/Neu/Sub",
        2,
    )


async def test_create_folder_with_code(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    aioclient_mock.get(str(item_url("/Neu")), status=HTTPStatus.NOT_FOUND)
    aioclient_mock.post(str(children_url("/")), status=HTTPStatus.CREATED, json={"id": "N1", "name": "Neu", "folder": {}})
    aioclient_mock.post(str(children_url("/Neu")), status=HTTPStatus.CREATED, json={"id": "N2", "name": "Sub", "folder": {}})

    payload = _ok(await _confirmed(loaded_entry, "onedrive_create_folder", {"path": "/Neu/Sub"}))

    assert payload["created"] == ["/Neu", "/Neu/Sub"]
    assert payload["confirmation"] == "code"
    assert _writes(aioclient_mock) == [
        ("POST", f"{ROOT}/children", {"name": "Neu", "folder": {}, "@microsoft.graph.conflictBehavior": "fail"}),
        ("POST", f"{ROOT}:/Neu:/children", {"name": "Sub", "folder": {}, "@microsoft.graph.conflictBehavior": "fail"}),
    ]
    entry = _audit(loaded_entry)[0]
    assert (entry["outcome"], entry["detail"]) == ("ok", "confirmed_by_code")


@pytest.mark.parametrize(
    "token_change",
    ["garbage", "reuse", "other_params"],
)
async def test_invalid_code_changes_nothing(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker, token_change: str) -> None:
    aioclient_mock.get(str(item_url("/Neu")), status=HTTPStatus.NOT_FOUND)
    aioclient_mock.get(str(item_url("/Andere")), status=HTTPStatus.NOT_FOUND)
    aioclient_mock.post(str(children_url("/")), status=HTTPStatus.CREATED, json={"id": "N1", "name": "Neu", "folder": {}})
    token = _ok(await _call(loaded_entry, "onedrive_create_folder", {"path": "/Neu"}))["confirm_token"]
    path = "/Neu"
    if token_change == "garbage":
        token = "abc.def"
    elif token_change == "reuse":
        _ok(await _call(loaded_entry, "onedrive_create_folder", {"path": "/Neu", "confirm_token": token}))
        aioclient_mock.clear_requests()
        aioclient_mock.get(str(item_url("/Neu")), status=HTTPStatus.NOT_FOUND)
        aioclient_mock.post(str(children_url("/")), status=HTTPStatus.CREATED, json={"id": "N1", "name": "Neu", "folder": {}})
    else:
        path = "/Andere"

    text = _err(await _call(loaded_entry, "onedrive_create_folder", {"path": path, "confirm_token": token}))

    assert "confirm_token is invalid" in text
    assert _writes(aioclient_mock) == []
    assert _audit(loaded_entry)[0]["error"] == "confirm_token_invalid"


async def test_skip_confirmation_executes_at_once(
    hass: HomeAssistant, loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    _set_options(hass, loaded_entry, **{CONF_TOOLS_WITHOUT_CONFIRMATION: ["onedrive_create_folder"]})
    aioclient_mock.get(str(item_url("/Neu")), status=HTTPStatus.NOT_FOUND)
    aioclient_mock.post(str(children_url("/")), status=HTTPStatus.CREATED, json={"id": "N1", "name": "Neu", "folder": {}})

    payload = _ok(await _call(loaded_entry, "onedrive_create_folder", {"path": "/Neu"}))

    assert payload["confirmation"] == "skipped"
    assert "confirm_token" not in payload
    assert len(_writes(aioclient_mock)) == 1
    assert _audit(loaded_entry)[0]["detail"] == "confirmation_skipped"


async def test_skip_option_ignored_for_read_tools(hass: HomeAssistant, loaded_entry: MockConfigEntry) -> None:
    """Nur bestätigungspflichtige Tools lassen sich ausnehmen (der Options-Flow prüft das, hier die Laufzeit)."""
    from custom_components.onedrive_mcp.mcp.registry import skips_confirmation  # noqa: PLC0415

    assert skips_confirmation({CONF_TOOLS_WITHOUT_CONFIRMATION: ["onedrive_list"]}, "onedrive_list") is False
    assert skips_confirmation({CONF_TOOLS_WITHOUT_CONFIRMATION: "onedrive_move"}, "onedrive_move") is False


async def test_state_changed_between_preview_and_code(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    """Existiert der Ordner beim Bestätigen schon, wird nichts getan (der Plan wird neu geprüft)."""
    aioclient_mock.get(str(item_url("/Neu")), status=HTTPStatus.NOT_FOUND)
    token = _ok(await _call(loaded_entry, "onedrive_create_folder", {"path": "/Neu"}))["confirm_token"]
    aioclient_mock.clear_requests()
    aioclient_mock.get(str(item_url("/Neu")), json={"id": "X", "name": "Neu", "folder": {}})

    text = _err(await _call(loaded_entry, "onedrive_create_folder", {"path": "/Neu", "confirm_token": token}))

    assert "already exists" in text
    assert _writes(aioclient_mock) == []


async def test_create_folder_rules(hass: HomeAssistant, loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    aioclient_mock.get(str(item_url("/Da")), json={"id": "X", "name": "Da", "folder": {}})
    aioclient_mock.get(str(item_url("/Datei.txt")), json=FILE)
    aioclient_mock.get(str(item_url("/Fehlt")), status=HTTPStatus.NOT_FOUND)

    assert "already exists" in _err(await _call(loaded_entry, "onedrive_create_folder", {"path": "/Da"}))
    assert "is a file" in _err(await _call(loaded_entry, "onedrive_create_folder", {"path": "/Datei.txt/Sub"}))
    assert "root" in _err(await _call(loaded_entry, "onedrive_create_folder", {"path": "/"}))

    # Ohne "Fehlende Zwischenordner anlegen" darf nur die letzte Ebene fehlen.
    _set_options(hass, loaded_entry, **{CONF_CREATE_MISSING_FOLDERS: False})
    text = _err(await _call(loaded_entry, "onedrive_create_folder", {"path": "/Fehlt/Sub"}))
    assert "Folder /Fehlt does not exist" in text
    assert _audit(loaded_entry)[0]["error"] == "parent_missing"
    assert _ok(await _call(loaded_entry, "onedrive_create_folder", {"path": "/Fehlt"}))["preview"]["creates"] == ["/Fehlt"]
    assert _writes(aioclient_mock) == []


# --------------------------------------------------------------------------- onedrive_write_file


async def test_upload_text(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    target = str(item_url("/Docs/neu.txt"))
    aioclient_mock.get(target, status=HTTPStatus.NOT_FOUND)
    aioclient_mock.get(str(item_url("/Docs")), json={"id": "D", "name": "Docs", "folder": {}})
    aioclient_mock.put(str(content_upload_url("/Docs/neu.txt")), status=HTTPStatus.CREATED, json={**FILE, "name": "neu.txt", "size": 7})

    preview = _ok(await _call(loaded_entry, "onedrive_write_file", {"path": "/Docs/neu.txt", "text": "Grüße"}))
    assert preview["preview"] == {"action": "upload", "path": "/Docs/neu.txt", "size": 7, "replaces": None, "creates_folders": []}
    assert _writes(aioclient_mock) == []

    payload = _ok(
        await _call(
            loaded_entry, "onedrive_write_file", {"path": "/Docs/neu.txt", "text": "Grüße", "confirm_token": preview["confirm_token"]}
        )
    )

    assert payload["uploaded"]["name"] == "neu.txt"
    assert payload["replaced"] is False
    put = next(call for call in aioclient_mock.mock_calls if call[0].upper() == "PUT")
    assert put[1].query["@microsoft.graph.conflictBehavior"] == "fail"
    assert put[2] == "Grüße".encode()
    audit = _audit(loaded_entry)[0]
    assert (audit["tool"], audit["outcome"], audit["path"]) == ("onedrive_write_file", "ok", "/Docs/neu.txt")
    assert "Grüße" not in json.dumps(_audit(loaded_entry, 5))  # nie Inhalte im Audit-Log


async def test_upload_existing_needs_overwrite(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    aioclient_mock.get(str(item_url("/a.txt")), json=FILE)
    aioclient_mock.put(str(content_upload_url("/a.txt")), json=FILE)

    text = _err(await _call(loaded_entry, "onedrive_write_file", {"path": "/a.txt", "text": "neu"}))
    assert "already exists; set overwrite=true" in text

    payload = _ok(await _confirmed(loaded_entry, "onedrive_write_file", {"path": "/a.txt", "text": "neu", "overwrite": True}))
    assert payload["replaced"] is True
    put = next(call for call in aioclient_mock.mock_calls if call[0].upper() == "PUT")
    assert put[1].query["@microsoft.graph.conflictBehavior"] == "replace"


async def test_upload_preview_says_it_replaces(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    aioclient_mock.get(str(item_url("/a.txt")), json=FILE)
    preview = _ok(await _call(loaded_entry, "onedrive_write_file", {"path": "/a.txt", "text": "x", "overwrite": True}))["preview"]
    assert preview["replaces"]["name"] == "a.txt"
    assert preview["replaces"]["size"] == 3


async def test_code_is_bound_to_content(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    """Ein Code für Inhalt A lädt nicht Inhalt B hoch."""
    aioclient_mock.get(str(item_url("/a.txt")), status=HTTPStatus.NOT_FOUND)
    token = _ok(await _call(loaded_entry, "onedrive_write_file", {"path": "/a.txt", "text": "A"}))["confirm_token"]

    text = _err(await _call(loaded_entry, "onedrive_write_file", {"path": "/a.txt", "text": "B", "confirm_token": token}))

    assert "confirm_token is invalid" in text
    assert _writes(aioclient_mock) == []


async def test_upload_creates_missing_folders(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    aioclient_mock.get(str(item_url("/P/2027/b.bin")), status=HTTPStatus.NOT_FOUND)
    aioclient_mock.get(str(item_url("/P")), json={"id": "P", "name": "P", "folder": {}})
    aioclient_mock.get(str(item_url("/P/2027")), status=HTTPStatus.NOT_FOUND)
    aioclient_mock.post(str(children_url("/P")), status=HTTPStatus.CREATED, json={"id": "Y", "name": "2027", "folder": {}})
    aioclient_mock.put(str(content_upload_url("/P/2027/b.bin")), status=HTTPStatus.CREATED, json={**FILE, "name": "b.bin"})
    data = base64.b64encode(b"\x00\x01binary").decode()  # keine Art des Direkt-Uploads (D51)

    preview = _ok(await _call(loaded_entry, "onedrive_write_file", {"path": "/P/2027/b.bin", "base64": data}))
    assert preview["preview"]["creates_folders"] == ["/P/2027"]
    payload = _ok(
        await _call(
            loaded_entry, "onedrive_write_file", {"path": "/P/2027/b.bin", "base64": data, "confirm_token": preview["confirm_token"]}
        )
    )

    assert payload["created_folders"] == ["/P/2027"]
    assert [write[0] for write in _writes(aioclient_mock)] == ["POST", "PUT"]
    assert _writes(aioclient_mock)[1][2] == b"\x00\x01binary"


async def test_upload_missing_folder_when_option_off(
    hass: HomeAssistant, loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    _set_options(hass, loaded_entry, **{CONF_CREATE_MISSING_FOLDERS: False})
    aioclient_mock.get(str(item_url("/P/b.txt")), status=HTTPStatus.NOT_FOUND)
    aioclient_mock.get(str(item_url("/P")), status=HTTPStatus.NOT_FOUND)

    text = _err(await _call(loaded_entry, "onedrive_write_file", {"path": "/P/b.txt", "text": "x"}))

    assert "Folder /P does not exist" in text


@pytest.mark.parametrize(
    ("arguments", "fragment"),
    [
        ({"path": "/a.txt"}, "exactly one of text or base64"),
        ({"path": "/a.txt", "text": "x", "base64": "eA=="}, "exactly one of text or base64"),
        ({"path": "/a.txt", "base64": "kein base64!"}, "not valid Base64"),
        ({"path": "/a.txt", "text": 5}, "text must be a string"),
        ({"path": "/a.txt", "text": "x", "overwrite": "ja"}, "overwrite must be"),
        ({"path": "/", "text": "x"}, "root"),
        ({"path": "/a.txt", "text": "x", "confirm_token": 5}, "confirm_token must be"),
        ({"path": "/a.txt", "text": "x", "mode": "fast"}, "Unknown argument"),
    ],
)
async def test_upload_invalid_arguments(
    loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker, arguments: dict[str, Any], fragment: str
) -> None:
    aioclient_mock.get(str(item_url("/a.txt")), status=HTTPStatus.NOT_FOUND)
    assert fragment in _err(await _call(loaded_entry, "onedrive_write_file", arguments))
    assert _writes(aioclient_mock) == []


async def test_upload_limit(hass: HomeAssistant, loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    _set_options(hass, loaded_entry, **{CONF_MAX_UPLOAD_MB: 1})
    too_big = base64.b64encode(b"x" * (1024 * 1024 + 1)).decode()

    text = _err(await _call(loaded_entry, "onedrive_write_file", {"path": "/gross.bin", "base64": too_big}))

    assert "larger than the upload limit (1 MB)" in text
    assert _audit(loaded_entry)[0]["error"] == "too_large"
    assert aioclient_mock.call_count == 0


async def test_large_upload_uses_session_without_token(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    """Über 4 MB: Upload-Session, Teilstücke ohne Authorization-Header mit korrektem Content-Range."""
    data = bytes(range(256)) * (5 * 1024 * 1024 // 256)  # 5 MiB
    aioclient_mock.get(str(item_url("/big.bin")), status=HTTPStatus.NOT_FOUND)
    aioclient_mock.post(str(upload_session_url("/big.bin")), json={"uploadUrl": UPLOAD_HOST})
    calls = iter(
        [(HTTPStatus.ACCEPTED, {"nextExpectedRanges": ["x"]}), (HTTPStatus.CREATED, {**FILE, "name": "big.bin", "size": len(data)})]
    )

    async def _chunk(method: str, url: Any, body: Any) -> Any:
        from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMockResponse  # noqa: PLC0415

        status, payload = next(calls)
        return AiohttpClientMockResponse(method, url, status=status, json=payload)

    aioclient_mock.put(UPLOAD_HOST, side_effect=_chunk)
    encoded = base64.b64encode(data).decode()

    payload = _ok(await _confirmed(loaded_entry, "onedrive_write_file", {"path": "/big.bin", "base64": encoded}))

    assert payload["uploaded"]["size"] == len(data)
    puts = [call for call in aioclient_mock.mock_calls if call[0].upper() == "PUT"]
    assert [call[3]["Content-Range"] for call in puts] == [
        f"bytes 0-{UPLOAD_CHUNK_BYTES - 1}/{len(data)}",
        f"bytes {UPLOAD_CHUNK_BYTES}-{len(data) - 1}/{len(data)}",
    ]
    assert all("Authorization" not in call[3] for call in puts)
    assert b"".join(call[2] for call in puts) == data
    session_call = next(call for call in aioclient_mock.mock_calls if call[0].upper() == "POST")
    assert session_call[2] == {"item": {"@microsoft.graph.conflictBehavior": "fail"}}
    assert session_call[3]["Authorization"] == "Bearer mock-access-token"


async def test_large_upload_failure_cancels_session(
    hass: HomeAssistant, loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    data = b"y" * (5 * 1024 * 1024)
    aioclient_mock.get(str(item_url("/big.bin")), status=HTTPStatus.NOT_FOUND)
    aioclient_mock.post(str(upload_session_url("/big.bin")), json={"uploadUrl": UPLOAD_HOST})
    aioclient_mock.put(UPLOAD_HOST, status=HTTPStatus.INSUFFICIENT_STORAGE)
    aioclient_mock.delete(UPLOAD_HOST, status=HTTPStatus.NO_CONTENT)

    text = _err(await _confirmed(loaded_entry, "onedrive_write_file", {"path": "/big.bin", "base64": base64.b64encode(data).decode()}))

    assert text == "OneDrive has not enough free space (code: insufficient_storage)"
    assert [write[0] for write in _writes(aioclient_mock)] == ["POST", "PUT", "DELETE"]
    await hass.async_block_till_done()
    assert not hass.config_entries.flow.async_progress()  # kein Reauth wegen der Upload-Adresse


@pytest.mark.parametrize("upload_url", ["http://api.onedrive.com/rup/x", "https://127.0.0.1/x", None])
async def test_unsafe_upload_url_refused(
    loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker, upload_url: str | None
) -> None:
    data = b"z" * (5 * 1024 * 1024)
    aioclient_mock.get(str(item_url("/big.bin")), status=HTTPStatus.NOT_FOUND)
    aioclient_mock.post(str(upload_session_url("/big.bin")), json={"uploadUrl": upload_url} if upload_url else {})

    text = _err(await _confirmed(loaded_entry, "onedrive_write_file", {"path": "/big.bin", "base64": base64.b64encode(data).decode()}))

    assert "invalid upload link" in text
    assert [write[0] for write in _writes(aioclient_mock)] == ["POST"]


async def test_upload_conflict_from_graph(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    """Entsteht die Datei zwischen Prüfung und Upload, verhindert conflictBehavior=fail das Überschreiben."""
    aioclient_mock.get(str(item_url("/a.txt")), status=HTTPStatus.NOT_FOUND)
    aioclient_mock.put(str(content_upload_url("/a.txt")), status=HTTPStatus.CONFLICT, json={"error": {"code": "nameAlreadyExists"}})

    text = _err(await _confirmed(loaded_entry, "onedrive_write_file", {"path": "/a.txt", "text": "x"}))

    assert text == "An item with this name already exists in the target folder (code: conflict)"
    assert _audit(loaded_entry)[0]["error"] == "conflict"


# --------------------------------------------------------------------------- onedrive_move


def _move_mocks(mock: AiohttpClientMocker, *, conflict: bool = False) -> None:
    mock.get(str(item_url("/a.txt")), json=FILE)
    mock.get(str(item_url("/Archiv")), json=FOLDER)
    if conflict:
        mock.get(str(item_url("/Archiv/a.txt")), json={**FILE, "id": "F9"})
    else:
        mock.get(str(item_url("/Archiv/a.txt")), status=HTTPStatus.NOT_FOUND)
    mock.patch(f"{GRAPH_BASE_URL}/me/drive/items/F1", json={**FILE, "parentReference": {"id": "D1"}})


async def test_move(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    _move_mocks(aioclient_mock)

    preview = _ok(await _call(loaded_entry, "onedrive_move", {"path": "/a.txt", "destination": "/Archiv"}))
    assert preview["preview"] == {"action": "move", "from": "/a.txt", "to": "/Archiv/a.txt", "type": "file"}
    payload = _ok(
        await _call(loaded_entry, "onedrive_move", {"path": "/a.txt", "destination": "/Archiv", "confirm_token": preview["confirm_token"]})
    )

    assert (payload["from"], payload["to"]) == ("/a.txt", "/Archiv/a.txt")
    assert _writes(aioclient_mock) == [("PATCH", f"{GRAPH_BASE_URL}/me/drive/items/F1", {"parentReference": {"id": "D1"}})]
    audit = _audit(loaded_entry)[0]
    assert (audit["path"], audit["target"]) == ("/a.txt", "/Archiv/a.txt")


async def test_move_to_root(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    aioclient_mock.get(str(item_url("/Archiv/a.txt")), json=FILE)
    aioclient_mock.get(ROOT, json={"id": "ROOT", "name": "root", "folder": {}})
    aioclient_mock.get(str(item_url("/a.txt")), status=HTTPStatus.NOT_FOUND)
    aioclient_mock.patch(f"{GRAPH_BASE_URL}/me/drive/items/F1", json=FILE)

    payload = _ok(await _confirmed(loaded_entry, "onedrive_move", {"path": "/Archiv/a.txt", "destination": "/"}))

    assert payload["to"] == "/a.txt"
    assert _writes(aioclient_mock)[0][2] == {"parentReference": {"id": "ROOT"}}


@pytest.mark.parametrize(
    ("arguments", "fragment"),
    [
        ({"path": "/Archiv", "destination": "/Archiv/Sub"}, "cannot be moved into itself"),
        ({"path": "/Archiv", "destination": "/Archiv"}, "cannot be moved into itself"),
        ({"path": "/Archiv/a.txt", "destination": "/Archiv"}, "already in /Archiv"),
        ({"path": "/a.txt", "destination": 5}, "destination must be"),
        ({"path": "/a.txt", "destination": "/x:y"}, "Invalid destination"),
        ({"path": "/", "destination": "/Archiv"}, "root"),
    ],
)
async def test_move_invalid(
    loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker, arguments: dict[str, Any], fragment: str
) -> None:
    assert fragment in _err(await _call(loaded_entry, "onedrive_move", arguments))
    assert aioclient_mock.call_count == 0


async def test_move_conflict_and_not_a_folder(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    _move_mocks(aioclient_mock, conflict=True)
    aioclient_mock.get(str(item_url("/b.txt")), json={**FILE, "id": "F2", "name": "b.txt"})

    assert "/Archiv/a.txt already exists" in _err(await _call(loaded_entry, "onedrive_move", {"path": "/a.txt", "destination": "/Archiv"}))
    assert "/b.txt is not a folder" in _err(await _call(loaded_entry, "onedrive_move", {"path": "/a.txt", "destination": "/b.txt"}))
    assert _writes(aioclient_mock) == []


async def test_move_errors_name_target_in_audit(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    """D37: Fehler von onedrive_move nennen im Audit-Log das beabsichtigte Ziel – vor und nach dem Plan."""
    _err(await _call(loaded_entry, "onedrive_move", {"path": "/Archiv", "destination": "/archiv/Sub"}))
    entry = _audit(loaded_entry)[0]
    assert (entry["error"], entry["target"]) == ("invalid_arguments", "/archiv/Sub/Archiv")

    _move_mocks(aioclient_mock, conflict=True)
    _err(await _call(loaded_entry, "onedrive_move", {"path": "/a.txt", "destination": "/Archiv"}))
    entry = _audit(loaded_entry)[0]
    assert (entry["error"], entry["target"]) == ("conflict", "/Archiv/a.txt")

    _err(await _call(loaded_entry, "onedrive_move", {"path": "/a.txt", "destination": "/Archiv", "confirm_token": "falsch"}))
    entry = _audit(loaded_entry)[0]
    assert (entry["error"], entry["target"]) == ("confirm_token_invalid", "/Archiv/a.txt")
    assert _writes(aioclient_mock) == []


@pytest.mark.parametrize(
    "arguments",
    [
        {"path": "/a.txt", "destination": 5},
        {"path": "/a.txt", "destination": "/x:y"},
        {"path": "/a.txt", "destination": "/Archiv", "extra": 1},
        {"destination": "/Archiv"},
    ],
)
async def test_move_errors_without_destination_have_no_target(
    loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker, arguments: dict[str, Any]
) -> None:
    """Fehler, bevor das Ziel feststeht: Fehlermeldung ohne ``target`` (und kein interner Fehler)."""
    _err(await _call(loaded_entry, "onedrive_move", arguments))
    entry = _audit(loaded_entry)[0]
    assert entry["outcome"] == "error"
    assert "target" not in entry


# --------------------------------------------------------------------------- onedrive_rename


async def test_rename(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    aioclient_mock.get(str(item_url("/Docs/a.txt")), json=FILE)
    aioclient_mock.get(str(item_url("/Docs/b.txt")), status=HTTPStatus.NOT_FOUND)
    aioclient_mock.patch(f"{GRAPH_BASE_URL}/me/drive/items/F1", json={**FILE, "name": "b.txt"})

    preview = _ok(await _call(loaded_entry, "onedrive_rename", {"path": "/Docs/a.txt", "new_name": "b.txt"}))
    assert preview["preview"] == {"action": "rename", "from": "/Docs/a.txt", "to": "/Docs/b.txt", "type": "file"}
    payload = _ok(
        await _call(
            loaded_entry, "onedrive_rename", {"path": "/Docs/a.txt", "new_name": "b.txt", "confirm_token": preview["confirm_token"]}
        )
    )

    assert payload["renamed"]["name"] == "b.txt"
    assert _writes(aioclient_mock) == [("PATCH", f"{GRAPH_BASE_URL}/me/drive/items/F1", {"name": "b.txt"})]
    assert _audit(loaded_entry)[0]["target"] == "/Docs/b.txt"


async def test_rename_case_only_is_allowed(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    """OneDrive findet "A.txt" unter "a.txt" (gleiche ID): das ist kein Konflikt."""
    aioclient_mock.get(str(item_url("/a.txt")), json=FILE)
    aioclient_mock.get(str(item_url("/A.txt")), json=FILE)
    aioclient_mock.patch(f"{GRAPH_BASE_URL}/me/drive/items/F1", json={**FILE, "name": "A.txt"})

    payload = _ok(await _confirmed(loaded_entry, "onedrive_rename", {"path": "/a.txt", "new_name": "A.txt"}))

    assert payload["to"] == "/A.txt"


async def test_rename_conflict_and_same_name(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    aioclient_mock.get(str(item_url("/a.txt")), json=FILE)
    aioclient_mock.get(str(item_url("/b.txt")), json={**FILE, "id": "F2", "name": "b.txt"})

    assert "/b.txt already exists" in _err(await _call(loaded_entry, "onedrive_rename", {"path": "/a.txt", "new_name": "b.txt"}))
    assert "already has this name" in _err(await _call(loaded_entry, "onedrive_rename", {"path": "/a.txt", "new_name": "a.txt"}))
    assert _writes(aioclient_mock) == []
    # D37: Fehler von onedrive_rename nennen das beabsichtigte Ziel.
    assert [(e["error"], e["target"]) for e in _audit(loaded_entry, 2)] == [("invalid_arguments", "/a.txt"), ("conflict", "/b.txt")]


async def test_item_without_id_is_not_changed(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    """Liefert Graph ein Element ohne brauchbare ID, wird nichts geändert (Adressierung nur über die ID, D26)."""
    aioclient_mock.get(str(item_url("/a.txt")), json={k: v for k, v in FILE.items() if k != "id"})
    aioclient_mock.get(str(item_url("/b.txt")), status=HTTPStatus.NOT_FOUND)

    _err(await _call(loaded_entry, "onedrive_rename", {"path": "/a.txt", "new_name": "b.txt"}))

    assert _audit(loaded_entry)[0]["error"] == "invalid_response"
    assert _writes(aioclient_mock) == []


@pytest.mark.parametrize("new_name", ["a/b.txt", "", "   ", "..", "a:b", "x" * 256, 5])
async def test_rename_invalid_names(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker, new_name: Any) -> None:
    _err(await _call(loaded_entry, "onedrive_rename", {"path": "/a.txt", "new_name": new_name}))
    assert aioclient_mock.call_count == 0


async def test_organize_tools_off_by_default(hass: HomeAssistant, loaded_entry: MockConfigEntry) -> None:
    """Ohne Einschalten im Konfigurationsdialog sind die ändernden Tools unbekannt (D10)."""
    hass.config_entries.async_update_entry(loaded_entry, options={})
    outcome = await loaded_entry.runtime_data.server.handle_message(rpc("tools/call", {"name": "onedrive_write_file", "arguments": {}}))
    assert outcome.body is not None
    assert outcome.body["error"]["message"] == "Unknown tool"


# --------------------------------------------------------------------------- 0.3.1: Korrekturen aus dem Live-Test


def _nfd(text: str) -> str:
    return unicodedata.normalize("NFD", text)


@pytest.mark.parametrize(
    ("arguments", "fragment"),
    [
        ({"path": "/Ebene 1", "destination": "/ebene 1/Ebene Ä"}, "cannot be moved into itself"),
        ({"path": "/Ebene 1", "destination": "/EBENE 1"}, "cannot be moved into itself"),
        ({"path": "/Ä", "destination": "/" + _nfd("Ä") + "/Sub"}, "cannot be moved into itself"),
        ({"path": "/Archiv/a.txt", "destination": "/archiv"}, "already in /archiv"),
    ],
)
async def test_move_checks_ignore_case_and_unicode_form(
    loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker, arguments: dict[str, Any], fragment: str
) -> None:
    """D26a: OneDrive unterscheidet keine Groß-/Kleinschreibung; die Prüfung darf es auch nicht (Live-Test 0.3.0)."""
    assert fragment in _err(await _call(loaded_entry, "onedrive_move", arguments))
    assert aioclient_mock.call_count == 0


async def test_move_into_itself_detected_with_real_paths(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    """D26a: Löst Graph das Ziel (z. B. über den Rückfall D22) auf einen Unterordner der Quelle auf, gibt es keine Vorschau."""
    aioclient_mock.get(
        str(item_url("/Ebene 1")), json={"id": "E1", "name": "Ebene 1", "folder": {}, "parentReference": {"path": "/drive/root:"}}
    )
    aioclient_mock.get(
        str(item_url("/Anders")),
        json={"id": "E2", "name": "Ebene Ä", "folder": {}, "parentReference": {"path": "/drive/root:/Ebene%201"}},
    )

    text = _err(await _call(loaded_entry, "onedrive_move", {"path": "/Ebene 1", "destination": "/Anders"}))

    assert "cannot be moved into itself" in text
    assert _writes(aioclient_mock) == []
    url = aioclient_mock.mock_calls[0][1]
    assert url.query["$select"] == "id,name,size,lastModifiedDateTime,folder,file,parentReference"


async def test_move_same_id_is_into_itself(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    aioclient_mock.get(str(item_url("/Ebene 1")), json={"id": "E1", "name": "Ebene 1", "folder": {}})
    aioclient_mock.get(str(item_url("/Alias")), json={"id": "E1", "name": "Ebene 1", "folder": {}})

    assert "cannot be moved into itself" in _err(await _call(loaded_entry, "onedrive_move", {"path": "/Ebene 1", "destination": "/Alias"}))
    assert _writes(aioclient_mock) == []


async def test_move_already_in_detected_with_real_paths(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    aioclient_mock.get(str(item_url("/x/a.txt")), json={**FILE, "parentReference": {"path": "/drive/root:/Archiv"}})
    aioclient_mock.get(str(item_url("/Ablage")), json={**FOLDER, "parentReference": {"path": "/drive/root:"}})

    # Die Meldung nennt den echten Ordner (Graph), nicht die Schreibweise des Aufrufs.
    assert "already in /Archiv" in _err(await _call(loaded_entry, "onedrive_move", {"path": "/x/a.txt", "destination": "/Ablage"}))
    assert _writes(aioclient_mock) == []


async def test_reused_code_reported_as_invalid_before_plan(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    """D27a: Nach dem Verschieben ist die Quelle weg; der wiederholte Code meldet trotzdem ``confirm_token_invalid``."""
    _move_mocks(aioclient_mock)
    arguments = {"path": "/a.txt", "destination": "/Archiv"}
    token = _ok(await _call(loaded_entry, "onedrive_move", arguments))["confirm_token"]
    _ok(await _call(loaded_entry, "onedrive_move", {**arguments, "confirm_token": token}))
    aioclient_mock.clear_requests()
    aioclient_mock.get(str(item_url("/a.txt")), status=HTTPStatus.NOT_FOUND)

    text = _err(await _call(loaded_entry, "onedrive_move", {**arguments, "confirm_token": token}))

    assert "confirm_token is invalid" in text
    assert aioclient_mock.call_count == 0  # geprüft, bevor Graph gefragt wird
    assert _audit(loaded_entry)[0]["error"] == "confirm_token_invalid"


async def test_invalid_code_for_missing_item_is_reported_as_invalid(
    loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    text = _err(await _call(loaded_entry, "onedrive_rename", {"path": "/weg.txt", "new_name": "b.txt", "confirm_token": "abc.def"}))

    assert "confirm_token is invalid" in text
    assert aioclient_mock.call_count == 0


async def test_wrong_arguments_do_not_use_up_code(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    """Ein Versuch mit anderen Argumenten verbraucht den Code nicht; der richtige Aufruf danach klappt."""
    _move_mocks(aioclient_mock)
    arguments = {"path": "/a.txt", "destination": "/Archiv"}
    token = _ok(await _call(loaded_entry, "onedrive_move", arguments))["confirm_token"]

    assert "confirm_token is invalid" in _err(
        await _call(loaded_entry, "onedrive_move", {"path": "/a.txt", "destination": "/Anders", "confirm_token": token})
    )
    assert _writes(aioclient_mock) == []
    assert _ok(await _call(loaded_entry, "onedrive_move", {**arguments, "confirm_token": token}))["to"] == "/Archiv/a.txt"


async def test_upload_audit_marks_replaced(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    """D28: Ersetzen ist in Vorschau und Ausführung im Audit-Log erkennbar, ein neuer Upload nicht."""
    aioclient_mock.get(str(item_url("/a.txt")), json=FILE)
    aioclient_mock.put(str(content_upload_url("/a.txt")), json=FILE)
    arguments = {"path": "/a.txt", "text": "neu", "overwrite": True}

    _ok(await _confirmed(loaded_entry, "onedrive_write_file", arguments))

    executed, preview = _audit(loaded_entry, 2)
    assert (preview["outcome"], preview["replaced"]) == ("preview", True)
    assert (executed["outcome"], executed["detail"], executed["replaced"]) == ("ok", "confirmed_by_code", True)


async def test_upload_audit_new_file_not_replaced(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    aioclient_mock.get(str(item_url("/b.txt")), status=HTTPStatus.NOT_FOUND)
    aioclient_mock.put(str(content_upload_url("/b.txt")), json={**FILE, "name": "b.txt"})

    _ok(await _confirmed(loaded_entry, "onedrive_write_file", {"path": "/b.txt", "text": "neu"}))

    assert "replaced" not in _audit(loaded_entry)[0]


# --------------------------------------------------------------------------- onedrive_write_file vs. Direkt-Upload (D51)

JPEG_B64 = base64.b64encode(b"\xff\xd8\xff\xe0 jpeg").decode()


@pytest.mark.parametrize("path", ["/Fotos/a.jpg", "/Docs/Bericht.DOCX", "/Docs/b.pdf", "/Docs/c.ods"])
async def test_upload_base64_redirects_to_direct_upload(
    loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker, path: str
) -> None:
    """Base64 für eine Art, die der Direkt-Upload annimmt: abgelehnt mit Hinweis, noch vor jedem Graph-Aufruf."""
    text = _err(await _call(loaded_entry, "onedrive_write_file", {"path": path, "base64": JPEG_B64}))

    assert "onedrive_upload_local_file" in text
    assert text.endswith("(code: use_direct_upload)")
    assert aioclient_mock.call_count == 0
    record = _audit(loaded_entry)[0]
    assert (record["error"], record["path"]) == ("use_direct_upload", path)


async def test_upload_base64_allowed_when_replacing(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    """Ersetzen kann nur onedrive_write_file (der Direkt-Upload überschreibt nie)."""
    aioclient_mock.get(str(item_url("/Fotos/a.jpg")), json={**FILE, "name": "a.jpg"})
    aioclient_mock.get(str(item_url("/Fotos")), json=FOLDER)
    preview = _ok(await _call(loaded_entry, "onedrive_write_file", {"path": "/Fotos/a.jpg", "base64": JPEG_B64, "overwrite": True}))
    assert preview["preview"]["replaces"]["name"] == "a.jpg"


@pytest.mark.parametrize(
    ("options", "path"),
    [
        ({CONF_ENABLED_TOOLS: sorted(TOOL_NAMES - {"onedrive_upload_local_file"})}, "/Fotos/a.jpg"),  # Tool aus
        ({CONF_DIRECT_UPLOAD_TYPES: ["pdf"]}, "/Fotos/a.jpg"),  # Gruppe abgeschaltet
        ({}, "/Notizen/a.md"),  # Text: dafür gibt es den Parameter text
        ({}, "/Archiv/a.zip"),  # nimmt der Direkt-Upload nicht an
        ({CONF_DIRECT_UPLOAD_TYPES: "kaputt"}, "/Archiv/a.mp4"),  # unbrauchbare Option: Standard ohne Audio/Video
    ],
)
async def test_upload_base64_allowed_otherwise(
    hass: HomeAssistant, loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker, options: dict[str, Any], path: str
) -> None:
    _set_options(hass, loaded_entry, **options)
    aioclient_mock.get(str(item_url(path)), status=HTTPStatus.NOT_FOUND)
    aioclient_mock.get(str(item_url(path.rpartition("/")[0])), json=FOLDER)
    preview = _ok(await _call(loaded_entry, "onedrive_write_file", {"path": path, "base64": JPEG_B64}))
    assert preview["preview"]["path"] == path


def test_upload_tool_texts() -> None:
    """Titel und Beschreibungen grenzen die beiden Upload-Tools voneinander ab (D51)."""
    from custom_components.onedrive_mcp.mcp.tools import direct_upload, organize  # noqa: PLC0415

    assert organize.UPLOAD_TITLE == "Write a text file to OneDrive"
    assert direct_upload.TITLE == "Upload a local file to OneDrive"
    assert "onedrive_upload_local_file" in organize.UPLOAD_DESCRIPTION
    assert "never encode such a file as Base64" in organize.UPLOAD_DESCRIPTION
    assert "Never encode such a file as Base64 for onedrive_write_file" in direct_upload.DESCRIPTION


def test_old_tool_names_map_to_new() -> None:
    """D52: alte Namen in den Optionen schalten die umbenannten Tools ein bzw. überspringen deren Code."""
    from custom_components.onedrive_mcp.mcp.registry import enabled_tool_names, skips_confirmation  # noqa: PLC0415

    options = {
        CONF_ENABLED_TOOLS: ["onedrive_list", "onedrive_upload", "onedrive_request_upload_token", "onedrive_write_file"],
        CONF_TOOLS_WITHOUT_CONFIRMATION: ["onedrive_upload"],
    }
    assert enabled_tool_names(options) == {"onedrive_list", "onedrive_write_file", "onedrive_upload_local_file"}
    assert skips_confirmation(options, "onedrive_write_file") is True
    assert skips_confirmation(options, "onedrive_upload_local_file") is False
