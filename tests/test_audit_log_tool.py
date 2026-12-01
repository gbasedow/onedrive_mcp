"""``onedrive_get_audit_log`` (D20)."""

from __future__ import annotations

import json
from typing import Any

import pytest
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.onedrive_mcp.const import CONF_AUDIT_RETENTION_DAYS
from custom_components.onedrive_mcp.mcp.protocol import REQUEST_USER
from custom_components.onedrive_mcp.mcp.tools.audit_log import DESCRIPTION
from custom_components.onedrive_mcp.mcp.tools.common import tool_error

from .conftest import rpc


async def _call(entry: MockConfigEntry, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
    token = REQUEST_USER.set("user-id")
    try:
        params: dict[str, Any] = {"name": "onedrive_get_audit_log", "arguments": arguments or {}}
        outcome = await entry.runtime_data.server.handle_message(rpc("tools/call", params))
    finally:
        REQUEST_USER.reset(token)
    assert outcome.body is not None
    result: dict[str, Any] = outcome.body["result"]
    return result


async def test_newest_first_and_self_recorded(loaded_entry: MockConfigEntry) -> None:
    audit = loaded_entry.runtime_data.audit.audit
    audit.record(tool="onedrive_list", level="read", outcome="ok", path="/a", count=1, user="user-id")
    audit.record(tool="onedrive_search", level="read", outcome="error", path="/b", user="user-id", error="not_found")

    result = await _call(loaded_entry)
    payload = json.loads(result["content"][0]["text"])

    assert result["isError"] is False
    assert [entry["tool"] for entry in payload["entries"]] == ["onedrive_search", "onedrive_list"]
    assert (payload["count"], payload["total"], payload["retention_days"]) == (2, 2, 90)

    # Der Abruf selbst wird protokolliert und erscheint beim nächsten Mal als neuester Eintrag.
    payload = json.loads((await _call(loaded_entry, {"limit": 1}))["content"][0]["text"])
    assert [entry["tool"] for entry in payload["entries"]] == ["onedrive_get_audit_log"]
    assert payload["entries"][0]["count"] == 2
    assert payload["total"] == 3


async def test_retention_from_options(hass: HomeAssistant, loaded_entry: MockConfigEntry) -> None:
    """Geänderte Aufbewahrung wirkt sofort, auch auf vorhandene Einträge."""
    audit = loaded_entry.runtime_data.audit.audit
    audit.record(tool="onedrive_list", level="read", outcome="ok")
    hass.config_entries.async_update_entry(loaded_entry, options={CONF_AUDIT_RETENTION_DAYS: 7})

    payload = json.loads((await _call(loaded_entry))["content"][0]["text"])

    assert payload["retention_days"] == 7
    assert payload["count"] == 1


@pytest.mark.parametrize(
    ("arguments", "fragment"), [({"limit": 0}, "limit must be"), ({"limit": 501}, "limit must be"), ({"x": 1}, "Unknown")]
)
async def test_invalid_arguments(loaded_entry: MockConfigEntry, arguments: dict[str, Any], fragment: str) -> None:
    result = await _call(loaded_entry, arguments)
    assert result["isError"] is True
    assert fragment in result["content"][0]["text"]


def test_description_names_delete_fields() -> None:
    """D37: Die Beschreibung nennt die Felder, unter denen Claude Löschzähler und Tageslimit findet."""
    assert "deleted_today" in DESCRIPTION
    assert "max_delete_per_day" in DESCRIPTION


def test_error_facts_cannot_override_outcome_or_code() -> None:
    """Zusätzliche Audit-Fakten eines Fehlers (D37) überschreiben weder ``outcome`` noch den Fehlercode."""
    result = tool_error("x", code="daily_delete_limit", path="/a", audit={"outcome": "ok", "error": "other", "count": 3})
    assert result.audit == {"outcome": "error", "error": "daily_delete_limit", "path": "/a", "count": 3}
