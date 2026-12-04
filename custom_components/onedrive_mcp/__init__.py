"""OneDrive MCP: MCP-Server für ein persönliches Microsoft OneDrive, betrieben in Home Assistant (Stand M8).

Ein Config-Entry je OneDrive mit eigenem Endpunkt ``/api/onedrive_mcp/<entry_id>/mcp``. Home Assistant prüft das
Access-Token; die View lässt nur den für den Entry gewählten Benutzer zu (D3, D13). Graph-Zugriffe laufen über die
OAuth2-Sitzung des Entries (D4); jeder Tool-Aufruf landet im Audit-Log (D9, D14).

Fehler beim Token-Refresh übersetzt Home Assistant selbst: endgültig abgelehnt (HTTP 4xx) -> ConfigEntryAuthFailed
und Reauth-Flow; vorübergehend (Netz, 429, 5xx) -> ConfigEntryNotReady mit automatischem Neuversuch.
"""

from __future__ import annotations

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.config_entry_oauth2_flow import OAuth2Session, async_get_config_entry_implementation
from homeassistant.helpers.typing import ConfigType
from homeassistant.loader import async_get_integration

from .client.graph import GraphClient
from .confirm import ConfirmTokens, confirm_ttl_minutes
from .connect_info import external_upload_url
from .const import CONF_ALLOWED_USER, DOMAIN
from .direct_upload import UploadTokens
from .http import McpView
from .mcp.protocol import McpServer
from .mcp.registry import ToolContext, build_tools, enabled_tool_names, enabled_tools
from .mcp.tools.direct_upload import NAME as REQUEST_UPLOAD_TOKEN
from .runtime import OneDriveMcpConfigEntry, RuntimeData
from .storage import async_load_audit, async_remove_audit
from .upload_http import DirectUploadView

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)
# Binärsensor „Upload-Endpunkt aktiv“ (D49).
PLATFORMS: list[Platform] = [Platform.BINARY_SENSOR]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Endpunkt einmal registrieren; er bedient alle Entries dieser Domain."""
    hass.http.register_view(McpView())
    # Direkt-Upload (M8, D46): nur mit Einmal-Token aus onedrive_request_upload_token.
    hass.http.register_view(DirectUploadView())
    return True


async def async_setup_entry(hass: HomeAssistant, entry: OneDriveMcpConfigEntry) -> bool:
    """Token prüfen/erneuern, Graph-Client, Audit-Log und Tools aufbauen."""
    allowed_user = entry.data.get(CONF_ALLOWED_USER)
    if not isinstance(allowed_user, str) or not allowed_user:
        # Entry aus 0.0.2 (M1) ohne erlaubten Benutzer: keine Migration (D13), Neu-Einrichtung nötig.
        raise ConfigEntryError(translation_domain=DOMAIN, translation_key="missing_allowed_user")

    implementation = await async_get_config_entry_implementation(hass, entry)
    session = OAuth2Session(hass, entry, implementation)
    # Erneuert ein abgelaufenes Access-Token mit dem Refresh-Token und speichert es im Entry.
    await session.async_ensure_token_valid()

    @callback
    def _auth_failed() -> None:
        entry.async_start_reauth(hass)

    graph = GraphClient(session, on_auth_failed=_auth_failed)
    audit = await async_load_audit(hass, entry.entry_id, lambda: entry.options)
    uploads = UploadTokens()
    tools = build_tools(
        ToolContext(
            graph=graph,
            audit=audit.audit,
            deletes=audit.deletes,
            options=lambda: entry.options,
            executor=hass.async_add_executor_job,
            # Gültigkeit je ausgestelltem Code aus den Optionen (D27); Schlüssel nur im Speicher dieses Entries.
            tokens=ConfirmTokens(ttl=lambda: confirm_ttl_minutes(entry.options) * 60),
            uploads=uploads,
            upload_url=lambda: external_upload_url(hass, entry.entry_id),
        )
    )
    integration = await async_get_integration(hass, DOMAIN)
    server = McpServer(
        name=DOMAIN,
        version=str(integration.version),
        # Je Nachricht gelesen: Tool-Schalter im Options-Flow wirken ohne Neuladen.
        tools=lambda: enabled_tools(tools, entry.options),
    )
    entry.runtime_data = RuntimeData(session=session, graph=graph, server=server, audit=audit, uploads=uploads)

    async def _options_updated(hass: HomeAssistant, entry: OneDriveMcpConfigEntry) -> None:
        # Tool ausgeschaltet: offene Upload-Tokens verfallen sofort (D46), nicht erst beim nächsten Upload-Versuch.
        if REQUEST_UPLOAD_TOKEN not in enabled_tool_names(entry.options):
            entry.runtime_data.uploads.clear()

    entry.async_on_unload(entry.add_update_listener(_options_updated))
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: OneDriveMcpConfigEntry) -> bool:
    """Sensor entladen, Audit-Log sofort speichern; der Endpunkt antwortet danach mit 404 (die View prüft den Zustand)."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    await entry.runtime_data.audit.async_flush()
    return unloaded


async def async_remove_entry(hass: HomeAssistant, entry: OneDriveMcpConfigEntry) -> None:
    """Audit-Log eines entfernten Entries löschen."""
    await async_remove_audit(hass, entry.entry_id)
