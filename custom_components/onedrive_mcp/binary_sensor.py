"""Binärsensor „Upload-Endpunkt aktiv“ (D49): zeigt, ob der Direkt-Upload-Endpunkt gerade annimmt.

Der Endpunkt ist nur an, solange ein ausgestelltes Upload-Token weder abgelaufen noch benutzt ist (D46); sonst antwortet
er wie ein unbekannter Pfad. Der Sensor macht das sichtbar: ``on`` mit der Zahl offener Tokens und dem Zeitpunkt, zu dem
das letzte abläuft. Er wird beim Ausstellen, Einlösen und Verwerfen benachrichtigt und stellt sich für den Ablauf einen
Zeitgeber auf das nächste Ende. Kein Token, kein Ziel, kein Benutzer steht in den Attributen.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

from homeassistant.components.binary_sensor import BinarySensorEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_call_later
from homeassistant.util import dt as dt_util

from .const import DOMAIN
from .direct_upload import UploadTokens
from .runtime import OneDriveMcpConfigEntry

PARALLEL_UPDATES = 0


async def async_setup_entry(hass: HomeAssistant, entry: OneDriveMcpConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback) -> None:
    """Einen Sensor je Entry anlegen."""
    async_add_entities([UploadEndpointSensor(entry)])


class UploadEndpointSensor(BinarySensorEntity):
    """An, solange der Upload-Endpunkt dieses Entries ein offenes Token hat."""

    _attr_has_entity_name = True
    _attr_translation_key = "upload_endpoint"
    _attr_should_poll = False
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, entry: OneDriveMcpConfigEntry) -> None:
        """Sensor an die Upload-Tokens des Entries binden."""
        self._uploads: UploadTokens = entry.runtime_data.uploads
        self._cancel_timer: Callable[[], None] | None = None
        self._attr_unique_id = f"{entry.entry_id}_upload_endpoint"
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, entry.entry_id)}, name=entry.title, entry_type=DeviceEntryType.SERVICE)

    async def async_added_to_hass(self) -> None:
        """Für Änderungen anmelden und den Ablauf-Zeitgeber stellen."""
        self.async_on_remove(self._uploads.add_listener(self._changed))
        self.async_on_remove(self._stop_timer)
        self._schedule()

    @property
    def is_on(self) -> bool:
        """Ob gerade ein Token offen ist."""
        return self._uploads.active()

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Zahl offener Tokens und Ende des letzten (UTC); ohne Token keins."""
        remaining = self._uploads.remaining()
        until: datetime | None = dt_util.utcnow() + timedelta(seconds=max(remaining)) if remaining else None
        return {"open_tokens": len(remaining), "active_until": until.isoformat(timespec="seconds") if until else None}

    @callback
    def _changed(self) -> None:
        self._schedule()
        self.async_write_ha_state()

    @callback
    def _expired(self, _now: datetime) -> None:
        self._cancel_timer = None
        self._changed()

    @callback
    def _schedule(self) -> None:
        """Zeitgeber auf das nächste Ablaufen eines Tokens stellen (oder keinen, wenn keins offen ist)."""
        self._stop_timer()
        remaining = self._uploads.remaining()
        if remaining:
            self._cancel_timer = async_call_later(self.hass, max(min(remaining), 0.0), self._expired)

    @callback
    def _stop_timer(self) -> None:
        if self._cancel_timer is not None:
            self._cancel_timer()
            self._cancel_timer = None
