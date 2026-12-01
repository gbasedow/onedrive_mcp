"""Setup/Unload/Entfernen: Token prüfen bzw. erneuern, erlaubter Benutzer Pflicht (D13), Audit-Log-Speicher."""

from __future__ import annotations

import time
from http import HTTPStatus
from typing import Any

import pytest
from aiohttp import ClientError
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.onedrive_mcp.const import DOMAIN, OAUTH2_TOKEN
from custom_components.onedrive_mcp.storage import audit_store_key

from .conftest import CLIENT_ID, CLIENT_SECRET, entry_data, token_data

pytestmark = pytest.mark.usefixtures("setup_credentials")


def _expire(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    hass.config_entries.async_update_entry(entry, data={**entry.data, "token": token_data(expires_at=time.time() - 10)})


async def test_setup_and_unload_valid_token(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Gültiges Token: Setup ohne Netzwerkzugriff, Unload sauber."""
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.LOADED
    assert aioclient_mock.call_count == 0
    assert config_entry.runtime_data.session.token["access_token"] == "mock-access-token"

    assert await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.NOT_LOADED


async def test_setup_refreshes_expired_token(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Abgelaufenes Token wird per Refresh-Token erneuert und im Entry gespeichert."""
    _expire(hass, config_entry)
    aioclient_mock.post(
        OAUTH2_TOKEN,
        json={"access_token": "refreshed-access-token", "refresh_token": "refreshed-refresh-token", "expires_in": 3600},
    )

    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.LOADED
    assert aioclient_mock.call_count == 1
    posted = aioclient_mock.mock_calls[0][2]
    assert posted["grant_type"] == "refresh_token"
    assert posted["refresh_token"] == "mock-refresh-token"
    assert posted["client_id"] == CLIENT_ID
    assert posted["client_secret"] == CLIENT_SECRET
    token = config_entry.data["token"]
    assert token["access_token"] == "refreshed-access-token"
    assert token["refresh_token"] == "refreshed-refresh-token"
    assert token["expires_at"] > time.time()


@pytest.mark.parametrize("status", [HTTPStatus.BAD_REQUEST, HTTPStatus.UNAUTHORIZED])
async def test_refresh_rejected_starts_reauth(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    status: HTTPStatus,
) -> None:
    """Microsoft lehnt den Refresh-Token ab (widerrufen/abgelaufen): Setup-Fehler und Reauth-Flow."""
    _expire(hass, config_entry)
    aioclient_mock.post(OAUTH2_TOKEN, status=status, json={"error": "invalid_grant"})

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["handler"] == DOMAIN
    assert flows[0]["context"]["source"] == SOURCE_REAUTH
    assert flows[0]["context"]["entry_id"] == config_entry.entry_id


@pytest.mark.parametrize(
    "token_mock",
    [
        {"status": HTTPStatus.INTERNAL_SERVER_ERROR},
        {"status": HTTPStatus.TOO_MANY_REQUESTS},
        {"exc": ClientError()},
    ],
    ids=["500", "429", "client_error"],
)
async def test_refresh_transient_error_retries(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    token_mock: dict[str, object],
) -> None:
    """Vorübergehende Störung bei Microsoft: Setup wird später wiederholt, kein Reauth."""
    _expire(hass, config_entry)
    aioclient_mock.post(OAUTH2_TOKEN, **token_mock)

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.SETUP_RETRY
    assert not hass.config_entries.flow.async_progress()


async def test_credentials_removed(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    """Entry verweist auf nicht (mehr) vorhandene Anmeldedaten: Setup scheitert, Reauth wird angeboten."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="0123456789abcdef",
        data={**entry_data("user-id"), "auth_implementation": "gibt-es-nicht"},
    )
    entry.add_to_hass(hass)

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert aioclient_mock.call_count == 0


async def test_entry_without_allowed_user(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    """Entry aus 0.0.2 (M1) ohne erlaubten Benutzer: Setup-Fehler mit Hinweis auf Neu-Einrichtung, kein Graph-Zugriff."""
    entry = MockConfigEntry(domain=DOMAIN, unique_id="0123456789abcdef", data={"auth_implementation": DOMAIN, "token": token_data()})
    entry.add_to_hass(hass)

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert entry.reason is not None
    assert "0.0.2" in entry.reason
    assert aioclient_mock.call_count == 0
    assert not hass.config_entries.flow.async_progress()  # kein Reauth: der hilft hier nicht


async def test_audit_saved_on_unload_and_removed_with_entry(
    hass: HomeAssistant, loaded_entry: MockConfigEntry, hass_storage: dict[str, Any]
) -> None:
    """Unload schreibt das Audit-Log sofort; Entfernen des Entries löscht es."""
    key = audit_store_key(loaded_entry.entry_id)
    loaded_entry.runtime_data.audit.audit.record(tool="onedrive_list", level="read", outcome="ok", path="/", count=0)

    assert await hass.config_entries.async_unload(loaded_entry.entry_id)
    await hass.async_block_till_done()
    assert hass_storage[key]["data"]["entries"][0]["tool"] == "onedrive_list"

    await hass.config_entries.async_remove(loaded_entry.entry_id)
    await hass.async_block_till_done()
    assert key not in hass_storage
