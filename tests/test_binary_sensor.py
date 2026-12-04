"""Binärsensor „Upload-Endpunkt aktiv“ (D49): an nur, solange ein Upload-Token offen ist."""

from __future__ import annotations

from datetime import timedelta

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNAVAILABLE, EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed

from custom_components.onedrive_mcp.const import CONF_ENABLED_TOOLS
from custom_components.onedrive_mcp.direct_upload import UploadTokens

TOOL = "onedrive_request_upload_token"


class _Clock:
    """Testuhr für die Tokens; ``start`` ist der echte Zeitpunkt, an dem sie gestellt wurde."""

    def __init__(self) -> None:
        self.now = 5000.0
        self.start = dt_util.utcnow()

    def __call__(self) -> float:
        return self.now


def _entity_id(hass: HomeAssistant, entry: MockConfigEntry) -> str:
    entity_id = er.async_get(hass).async_get_entity_id("binary_sensor", "onedrive_mcp", f"{entry.entry_id}_upload_endpoint")
    assert entity_id is not None
    return entity_id


def _issue(entry: MockConfigEntry, ttl_s: float) -> str:
    token: str = entry.runtime_data.uploads.issue(destination="/A", folder_id="F!1", user="u", ttl_s=ttl_s)
    return token


async def _advance(hass: HomeAssistant, clock: _Clock, seconds: float) -> None:
    clock.now += seconds
    # Die Zeit läuft für HA-Zeitgeber und Tokens gemeinsam weiter (kumuliert seit dem Stellen der Uhr).
    async_fire_time_changed(hass, clock.start + timedelta(seconds=clock.now - 5000.0))
    await hass.async_block_till_done()


def _fake_clock(entry: MockConfigEntry) -> _Clock:
    clock = _Clock()
    uploads: UploadTokens = entry.runtime_data.uploads
    uploads._clock = clock
    return clock


async def test_off_without_token(hass: HomeAssistant, loaded_entry: MockConfigEntry) -> None:
    entity_id = _entity_id(hass, loaded_entry)
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_OFF
    assert state.attributes["open_tokens"] == 0
    assert state.attributes["active_until"] is None
    registry_entry = er.async_get(hass).async_get(entity_id)
    assert registry_entry is not None
    assert registry_entry.entity_category is EntityCategory.DIAGNOSTIC
    assert registry_entry.translation_key == "upload_endpoint"


async def test_on_while_token_open_then_off_when_used(hass: HomeAssistant, loaded_entry: MockConfigEntry) -> None:
    entity_id = _entity_id(hass, loaded_entry)
    before = dt_util.utcnow()
    token = _issue(loaded_entry, 120)
    await hass.async_block_till_done()
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_ON
    assert state.attributes["open_tokens"] == 1
    until = dt_util.parse_datetime(state.attributes["active_until"])
    assert until is not None
    assert before + timedelta(seconds=118) <= until <= dt_util.utcnow() + timedelta(seconds=121)
    assert token not in str(state.attributes)  # kein Token in den Attributen

    assert loaded_entry.runtime_data.uploads.consume(token) is not None
    await hass.async_block_till_done()
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_OFF
    assert state.attributes["open_tokens"] == 0


async def test_off_when_tokens_expire(hass: HomeAssistant, loaded_entry: MockConfigEntry) -> None:
    """Ablauf ohne weitere Anfrage: der Zeitgeber schaltet aus, auch bei mehreren Tokens nacheinander."""
    entity_id = _entity_id(hass, loaded_entry)
    clock = _fake_clock(loaded_entry)
    _issue(loaded_entry, 60)
    _issue(loaded_entry, 120)
    await hass.async_block_till_done()
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == STATE_ON
    # „Aktiv bis“ ist das Ende des letzten Tokens, nicht des ersten.
    until = dt_util.parse_datetime(state.attributes["active_until"])
    assert until is not None
    assert clock.start + timedelta(seconds=118) <= until <= dt_util.utcnow() + timedelta(seconds=121)

    await _advance(hass, clock, 59)
    assert hass.states.get(entity_id).attributes["open_tokens"] == 2  # type: ignore[union-attr]
    await _advance(hass, clock, 2)
    state = hass.states.get(entity_id)
    assert state is not None
    assert (state.state, state.attributes["open_tokens"]) == (STATE_ON, 1)
    await _advance(hass, clock, 60)
    state = hass.states.get(entity_id)
    assert state is not None
    assert (state.state, state.attributes["open_tokens"], state.attributes["active_until"]) == (STATE_OFF, 0, None)


async def test_off_when_tool_switched_off(hass: HomeAssistant, loaded_entry: MockConfigEntry) -> None:
    entity_id = _entity_id(hass, loaded_entry)
    hass.config_entries.async_update_entry(loaded_entry, options={CONF_ENABLED_TOOLS: [TOOL]})
    await hass.async_block_till_done()
    _issue(loaded_entry, 120)
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == STATE_ON  # type: ignore[union-attr]

    hass.config_entries.async_update_entry(loaded_entry, options={CONF_ENABLED_TOOLS: []})
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == STATE_OFF  # type: ignore[union-attr]


async def test_unload_removes_listener_and_timer(hass: HomeAssistant, loaded_entry: MockConfigEntry) -> None:
    entity_id = _entity_id(hass, loaded_entry)
    clock = _fake_clock(loaded_entry)
    uploads: UploadTokens = loaded_entry.runtime_data.uploads
    _issue(loaded_entry, 60)
    await hass.async_block_till_done()
    assert uploads._listeners

    assert await hass.config_entries.async_unload(loaded_entry.entry_id)
    await hass.async_block_till_done()
    assert loaded_entry.state is ConfigEntryState.NOT_LOADED
    assert not uploads._listeners
    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE  # type: ignore[union-attr]
    await _advance(hass, clock, 61)  # kein Zeitgeber mehr, der in eine entladene Entität schreibt
    assert hass.states.get(entity_id).state == STATE_UNAVAILABLE  # type: ignore[union-attr]
