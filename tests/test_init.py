"""Setup/Unload (M1): gespeichertes Token prüfen und bei Bedarf erneuern."""

from __future__ import annotations

import time
from http import HTTPStatus

import pytest
from aiohttp import ClientError
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.onedrive_mcp.const import DOMAIN, OAUTH2_TOKEN

from .conftest import CLIENT_ID, CLIENT_SECRET, token_data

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
    assert config_entry.runtime_data.token["access_token"] == "mock-access-token"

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
        data={"auth_implementation": "gibt-es-nicht", "token": token_data()},
    )
    entry.add_to_hass(hass)

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert aioclient_mock.call_count == 0
