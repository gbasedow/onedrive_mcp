"""OneDrive MCP – Stand M1 (OAuth2-Spike).

Der Config-Flow (config_flow.py) meldet ein persönliches Microsoft-Konto per OAuth2 an und speichert das Token im
Config-Entry. Beim Setup wird hier nur geprüft, dass das gespeicherte Token gültig ist bzw. sich erneuern lässt.
Noch kein HTTP-Endpunkt und keine Tools (ab M2, siehe SPEC.md Abschnitt 7).

Fehler beim Token-Refresh übersetzt Home Assistant selbst: endgültig abgelehnt (HTTP 4xx) -> ConfigEntryAuthFailed
und Reauth-Flow; vorübergehend (Netz, 429, 5xx) -> ConfigEntryNotReady mit automatischem Neuversuch.
"""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.config_entry_oauth2_flow import OAuth2Session, async_get_config_entry_implementation

from .const import DOMAIN

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

type OneDriveMcpConfigEntry = ConfigEntry[OAuth2Session]


async def async_setup_entry(hass: HomeAssistant, entry: OneDriveMcpConfigEntry) -> bool:
    """OAuth2-Sitzung aufbauen und das Token einmal prüfen (ggf. erneuern)."""
    implementation = await async_get_config_entry_implementation(hass, entry)
    session = OAuth2Session(hass, entry, implementation)
    # Erneuert ein abgelaufenes Access-Token mit dem Refresh-Token und speichert es im Entry.
    await session.async_ensure_token_valid()
    entry.runtime_data = session
    return True


async def async_unload_entry(hass: HomeAssistant, entry: OneDriveMcpConfigEntry) -> bool:
    """Nichts abzubauen: keine Plattformen, kein Endpunkt (M1)."""
    return True
