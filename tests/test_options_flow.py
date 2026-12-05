"""Konfigurationsdialog (D17, D20, D21): Tool-Schalter, Aufbewahrung, Größenlimits, erlaubter Benutzer."""

from __future__ import annotations

from typing import Any

import pytest
from aiohttp.test_utils import TestClient
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry, MockUser

from custom_components.onedrive_mcp.const import (
    CONF_ALLOWED_USER,
    CONF_AUDIT_RETENTION_DAYS,
    CONF_CONFIRM_TTL_MIN,
    CONF_CREATE_MISSING_FOLDERS,
    CONF_DIRECT_UPLOAD_MAX_MB,
    CONF_DIRECT_UPLOAD_TYPES,
    CONF_ENABLED_TOOLS,
    CONF_KNOWN_TOOLS,
    CONF_MAX_DELETE_PER_DAY,
    CONF_MAX_FILE_MB,
    CONF_MAX_TEXT_MB,
    CONF_MAX_UPLOAD_MB,
    CONF_TOOLS_WITHOUT_CONFIRMATION,
    CONF_UPLOAD_TOKEN_TTL_MIN,
    LEGACY_UPLOAD_BASE_FOLDERS,
)
from custom_components.onedrive_mcp.http import endpoint_path
from custom_components.onedrive_mcp.mcp.registry import TOOL_NAMES

from .conftest import MakeToken, bearer, rpc

READ_TOOLS = ["onedrive_list", "onedrive_search", "onedrive_download", "onedrive_get_audit_log"]
ORGANIZE_TOOLS = ["onedrive_create_folder", "onedrive_write_file", "onedrive_move", "onedrive_rename"]
DELETE_TOOLS = ["onedrive_delete"]
RESTORE_TOOLS = ["onedrive_restore"]  # ORGANIZE, im Katalog nach onedrive_delete (M7)
DIRECT_UPLOAD_TOOLS = ["onedrive_upload_local_file"]  # ORGANIZE, zuletzt im Katalog (M8)
ALL_TOOLS = READ_TOOLS + ORGANIZE_TOOLS + DELETE_TOOLS + RESTORE_TOOLS + DIRECT_UPLOAD_TOOLS


def _input(user_id: str, **overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        CONF_ALLOWED_USER: user_id,
        CONF_ENABLED_TOOLS: ["onedrive_list"],
        CONF_AUDIT_RETENTION_DAYS: 30,
        CONF_MAX_TEXT_MB: 2,
        CONF_MAX_FILE_MB: 20,
        CONF_MAX_UPLOAD_MB: 15,
        CONF_CREATE_MISSING_FOLDERS: False,
        CONF_CONFIRM_TTL_MIN: 10,
        CONF_TOOLS_WITHOUT_CONFIRMATION: ["onedrive_rename"],
        CONF_MAX_DELETE_PER_DAY: 25,
        CONF_UPLOAD_TOKEN_TTL_MIN: 3,
        CONF_DIRECT_UPLOAD_MAX_MB: 25,
        CONF_DIRECT_UPLOAD_TYPES: ["text", "images"],
    }
    values.update(overrides)
    return values


async def _open(hass: HomeAssistant, entry: MockConfigEntry) -> dict[str, Any]:
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    return dict(result)


def _suggested(result: dict[str, Any]) -> dict[str, Any]:
    return {str(key): key.description["suggested_value"] for key in result["data_schema"].schema if key.description}


async def test_shows_connection_info_and_defaults(hass: HomeAssistant, loaded_entry: MockConfigEntry, mcp_user: MockUser) -> None:
    """URL und Befehl (ohne Token), Vorbelegung mit den Standardwerten."""
    await hass.config.async_update(external_url="https://ha.example.com")
    result = await _open(hass, loaded_entry)

    url = f"https://ha.example.com/api/onedrive_mcp/{loaded_entry.entry_id}/mcp"
    assert result["description_placeholders"]["url"] == url
    command = result["description_placeholders"]["claude_code"]
    assert command.startswith(f"claude mcp add --transport http onedrive {url} ")
    assert "<LONG_LIVED_ACCESS_TOKEN>" in command
    assert "mock-access-token" not in command
    assert _suggested(result) == {
        CONF_ALLOWED_USER: mcp_user.id,
        CONF_ENABLED_TOOLS: sorted(READ_TOOLS),  # ändernde Tools standardmäßig aus (D10)
        CONF_AUDIT_RETENTION_DAYS: 90,
        CONF_MAX_TEXT_MB: 1,
        CONF_MAX_FILE_MB: 10,
        CONF_MAX_UPLOAD_MB: 10,
        CONF_CREATE_MISSING_FOLDERS: True,
        CONF_CONFIRM_TTL_MIN: 5,
        CONF_TOOLS_WITHOUT_CONFIRMATION: [],  # Bestätigung überall an (D8)
        CONF_MAX_DELETE_PER_DAY: 0,  # ohne Tageslimit (D32)
        CONF_UPLOAD_TOKEN_TTL_MIN: 2,
        CONF_DIRECT_UPLOAD_MAX_MB: 20,
        CONF_DIRECT_UPLOAD_TYPES: ["images", "pdf", "office", "opendocument", "text"],  # Audio/Video aus (D51)
    }


async def test_save_options(hass: HomeAssistant, loaded_entry: MockConfigEntry, mcp_user: MockUser) -> None:
    result = await _open(hass, loaded_entry)
    # NumberSelector liefert Zahlen als float.
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], _input(mcp_user.id, **{CONF_AUDIT_RETENTION_DAYS: 30.0, CONF_MAX_TEXT_MB: 2.0})
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert loaded_entry.options == {
        CONF_ENABLED_TOOLS: ["onedrive_list"],
        CONF_KNOWN_TOOLS: ALL_TOOLS,
        CONF_AUDIT_RETENTION_DAYS: 30,
        CONF_MAX_TEXT_MB: 2,
        CONF_MAX_FILE_MB: 20,
        CONF_MAX_UPLOAD_MB: 15,
        CONF_CREATE_MISSING_FOLDERS: False,
        CONF_CONFIRM_TTL_MIN: 10,
        CONF_TOOLS_WITHOUT_CONFIRMATION: ["onedrive_rename"],
        CONF_MAX_DELETE_PER_DAY: 25,
        CONF_UPLOAD_TOKEN_TTL_MIN: 3,
        CONF_DIRECT_UPLOAD_MAX_MB: 25,
        CONF_DIRECT_UPLOAD_TYPES: ["images", "text"],  # Dialog-Reihenfolge
    }
    assert loaded_entry.data[CONF_ALLOWED_USER] == mcp_user.id
    assert not loaded_entry.runtime_data.audit.audit.latest(5)  # kein Benutzerwechsel, kein Vermerk


async def test_save_drops_base_folders_from_1_1_0(hass: HomeAssistant, loaded_entry: MockConfigEntry, mcp_user: MockUser) -> None:
    """Die Option „Basisordner“ aus 1.1.0 gibt es nicht mehr (D49); Speichern entfernt sie, Fremdes bleibt."""
    hass.config_entries.async_update_entry(loaded_entry, options={LEGACY_UPLOAD_BASE_FOLDERS: ["/Obsidian"], "other": 1})
    result = await _open(hass, loaded_entry)
    assert LEGACY_UPLOAD_BASE_FOLDERS not in _suggested(result)
    result = await hass.config_entries.options.async_configure(result["flow_id"], _input(mcp_user.id))
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert LEGACY_UPLOAD_BASE_FOLDERS not in loaded_entry.options
    assert loaded_entry.options["other"] == 1


@pytest.mark.parametrize(
    ("overrides", "field", "error"),
    [
        ({CONF_AUDIT_RETENTION_DAYS: 0}, CONF_AUDIT_RETENTION_DAYS, "out_of_range"),
        ({CONF_AUDIT_RETENTION_DAYS: 366}, CONF_AUDIT_RETENTION_DAYS, "out_of_range"),
        ({CONF_MAX_TEXT_MB: 51}, CONF_MAX_TEXT_MB, "out_of_range"),
        ({CONF_MAX_FILE_MB: 0}, CONF_MAX_FILE_MB, "out_of_range"),
        ({CONF_MAX_FILE_MB: 2.5}, CONF_MAX_FILE_MB, "out_of_range"),
        ({CONF_MAX_FILE_MB: True}, CONF_MAX_FILE_MB, "out_of_range"),
        ({CONF_ENABLED_TOOLS: ["onedrive_delete_everything"]}, CONF_ENABLED_TOOLS, "invalid_tools"),
        ({CONF_ALLOWED_USER: "gibt-es-nicht"}, CONF_ALLOWED_USER, "invalid_user"),
        ({CONF_MAX_UPLOAD_MB: 51}, CONF_MAX_UPLOAD_MB, "out_of_range"),
        ({CONF_CONFIRM_TTL_MIN: 0}, CONF_CONFIRM_TTL_MIN, "out_of_range"),
        ({CONF_CONFIRM_TTL_MIN: 31}, CONF_CONFIRM_TTL_MIN, "out_of_range"),
        # Nur ändernde Tools können von der Bestätigung ausgenommen werden.
        ({CONF_TOOLS_WITHOUT_CONFIRMATION: ["onedrive_list"]}, CONF_TOOLS_WITHOUT_CONFIRMATION, "invalid_tools"),
        ({CONF_CREATE_MISSING_FOLDERS: "ja"}, CONF_CREATE_MISSING_FOLDERS, "invalid_value"),
        ({CONF_MAX_DELETE_PER_DAY: -1}, CONF_MAX_DELETE_PER_DAY, "out_of_range"),
        ({CONF_MAX_DELETE_PER_DAY: 100_001}, CONF_MAX_DELETE_PER_DAY, "out_of_range"),
        ({CONF_MAX_DELETE_PER_DAY: 2.5}, CONF_MAX_DELETE_PER_DAY, "out_of_range"),
        ({CONF_UPLOAD_TOKEN_TTL_MIN: 0}, CONF_UPLOAD_TOKEN_TTL_MIN, "out_of_range"),
        ({CONF_UPLOAD_TOKEN_TTL_MIN: 31}, CONF_UPLOAD_TOKEN_TTL_MIN, "out_of_range"),
        ({CONF_DIRECT_UPLOAD_MAX_MB: 0}, CONF_DIRECT_UPLOAD_MAX_MB, "out_of_range"),
        ({CONF_DIRECT_UPLOAD_MAX_MB: 51}, CONF_DIRECT_UPLOAD_MAX_MB, "out_of_range"),
    ],
)
async def test_invalid_input(
    hass: HomeAssistant, loaded_entry: MockConfigEntry, mcp_user: MockUser, overrides: dict[str, Any], field: str, error: str
) -> None:
    """Die eigene Prüfung hinter den Selektoren (direkt aufgerufen, da die Selektoren solche Werte gar nicht zulassen)."""
    result = await _open(hass, loaded_entry)
    flow = hass.config_entries.options._progress[result["flow_id"]]

    result = await flow.async_step_init(_input(mcp_user.id, **overrides))

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {field: error}
    assert loaded_entry.options == {}


async def test_tool_switches_take_effect_immediately(
    hass: HomeAssistant, client: TestClient, add_entry: Any, mcp_user: MockUser, make_token: MakeToken
) -> None:
    entry = await add_entry(mcp_user)
    token = await make_token(mcp_user)

    async def _tools() -> list[str]:
        resp = await client.post(endpoint_path(entry.entry_id), json=rpc("tools/list"), headers=bearer(token))
        return [tool["name"] for tool in (await resp.json())["result"]["tools"]]

    assert await _tools() == READ_TOOLS
    result = await _open(hass, entry)
    await hass.config_entries.options.async_configure(result["flow_id"], _input(mcp_user.id, **{CONF_ENABLED_TOOLS: ["onedrive_search"]}))
    assert await _tools() == ["onedrive_search"]

    # Ausgeschaltete Tools sind auch nicht aufrufbar.
    resp = await client.post(endpoint_path(entry.entry_id), json=rpc("tools/call", {"name": "onedrive_list"}), headers=bearer(token))
    assert (await resp.json())["error"]["message"] == "Unknown tool"

    result = await _open(hass, entry)
    await hass.config_entries.options.async_configure(result["flow_id"], _input(mcp_user.id, **{CONF_ENABLED_TOOLS: []}))
    assert await _tools() == []
    assert set(ALL_TOOLS) == TOOL_NAMES


async def test_change_allowed_user(
    hass: HomeAssistant,
    client: TestClient,
    add_entry: Any,
    mcp_user: MockUser,
    other_admin: MockUser,
    make_token: MakeToken,
) -> None:
    """Wechsel wirkt sofort: alter Benutzer 403, neuer 200; Vermerk im Audit-Log."""
    entry = await add_entry(mcp_user)
    old_token, new_token = await make_token(mcp_user), await make_token(other_admin)

    async def _status(token: str) -> int:
        return (await client.post(endpoint_path(entry.entry_id), json=rpc("ping"), headers=bearer(token))).status

    assert (await _status(old_token), await _status(new_token)) == (200, 403)

    result = await _open(hass, entry)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], _input(other_admin.id, **{CONF_ENABLED_TOOLS: READ_TOOLS})
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.data[CONF_ALLOWED_USER] == other_admin.id
    assert (await _status(old_token), await _status(new_token)) == (403, 200)
    note = entry.runtime_data.audit.audit.latest(1)[0]
    assert {k: note[k] for k in ("tool", "level", "outcome", "user", "previous_user")} == {
        "tool": "options",
        "level": "config",
        "outcome": "allowed_user_changed",
        "user": other_admin.id,
        "previous_user": mcp_user.id,
    }
    # Die gespeicherten Daten (Token) bleiben unverändert erhalten.
    assert entry.data["token"]["access_token"] == "mock-access-token"


async def test_organize_tools_can_be_switched_on(
    hass: HomeAssistant, client: TestClient, add_entry: Any, mcp_user: MockUser, make_token: MakeToken
) -> None:
    """Ändernde Tools sind erst nach dem Einschalten sichtbar; Annotation: nicht nur lesend, nicht zerstörend."""
    entry = await add_entry(mcp_user)
    token = await make_token(mcp_user)
    result = await _open(hass, entry)
    await hass.config_entries.options.async_configure(result["flow_id"], _input(mcp_user.id, **{CONF_ENABLED_TOOLS: ALL_TOOLS}))

    resp = await client.post(endpoint_path(entry.entry_id), json=rpc("tools/list"), headers=bearer(token))
    tools = {tool["name"]: tool for tool in (await resp.json())["result"]["tools"]}
    assert list(tools) == ALL_TOOLS
    for name in ORGANIZE_TOOLS + RESTORE_TOOLS + DIRECT_UPLOAD_TOOLS:
        assert tools[name]["annotations"]["readOnlyHint"] is False
        assert tools[name]["annotations"]["destructiveHint"] is False
        assert "confirm_token" in tools[name]["inputSchema"]["properties"]


async def test_old_tool_names_still_apply(hass: HomeAssistant, loaded_entry: MockConfigEntry, mcp_user: MockUser) -> None:
    """D52: gespeicherte alte Namen der Upload-Tools gelten unter dem neuen Namen; Speichern schreibt die neuen."""
    old = {
        CONF_ENABLED_TOOLS: [*READ_TOOLS, "onedrive_upload", "onedrive_request_upload_token"],
        CONF_TOOLS_WITHOUT_CONFIRMATION: ["onedrive_upload", "onedrive_request_upload_token"],
    }
    hass.config_entries.async_update_entry(loaded_entry, options=old)
    result = await _open(hass, loaded_entry)
    suggested = _suggested(result)
    assert suggested[CONF_ENABLED_TOOLS] == sorted([*READ_TOOLS, "onedrive_write_file", "onedrive_upload_local_file"])
    assert suggested[CONF_TOOLS_WITHOUT_CONFIRMATION] == ["onedrive_write_file", "onedrive_upload_local_file"]
