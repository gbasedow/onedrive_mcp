"""Direkt-Upload (M8, D46, D48, D49): ``onedrive_upload_local_file`` und der Upload-Endpunkt in Home Assistant.

Der Endpunkt läuft mit echter Sperrschwelle der IP-Sperre (wie ``test_auth_ban``): Fehlversuche mit falschem Token
zählen nur, solange ein Token offen ist.
"""

from __future__ import annotations

import io
import json
import zipfile
from collections.abc import AsyncIterator, Awaitable, Callable
from http import HTTPStatus
from types import MappingProxyType
from typing import Any

import pytest
from aiohttp.test_utils import TestClient
from homeassistant.components.http.ban import KEY_FAILED_LOGIN_ATTEMPTS
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockConfigEntry, MockUser
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker, AiohttpClientMockResponse

from custom_components.onedrive_mcp.client.graph import child_content_url, child_upload_session_url, children_url, item_url
from custom_components.onedrive_mcp.const import (
    CONF_DIRECT_UPLOAD_MAX_MB,
    CONF_DIRECT_UPLOAD_TYPES,
    CONF_ENABLED_TOOLS,
    CONF_TOOLS_WITHOUT_CONFIRMATION,
    CONF_UPLOAD_TOKEN_TTL_MIN,
    DOMAIN,
    GRAPH_BASE_URL,
    LEGACY_UPLOAD_BASE_FOLDERS,
    UPLOAD_CHUNK_BYTES,
)
from custom_components.onedrive_mcp.mcp.protocol import REQUEST_USER
from custom_components.onedrive_mcp.mcp.registry import default_enabled_tools
from custom_components.onedrive_mcp.upload_http import NOT_FOUND_TEXT, upload_path

from .conftest import rpc

THRESHOLD = 3
TOOL = "onedrive_upload_local_file"
FOLDER_ID = "ABC123!101"
FOLDER = {
    "id": FOLDER_ID,
    "name": "Attachments",
    "folder": {"childCount": 3},
    "parentReference": {"path": "/drive/root:/Obsidian"},
}
JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00" + bytes(range(256)) * 40
PDF = b"%PDF-1.7\n" + b"x" * 100
UPLOAD_HOST = "https://api.onedrive.com/rup/abc123"
OPTIONS = {CONF_ENABLED_TOOLS: [TOOL]}

type AddEntry = Callable[..., Awaitable[MockConfigEntry]]


@pytest.fixture
def hass_config_dir(hass_tmp_config_dir: str) -> str:
    """Eigenes Konfigurationsverzeichnis je Test (HA speichert Sperren in ip_bans.yaml)."""
    return hass_tmp_config_dir


@pytest.fixture
async def ban_client(hass: HomeAssistant, hass_client_no_auth: Callable[[], Awaitable[TestClient]]) -> TestClient:
    # Vor setup_credentials (kommt mit add_entry): http muss mit Sperrschwelle starten, sonst fehlt der Ban-Manager.
    assert await async_setup_component(hass, "http", {"http": {"login_attempts_threshold": THRESHOLD}})
    assert await async_setup_component(hass, "auth", {})
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.config.async_update(external_url="https://ha.example.com")
    return await hass_client_no_auth()


@pytest.fixture
async def entry(ban_client: TestClient, add_entry: AddEntry, mcp_user: MockUser) -> MockConfigEntry:
    return await add_entry(mcp_user, OPTIONS)


def _failed(hass: HomeAssistant) -> int:
    return sum(hass.http.app[KEY_FAILED_LOGIN_ATTEMPTS].values())


def _issue(entry: MockConfigEntry, *, ttl_s: float = 120, destination: str = "/Obsidian/Attachments") -> str:
    token: str = entry.runtime_data.uploads.issue(destination=destination, folder_id=FOLDER_ID, user="user-id", ttl_s=ttl_s)
    return token


def _headers(token: str | None, name: str | None = "beleg.jpg") -> dict[str, str]:
    headers = {"Content-Type": "application/octet-stream"}
    if token is not None:
        headers["X-Upload-Token"] = token
    if name is not None:
        headers["X-Upload-Filename"] = name
    return headers


async def _post(client: TestClient, entry_id: str, data: Any, headers: dict[str, str]) -> Any:
    return await client.post(upload_path(entry_id), data=data, headers=headers)


def _uploaded(name: str = "beleg.jpg", size: int = len(JPEG)) -> dict[str, Any]:
    return {
        "id": "NEW!1",
        "name": name,
        "size": size,
        "file": {},
        "lastModifiedDateTime": "2026-12-04T10:00:00Z",
        "parentReference": {"path": "/drive/root:/Obsidian/Attachments"},
    }


def _audit(entry: MockConfigEntry, n: int = 1) -> list[dict[str, Any]]:
    return entry.runtime_data.audit.audit.latest(n)


async def _call(entry: MockConfigEntry, arguments: dict[str, Any]) -> dict[str, Any]:
    user = REQUEST_USER.set("user-id")
    try:
        outcome = await entry.runtime_data.server.handle_message(rpc("tools/call", {"name": TOOL, "arguments": arguments}))
    finally:
        REQUEST_USER.reset(user)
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


# --------------------------------------------------------------------------- onedrive_upload_local_file


async def test_tool_is_off_by_default(hass: HomeAssistant, loaded_entry: MockConfigEntry) -> None:
    assert TOOL not in default_enabled_tools()
    outcome = await loaded_entry.runtime_data.server.handle_message(rpc("tools/call", {"name": TOOL, "arguments": {"destination": "/"}}))
    assert outcome.body is not None
    assert outcome.body["error"]["message"] == "Unknown tool"


@pytest.mark.parametrize("legacy", [None, ["/Obsidian"]])
async def test_any_folder_is_allowed(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker, legacy: list[str] | None
) -> None:
    """Seit 1.2.0 jeder vorhandene Ordner (D49); Basisordner aus 1.1.0 in den Optionen werden nicht mehr beachtet."""
    if legacy is not None:
        hass.config_entries.async_update_entry(entry, options={**OPTIONS, LEGACY_UPLOAD_BASE_FOLDERS: legacy})
    folder = {"id": "ABC123!7", "name": "Belege", "folder": {}, "parentReference": {"path": "/drive/root:/Privat"}}
    aioclient_mock.get(str(item_url("/Privat/Belege")), json=folder)
    preview = _ok(await _call(entry, {"destination": "/Privat/Belege"}))
    assert preview["preview"]["destination"] == "/Privat/Belege"
    _ok(await _call(entry, {"destination": "/Privat/Belege", "confirm_token": preview["confirm_token"]}))
    assert entry.runtime_data.uploads.active()


async def test_root_folder(entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    aioclient_mock.get(str(item_url("/")), json={"id": "ABC123!101", "name": "root", "folder": {}, "root": {}})
    preview = _ok(await _call(entry, {"destination": "/"}))
    assert preview["preview"]["destination"] == "/"
    _ok(await _call(entry, {"destination": "/", "confirm_token": preview["confirm_token"]}))
    pending = entry.runtime_data.uploads.remaining()
    assert len(pending) == 1


@pytest.mark.parametrize("arguments", [{}, {"destination": 3}, {"destination": "/Obsidian/../Privat"}, {"destination": "/x", "path": "/y"}])
async def test_invalid_arguments(entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker, arguments: dict[str, Any]) -> None:
    _err(await _call(entry, arguments))
    assert aioclient_mock.call_count == 0


async def test_preview_then_token(hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    aioclient_mock.get(str(item_url("/obsidian/attachments")), json=FOLDER)
    preview = _ok(await _call(entry, {"destination": "/obsidian/attachments"}))
    assert preview["preview"] == {
        "action": "request_upload_token",
        "destination": "/Obsidian/Attachments",  # Pfad, wie OneDrive ihn führt
        "max_bytes": 20 * 1024 * 1024,
        "allowed_extensions": [  # D51: Standard ohne Audio/Video
            *("jpg", "jpeg", "png", "gif", "webp", "heic", "heif", "tif", "tiff", "bmp", "pdf"),
            *("docx", "xlsx", "pptx", "odt", "ods", "odp", "txt", "md", "csv", "tsv", "json"),
        ],
        "if_name_exists": "OneDrive picks a free name (nothing is overwritten)",
        "token_valid_minutes": 2,
    }
    assert not entry.runtime_data.uploads.active()  # Vorschau gibt kein Token aus
    assert _audit(entry)[0]["outcome"] == "preview"

    result = _ok(await _call(entry, {"destination": "/obsidian/attachments", "confirm_token": preview["confirm_token"]}))
    upload = result["upload"]
    assert upload["url"] == f"https://ha.example.com/api/onedrive_mcp/{entry.entry_id}/upload"
    token = upload["headers"]["X-Upload-Token"]
    assert upload["expires_in_seconds"] == 120
    assert token in result["example"]
    pending = entry.runtime_data.uploads.peek(token)
    assert pending is not None
    assert (pending.destination, pending.folder_id, pending.user) == ("/Obsidian/Attachments", FOLDER_ID, "user-id")
    record = _audit(entry)[0]
    assert (record["outcome"], record["path"], record["detail"]) == ("ok", "/Obsidian/Attachments", "confirmed_by_code")
    assert token not in json.dumps(entry.runtime_data.audit.audit.latest(10))  # Token nie im Audit-Log


async def test_without_confirmation_and_custom_ttl(
    hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    hass.config_entries.async_update_entry(
        entry, options={**OPTIONS, CONF_TOOLS_WITHOUT_CONFIRMATION: [TOOL], CONF_UPLOAD_TOKEN_TTL_MIN: 7, CONF_DIRECT_UPLOAD_MAX_MB: 5}
    )
    aioclient_mock.get(str(item_url("/Obsidian/Attachments")), json=FOLDER)
    result = _ok(await _call(entry, {"destination": "/Obsidian/Attachments"}))
    assert result["confirmation"] == "skipped"
    assert result["upload"]["expires_in_seconds"] == 420
    assert result["upload"]["max_bytes"] == 5 * 1024 * 1024


async def test_destination_is_a_file(entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    aioclient_mock.get(str(item_url("/Obsidian/a.jpg")), json={"id": "F!2", "name": "a.jpg", "file": {}})
    text = _err(await _call(entry, {"destination": "/Obsidian/a.jpg"}))
    assert text == "/Obsidian/a.jpg is not a folder (code: not_a_folder)"  # D50: Code auch im Text
    assert _audit(entry)[0]["error"] == "not_a_folder"


async def test_destination_not_found_logs_path(entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    """Live-Test 1.2.0: Der Audit-Eintrag zu ``not_found`` nennt den angefragten Ordner (D50, vorher ``path: null``)."""
    aioclient_mock.get(str(item_url("/Obsidian/fehlt")), status=HTTPStatus.NOT_FOUND)
    aioclient_mock.get(str(children_url("/Obsidian")), status=HTTPStatus.NOT_FOUND)  # Rückfall D22 findet auch nichts
    text = _err(await _call(entry, {"destination": "/Obsidian/fehlt"}))
    assert text.endswith("(code: not_found)")
    record = _audit(entry)[0]
    assert (record["outcome"], record["error"], record["path"]) == ("error", "not_found", "/Obsidian/fehlt")


async def test_invalid_code_logs_path(entry: MockConfigEntry) -> None:
    """Auch ein ungültiger Bestätigungscode wird mit dem Ordner protokolliert (D50)."""
    text = _err(await _call(entry, {"destination": "/Obsidian/Attachments", "confirm_token": "kaputt"}))
    assert text.endswith("(code: confirm_token_invalid)")
    record = _audit(entry)[0]
    assert (record["error"], record["path"]) == ("confirm_token_invalid", "/Obsidian/Attachments")


async def test_preview_names_real_path(entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    """Vorschau und Token nennen den Ordner so, wie Graph ihn liefert (z. B. nach dem Rückfall aus D22)."""
    aioclient_mock.get(
        str(item_url("/Obsidian/Attachments")), json={**FOLDER, "name": "Anhänge", "parentReference": {"path": "/drive/root:/Privat"}}
    )
    preview = _ok(await _call(entry, {"destination": "/Obsidian/Attachments"}))
    assert preview["preview"]["destination"] == "/Privat/Anhänge"
    result = _ok(await _call(entry, {"destination": "/Obsidian/Attachments", "confirm_token": preview["confirm_token"]}))
    assert result["upload"]["destination"] == "/Privat/Anhänge"


async def test_folder_without_usable_id(entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    aioclient_mock.get(str(item_url("/Obsidian/Attachments")), json={**FOLDER, "id": "../etc"})
    _err(await _call(entry, {"destination": "/Obsidian/Attachments"}))
    assert _audit(entry)[0]["error"] == "invalid_response"


async def test_no_external_url(hass: HomeAssistant, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    await hass.config.async_update(external_url=None)
    aioclient_mock.get(str(item_url("/Obsidian/Attachments")), json=FOLDER)
    text = _err(await _call(entry, {"destination": "/Obsidian/Attachments"}))
    assert "no URL that can be reached from outside" in text
    assert not entry.runtime_data.uploads.active()


async def test_changed_folder_invalidates_code(entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    """Der Code ist an den Ordner (ID) der Vorschau gebunden."""
    aioclient_mock.get(str(item_url("/Obsidian/Attachments")), json=FOLDER)
    preview = _ok(await _call(entry, {"destination": "/Obsidian/Attachments"}))
    aioclient_mock.clear_requests()
    aioclient_mock.get(str(item_url("/Obsidian/Attachments")), json={**FOLDER, "id": "OTHER!9"})
    _err(await _call(entry, {"destination": "/Obsidian/Attachments", "confirm_token": preview["confirm_token"]}))
    assert _audit(entry)[0]["error"] == "changed_since_preview"
    assert not entry.runtime_data.uploads.active()


# --------------------------------------------------------------------------- Endpunkt: aus / Token falsch


async def test_endpoint_inactive_without_token_is_404_and_not_counted(
    hass: HomeAssistant, ban_client: TestClient, entry: MockConfigEntry
) -> None:
    for _ in range(THRESHOLD + 1):
        resp = await _post(ban_client, entry.entry_id, JPEG, _headers("irgendwas"))
        assert resp.status == 404
        assert await resp.text() == NOT_FOUND_TEXT
    assert _failed(hass) == 0
    assert not _audit(entry, 5)  # nichts protokolliert, der Endpunkt ist aus


async def test_unknown_entry_is_404(hass: HomeAssistant, ban_client: TestClient, entry: MockConfigEntry) -> None:
    _issue(entry)
    resp = await _post(ban_client, "unknown", JPEG, _headers("x"))
    assert resp.status == 404
    assert _failed(hass) == 0


async def test_unloaded_entry_is_404(hass: HomeAssistant, ban_client: TestClient, entry: MockConfigEntry) -> None:
    token = _issue(entry)
    assert await hass.config_entries.async_unload(entry.entry_id)
    resp = await _post(ban_client, entry.entry_id, JPEG, _headers(token))
    assert resp.status == 404


async def test_other_domain_entry_is_404(hass: HomeAssistant, ban_client: TestClient) -> None:
    from homeassistant.config_entries import ConfigEntryState  # noqa: PLC0415

    other = MockConfigEntry(domain="other_domain")
    other.add_to_hass(hass)
    other.mock_state(hass, ConfigEntryState.LOADED)
    assert (await _post(ban_client, other.entry_id, JPEG, _headers("x"))).status == 404


@pytest.mark.parametrize("token", [None, "", "falsch", "x" * 200])
async def test_wrong_token_while_active_is_404_counted_and_logged(
    hass: HomeAssistant, ban_client: TestClient, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker, token: str | None
) -> None:
    good = _issue(entry)
    resp = await _post(ban_client, entry.entry_id, JPEG, _headers(token))
    assert resp.status == 404
    assert await resp.text() == NOT_FOUND_TEXT  # wie ein unbekannter Pfad
    assert _failed(hass) == 1
    record = _audit(entry)[0]
    assert (record["tool"], record["outcome"], record["error"], record["user"]) == (
        "upload_endpoint",
        "rejected",
        "invalid_upload_token",
        None,
    )
    assert entry.runtime_data.uploads.peek(good) is not None  # das richtige Token bleibt gültig
    assert aioclient_mock.call_count == 0


async def test_wrong_tokens_lead_to_ip_ban(hass: HomeAssistant, ban_client: TestClient, entry: MockConfigEntry) -> None:
    good = _issue(entry)
    for _ in range(THRESHOLD):
        assert (await _post(ban_client, entry.entry_id, JPEG, _headers("falsch"))).status == 404
    # Gesperrt: auch das richtige Token kommt nicht mehr durch (HAs Ban-Middleware, 403).
    assert (await _post(ban_client, entry.entry_id, JPEG, _headers(good))).status == 403


async def test_expired_token_endpoint_off(hass: HomeAssistant, ban_client: TestClient, entry: MockConfigEntry) -> None:
    token = _issue(entry, ttl_s=-1)
    resp = await _post(ban_client, entry.entry_id, JPEG, _headers(token))
    assert resp.status == 404
    assert _failed(hass) == 0


async def test_switching_tool_off_drops_tokens(hass: HomeAssistant, ban_client: TestClient, entry: MockConfigEntry) -> None:
    token = _issue(entry)
    hass.config_entries.async_update_entry(entry, options={**OPTIONS, CONF_ENABLED_TOOLS: []})
    await hass.async_block_till_done()
    assert not entry.runtime_data.uploads.active()  # sofort, nicht erst beim nächsten Versuch
    hass.config_entries.async_update_entry(entry, options=OPTIONS)
    await hass.async_block_till_done()
    resp = await _post(ban_client, entry.entry_id, JPEG, _headers(token))
    assert resp.status == 404
    assert _failed(hass) == 0


async def test_tool_off_at_request_time_drops_tokens(hass: HomeAssistant, ban_client: TestClient, entry: MockConfigEntry) -> None:
    """Auch ohne Update-Listener (z. B. Optionen anders geändert): Die Anfrage prüft den Schalter selbst."""
    token = _issue(entry)
    # Am Update-Listener vorbei (ConfigEntry sperrt das direkte Setzen von options).
    object.__setattr__(entry, "options", MappingProxyType({**OPTIONS, CONF_ENABLED_TOOLS: []}))
    resp = await _post(ban_client, entry.entry_id, JPEG, _headers(token))
    assert resp.status == 404
    assert not entry.runtime_data.uploads.active()


# --------------------------------------------------------------------------- Endpunkt: gültiges Token


async def test_upload_small_file(
    hass: HomeAssistant, ban_client: TestClient, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    token = _issue(entry)
    aioclient_mock.put(str(child_content_url(FOLDER_ID, "Beleg Müller.jpg")), status=HTTPStatus.CREATED, json=_uploaded("Beleg Müller.jpg"))

    resp = await _post(ban_client, entry.entry_id, JPEG, _headers(token, "Beleg%20M%C3%BCller.jpg"))

    assert resp.status == 201
    body = await resp.json()
    assert body == {
        "ok": True,
        "path": "/Obsidian/Attachments/Beleg Müller.jpg",
        "name": "Beleg Müller.jpg",
        "requested_name": "Beleg Müller.jpg",
        "renamed": False,
        "size": len(JPEG),
        "id": "NEW!1",
        "modified": "2026-12-04T10:00:00Z",
    }
    method, url, data, headers = aioclient_mock.mock_calls[-1]
    assert method.upper() == "PUT"
    assert url.query["@microsoft.graph.conflictBehavior"] == "rename"  # nie überschreiben (D46)
    assert data == JPEG
    assert headers["Authorization"] == "Bearer mock-access-token"
    record = _audit(entry)[0]
    assert {k: record.get(k) for k in ("tool", "level", "outcome", "path", "count", "user", "size", "detail")} == {
        "tool": "upload_endpoint",
        "level": "organize",
        "outcome": "ok",
        "path": "/Obsidian/Attachments/Beleg Müller.jpg",
        "count": 1,
        "user": "user-id",
        "size": len(JPEG),
        "detail": None,
    }
    assert token not in json.dumps(_audit(entry, 10))
    # Einmalig: danach ist kein Token offen, der Endpunkt ist aus (404, nicht gezählt).
    again = await _post(ban_client, entry.entry_id, JPEG, _headers(token))
    assert again.status == 404
    assert _failed(hass) == 0


async def test_upload_renamed_by_onedrive(ban_client: TestClient, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    token = _issue(entry)
    aioclient_mock.put(str(child_content_url(FOLDER_ID, "beleg.jpg")), status=HTTPStatus.CREATED, json=_uploaded("beleg 1.jpg"))
    body = await (await _post(ban_client, entry.entry_id, JPEG, _headers(token))).json()
    assert (body["path"], body["name"], body["requested_name"], body["renamed"]) == (
        "/Obsidian/Attachments/beleg 1.jpg",
        "beleg 1.jpg",
        "beleg.jpg",
        True,
    )
    assert _audit(entry)[0]["detail"] == "renamed_by_onedrive"


async def test_path_falls_back_to_destination(ban_client: TestClient, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    token = _issue(entry)
    answer = {k: v for k, v in _uploaded().items() if k != "parentReference"}
    aioclient_mock.put(str(child_content_url(FOLDER_ID, "beleg.jpg")), status=HTTPStatus.CREATED, json=answer)
    body = await (await _post(ban_client, entry.entry_id, JPEG, _headers(token))).json()
    assert body["path"] == "/Obsidian/Attachments/beleg.jpg"


async def test_pdf_upload(ban_client: TestClient, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    token = _issue(entry)
    aioclient_mock.put(str(child_content_url(FOLDER_ID, "scan.pdf")), status=HTTPStatus.CREATED, json=_uploaded("scan.pdf", len(PDF)))
    resp = await _post(ban_client, entry.entry_id, PDF, _headers(token, "scan.pdf"))
    assert resp.status == 201


def _docx(*extra: tuple[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(
            "[Content_Types].xml",
            '<Types><Override PartName="/word/document.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>',
        )
        archive.writestr("word/document.xml", "<w:document/>")
        for name, data in extra:
            archive.writestr(name, data)
    return buffer.getvalue()


@pytest.mark.parametrize(
    ("name", "data"),
    [
        ("Bericht%20M8.docx", _docx()),
        ("Notiz.md", "# Notiz\n\nÄnderung ✓\n".encode()),
        ("Daten.csv", "Name;Betrag\r\nMüller;12,50 €\r\n".encode("cp1252")),
    ],
)
async def test_upload_office_and_text(
    ban_client: TestClient, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker, name: str, data: bytes
) -> None:
    """D51: Office-Dateien ohne Makros und Textdateien gehen über den Direkt-Upload, Bytes unverändert."""
    plain = name.replace("%20", " ")
    token = _issue(entry)
    aioclient_mock.put(str(child_content_url(FOLDER_ID, plain)), status=HTTPStatus.CREATED, json=_uploaded(plain, len(data)))
    resp = await _post(ban_client, entry.entry_id, data, _headers(token, name))
    assert resp.status == 201, await resp.text()
    assert aioclient_mock.mock_calls[-1][2] == data


async def test_office_with_macros_rejected(ban_client: TestClient, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    """Makros: 415 ``macros_not_allowed``, nichts geht zu OneDrive; das Token ist mit dem Lesen verbraucht."""
    token = _issue(entry)
    data = _docx(("word/vbaProject.bin", b"\xd0\xcf\x11\xe0"))
    resp = await _post(ban_client, entry.entry_id, data, _headers(token, "Makro.docx"))
    assert resp.status == 415
    body = await resp.json()
    assert body["error"] == "macros_not_allowed"
    assert "macros" in body["message"]
    assert aioclient_mock.call_count == 0
    assert entry.runtime_data.uploads.peek(token) is None
    assert _audit(entry)[0]["error"] == "macros_not_allowed"


async def test_switched_off_group_keeps_token(
    hass: HomeAssistant, ban_client: TestClient, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    """Eine abgeschaltete Gruppe gilt wie eine unbekannte Endung (415, Token bleibt); die Meldung nennt das Erlaubte."""
    hass.config_entries.async_update_entry(entry, options={**entry.options, CONF_DIRECT_UPLOAD_TYPES: ["images"]})
    token = _issue(entry)
    resp = await _post(ban_client, entry.entry_id, PDF, _headers(token, "scan.pdf"))
    assert resp.status == 415
    body = await resp.json()
    assert body["error"] == "type_not_allowed"
    assert "jpg" in body["message"]
    assert "pdf" not in body["message"]
    assert entry.runtime_data.uploads.peek(token) is not None
    assert aioclient_mock.call_count == 0


@pytest.mark.parametrize(
    ("name", "status", "code"),
    [
        (None, 400, "filename_missing"),
        ("../x.jpg", 400, "invalid_filename"),
        ("a%2Fb.jpg", 400, "invalid_filename"),
        ("tool.exe", 415, "type_not_allowed"),
        ("alt.doc", 415, "type_not_allowed"),
        ("film.mp4", 415, "type_not_allowed"),  # Audio/Video standardmäßig aus
    ],
)
async def test_bad_filename_keeps_token(
    hass: HomeAssistant,
    ban_client: TestClient,
    entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    name: str | None,
    status: int,
    code: str,
) -> None:
    token = _issue(entry)
    resp = await _post(ban_client, entry.entry_id, JPEG, _headers(token, name))
    assert resp.status == status
    body = await resp.json()
    assert (body["ok"], body["error"]) == (False, code)
    assert entry.runtime_data.uploads.peek(token) is not None  # Name korrigieren und erneut senden
    record = _audit(entry)[0]
    assert record["error"] == code
    # Gültiger Name (nur die Art ist nicht erlaubt): voller Pfad; ungültiger Name: nur der Zielordner (D53).
    expected_path = f"/Obsidian/Attachments/{name}" if code == "type_not_allowed" else "/Obsidian/Attachments"
    assert record["path"] == expected_path
    assert aioclient_mock.call_count == 0
    assert _failed(hass) == 0


async def test_declared_size_over_limit_keeps_token(
    hass: HomeAssistant, ban_client: TestClient, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    hass.config_entries.async_update_entry(entry, options={**OPTIONS, CONF_DIRECT_UPLOAD_MAX_MB: 1})
    token = _issue(entry)
    resp = await _post(ban_client, entry.entry_id, b"\xff\xd8\xff" + b"x" * (1024 * 1024), _headers(token))
    assert resp.status == 413
    assert (await resp.json())["error"] == "too_large"
    assert entry.runtime_data.uploads.peek(token) is not None
    record = _audit(entry)[0]
    assert (record["error"], record["path"]) == ("too_large", "/Obsidian/Attachments/beleg.jpg")
    assert aioclient_mock.call_count == 0


async def test_streamed_size_over_limit_uses_up_token(
    hass: HomeAssistant, ban_client: TestClient, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    """Ohne Content-Length (chunked) wird beim Lesen begrenzt; das Token ist dann verbraucht."""
    hass.config_entries.async_update_entry(entry, options={**OPTIONS, CONF_DIRECT_UPLOAD_MAX_MB: 1})
    token = _issue(entry)

    async def body() -> AsyncIterator[bytes]:
        yield b"\xff\xd8\xff"
        for _ in range(17):
            yield b"x" * (64 * 1024)

    resp = await _post(ban_client, entry.entry_id, body(), _headers(token))
    assert resp.status == 413
    assert not entry.runtime_data.uploads.active()
    assert aioclient_mock.call_count == 0


async def test_exactly_at_limit_is_accepted(
    hass: HomeAssistant, ban_client: TestClient, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    hass.config_entries.async_update_entry(entry, options={**OPTIONS, CONF_DIRECT_UPLOAD_MAX_MB: 1})
    token = _issue(entry)
    data = b"\xff\xd8\xff" + b"x" * (1024 * 1024 - 3)
    aioclient_mock.put(str(child_content_url(FOLDER_ID, "beleg.jpg")), status=HTTPStatus.CREATED, json=_uploaded(size=len(data)))
    assert (await _post(ban_client, entry.entry_id, data, _headers(token))).status == 201


@pytest.mark.parametrize(("data", "name"), [(PDF, "beleg.jpg"), (JPEG, "scan.pdf"), (b"MZ\x90\x00" + b"x" * 50, "beleg.jpg")])
async def test_content_must_match_extension(
    ban_client: TestClient, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker, data: bytes, name: str
) -> None:
    token = _issue(entry)
    resp = await _post(ban_client, entry.entry_id, data, _headers(token, name))
    assert resp.status == 415
    assert (await resp.json())["error"] == "type_mismatch"
    assert not entry.runtime_data.uploads.active()  # verbraucht
    assert aioclient_mock.call_count == 0


async def test_empty_body(ban_client: TestClient, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    token = _issue(entry)
    resp = await _post(ban_client, entry.entry_id, b"", _headers(token))
    assert resp.status == 400
    assert (await resp.json())["error"] == "empty"
    assert aioclient_mock.call_count == 0


async def test_graph_error(ban_client: TestClient, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    token = _issue(entry)
    aioclient_mock.put(
        str(child_content_url(FOLDER_ID, "beleg.jpg")), status=HTTPStatus.INSUFFICIENT_STORAGE, json={"error": {"code": "x"}}
    )
    resp = await _post(ban_client, entry.entry_id, JPEG, _headers(token))
    assert resp.status == 502
    body = await resp.json()
    assert (body["error"], body["message"]) == ("insufficient_storage", "OneDrive has not enough free space")
    record = _audit(entry)[0]
    assert (record["outcome"], record["error"], record["path"]) == ("error", "insufficient_storage", "/Obsidian/Attachments/beleg.jpg")


async def test_large_upload_uses_session_with_rename(
    ban_client: TestClient, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    token = _issue(entry)
    data = b"%PDF-1.7\n" + b"y" * (5 * 1024 * 1024)
    aioclient_mock.post(str(child_upload_session_url(FOLDER_ID, "gross.pdf")), json={"uploadUrl": UPLOAD_HOST})
    calls = iter([(HTTPStatus.ACCEPTED, {"nextExpectedRanges": ["x"]}), (HTTPStatus.CREATED, _uploaded("gross.pdf", len(data)))])

    async def _chunk(method: str, url: Any, body: Any) -> Any:
        status, payload = next(calls)
        return AiohttpClientMockResponse(method, url, status=status, json=payload)

    aioclient_mock.put(UPLOAD_HOST, side_effect=_chunk)
    resp = await _post(ban_client, entry.entry_id, data, _headers(token, "gross.pdf"))
    assert resp.status == 201
    session_call = next(call for call in aioclient_mock.mock_calls if call[0].upper() == "POST")
    assert session_call[2] == {"item": {"@microsoft.graph.conflictBehavior": "rename"}}
    puts = [call for call in aioclient_mock.mock_calls if call[0].upper() == "PUT"]
    assert b"".join(call[2] for call in puts) == data
    assert len(puts) == -(-len(data) // UPLOAD_CHUNK_BYTES)
    assert all("Authorization" not in call[3] for call in puts)


async def test_full_flow_tool_then_endpoint(
    hass: HomeAssistant, ban_client: TestClient, entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    """Ende zu Ende: Token über das Tool, Datei an die gemeldete Adresse mit den gemeldeten Headern."""
    aioclient_mock.get(str(item_url("/Obsidian/Attachments")), json=FOLDER)
    preview = _ok(await _call(entry, {"destination": "/Obsidian/Attachments"}))
    upload = _ok(await _call(entry, {"destination": "/Obsidian/Attachments", "confirm_token": preview["confirm_token"]}))["upload"]
    aioclient_mock.put(str(child_content_url(FOLDER_ID, "foto.jpg")), status=HTTPStatus.CREATED, json=_uploaded("foto.jpg"))

    path = upload["url"].removeprefix("https://ha.example.com")
    resp = await ban_client.post(
        path, data=JPEG, headers={"X-Upload-Token": upload["headers"]["X-Upload-Token"], "X-Upload-Filename": "foto.jpg"}
    )

    assert resp.status == 201
    assert (await resp.json())["path"] == "/Obsidian/Attachments/foto.jpg"
    assert f"{GRAPH_BASE_URL}/me/drive/items/{FOLDER_ID}:/foto.jpg:/content" in [
        str(call[1]).split("?")[0] for call in aioclient_mock.mock_calls
    ]
