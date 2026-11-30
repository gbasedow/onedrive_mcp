"""Gemeinsame Fixtures: Testanmeldedaten für application_credentials, ein gespeicherter Config-Entry.

Alle Werte hier sind Platzhalter für Tests – keine echten Zugangsdaten (CLAUDE.md §3). Netzwerkzugriffe sind durch
das Test-Plugin gesperrt; Microsoft-Endpunkte werden mit ``aioclient_mock`` beantwortet.
"""

from __future__ import annotations

import time
from typing import Any

import pytest
from homeassistant.components.application_credentials import ClientCredential, async_import_client_credential
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.onedrive_mcp.const import DOMAIN

CLIENT_ID = "test-client-id"
CLIENT_SECRET = "test-client-secret"  # Platzhalter, kein echtes Secret
DRIVE_ID = "0123456789abcdef"
OWNER_NAME = "Test Person"
DRIVE_RESPONSE: dict[str, Any] = {
    "id": DRIVE_ID,
    "driveType": "personal",
    "owner": {"user": {"displayName": OWNER_NAME, "id": "0123456789abcdef"}},
}


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Integration aus ``custom_components`` laden."""


@pytest.fixture
async def setup_credentials(hass: HomeAssistant) -> None:
    """Anwendungsanmeldedaten anlegen, wie der Nutzer es in der HA-UI tut."""
    assert await async_setup_component(hass, "application_credentials", {})
    await async_import_client_credential(hass, DOMAIN, ClientCredential(CLIENT_ID, CLIENT_SECRET), DOMAIN)


def token_data(*, expires_at: float | None = None) -> dict[str, Any]:
    """Token, wie ``config_entry_oauth2_flow`` es im Entry ablegt."""
    return {
        "access_token": "mock-access-token",
        "refresh_token": "mock-refresh-token",
        "token_type": "Bearer",
        "expires_in": 3600,
        "expires_at": time.time() + 3600 if expires_at is None else expires_at,
        "scope": "Files.ReadWrite.All openid",
    }


@pytest.fixture
def config_entry(hass: HomeAssistant) -> MockConfigEntry:
    """Ein bereits eingerichtetes OneDrive (noch nicht geladen)."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=f"OneDrive MCP ({OWNER_NAME})",
        unique_id=DRIVE_ID,
        data={"auth_implementation": DOMAIN, "token": token_data()},
    )
    entry.add_to_hass(hass)
    return entry
