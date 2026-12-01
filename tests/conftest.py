"""Gemeinsame Fixtures: Anwendungsanmeldedaten, Config-Entry, HA-Benutzer mit Long-Lived-Tokens, MCP-Client.

Alle Werte hier sind Platzhalter für Tests – keine echten Zugangsdaten (CLAUDE.md §3). Netzwerkzugriffe sind durch
das Test-Plugin gesperrt; Microsoft-Endpunkte werden mit ``aioclient_mock`` beantwortet.
"""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable
from datetime import timedelta
from typing import Any

import pytest
from aiohttp.test_utils import TestClient
from homeassistant.auth.const import GROUP_ID_ADMIN
from homeassistant.auth.models import TOKEN_TYPE_LONG_LIVED_ACCESS_TOKEN, User
from homeassistant.components.application_credentials import ClientCredential, async_import_client_credential
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockConfigEntry, MockUser
from pytest_homeassistant_custom_component.typing import ClientSessionGenerator

from custom_components.onedrive_mcp.const import CONF_ALLOWED_USER, DOMAIN, GRAPH_BASE_URL

type MakeToken = Callable[[User], Awaitable[str]]

MCP_HEADERS = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
ROOT_CHILDREN_URL = f"{GRAPH_BASE_URL}/me/drive/root/children"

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
async def mcp_user(hass: HomeAssistant) -> MockUser:
    """Eigener Benutzer ohne Adminrechte für den MCP-Zugriff (D13)."""
    return MockUser(name="MCP client").add_to_hass(hass)


@pytest.fixture
async def other_admin(hass: HomeAssistant) -> MockUser:
    """Ein anderer, sogar privilegierterer Benutzer: darf trotzdem nicht zugelassen werden."""
    admin_group = await hass.auth.async_get_group(GROUP_ID_ADMIN)
    return MockUser(name="Admin", groups=[admin_group]).add_to_hass(hass)


@pytest.fixture
def make_token(hass: HomeAssistant) -> MakeToken:
    """Long-Lived Access Token für einen Benutzer erzeugen, wie die HA-Profilseite es tut."""

    async def _make(user: User) -> str:
        refresh_token = await hass.auth.async_create_refresh_token(
            user,
            client_name=f"test token {user.id}",
            token_type=TOKEN_TYPE_LONG_LIVED_ACCESS_TOKEN,
            access_token_expiration=timedelta(days=30),
        )
        return hass.auth.async_create_access_token(refresh_token)

    return _make


def entry_data(user_id: str, **token_overrides: Any) -> dict[str, Any]:
    """Entry-Daten, wie der Config-Flow sie speichert."""
    return {"auth_implementation": DOMAIN, "token": token_data(**token_overrides), CONF_ALLOWED_USER: user_id}


@pytest.fixture
def config_entry(hass: HomeAssistant, mcp_user: MockUser) -> MockConfigEntry:
    """Ein bereits eingerichtetes OneDrive (noch nicht geladen), erlaubt für ``mcp_user``."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=f"OneDrive MCP ({OWNER_NAME})",
        unique_id=DRIVE_ID,
        data=entry_data(mcp_user.id),
    )
    entry.add_to_hass(hass)
    return entry


@pytest.fixture
def add_entry(hass: HomeAssistant, setup_credentials: None) -> Callable[..., Awaitable[MockConfigEntry]]:
    """Einen Entry für ``user`` anlegen und laden (eigene unique_id je Benutzer)."""

    async def _add(user: User, options: dict[str, Any] | None = None) -> MockConfigEntry:
        entry = MockConfigEntry(
            domain=DOMAIN, title=f"OneDrive {user.id[:8]}", unique_id=f"drive-{user.id}", data=entry_data(user.id), options=options or {}
        )
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        return entry

    return _add


@pytest.fixture
async def loaded_entry(hass: HomeAssistant, setup_credentials: None, config_entry: MockConfigEntry) -> MockConfigEntry:
    """``config_entry``, eingerichtet und geladen."""
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    return config_entry


@pytest.fixture
async def client(hass: HomeAssistant, hass_client_no_auth: ClientSessionGenerator, setup_credentials: None) -> TestClient:
    """HTTP-Client ohne eigene Anmeldedaten; jeder Test setzt den Authorization-Header selbst."""
    # Der Test-Client friert den aiohttp-Router ein; die Integration muss ihre View vorher registrieren.
    assert await async_setup_component(hass, "http", {})
    assert await async_setup_component(hass, "auth", {})
    assert await async_setup_component(hass, DOMAIN, {})
    return await hass_client_no_auth()


def rpc(method: str, params: dict[str, Any] | None = None, request_id: int | str = 1) -> dict[str, Any]:
    """JSON-RPC-Anfrage bauen."""
    message: dict[str, Any] = {"jsonrpc": "2.0", "id": request_id, "method": method}
    if params is not None:
        message["params"] = params
    return message


def bearer(token: str) -> dict[str, str]:
    """MCP-Header mit Authorization."""
    return {**MCP_HEADERS, "Authorization": f"Bearer {token}"}
