"""OneDrive MCP – Platzhalter (M0).

Diese Integration ist noch nicht funktionsfähig. Es existiert bewusst noch kein
config_flow.py, kein OAuth2-Handling und kein HTTP-Endpunkt – das ist der erste
Entwicklungsauftrag für Claude Code, siehe docs/START-PROMPT.md und SPEC.md.

manifest.json setzt deshalb "config_flow": false. Sobald config_flow.py existiert,
muss das auf true umgestellt werden (und "application_credentials" zu den
Dependencies ergänzt werden, siehe SPEC.md Abschnitt 2).
"""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Wird erst mit M1 implementiert (OAuth2-Setup, HTTP-View registrieren)."""
    raise NotImplementedError(
        "onedrive_mcp ist erst ein Gerüst – Setup wird in M1 implementiert."
    )


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Wird erst mit M1 implementiert."""
    raise NotImplementedError(
        "onedrive_mcp ist erst ein Gerüst – Unload wird in M1 implementiert."
    )
