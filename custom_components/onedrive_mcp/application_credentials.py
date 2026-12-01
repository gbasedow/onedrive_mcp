"""Application Credentials für Microsoft Graph (D4, D6).

Client-ID und -Secret der Azure-App „onedrive-mcp-ha" hinterlegt der Nutzer in Home Assistant unter
Einstellungen > Geräte & Dienste > Anwendungsanmeldedaten – niemals im Code (CLAUDE.md §3).
Hier wird nur der Autorisierungsserver beschrieben: die /consumers/-Endpunkte (nur persönliche Konten).
"""

from __future__ import annotations

from homeassistant.components.application_credentials import AuthorizationServer
from homeassistant.core import HomeAssistant
from homeassistant.helpers.config_entry_oauth2_flow import AUTH_CALLBACK_PATH, MY_AUTH_CALLBACK_PATH

from .const import OAUTH2_AUTHORIZE, OAUTH2_TOKEN

AZURE_APP_REGISTRATIONS_URL = "https://portal.azure.com/#view/Microsoft_AAD_RegisteredApps/ApplicationsListBlade"
DOCS_URL = "https://github.com/gbasedow/onedrive_mcp#einrichtung"


async def async_get_authorization_server(hass: HomeAssistant) -> AuthorizationServer:
    """Microsoft Identity Platform v2.0, Mandant ``consumers``."""
    return AuthorizationServer(authorize_url=OAUTH2_AUTHORIZE, token_url=OAUTH2_TOKEN)


async def async_get_description_placeholders(hass: HomeAssistant) -> dict[str, str]:
    """Platzhalter für den Hinweistext im Dialog „Anwendungsanmeldedaten hinzufügen".

    Die Redirect-URI wird so bestimmt, wie der OAuth2-Flow sie später tatsächlich verwendet
    (``config_entry_oauth2_flow.async_get_redirect_uri``): Ist „My Home Assistant" geladen (Teil von
    ``default_config``), ist es die my.home-assistant.io-Weiterleitung, sonst die eigene externe URL.
    """
    if "my" in hass.config.components:
        redirect_url = MY_AUTH_CALLBACK_PATH
    else:
        redirect_url = f"{hass.config.external_url or 'https://DEINE_HA_URL'}{AUTH_CALLBACK_PATH}"
    return {
        "app_registrations_url": AZURE_APP_REGISTRATIONS_URL,
        "docs_url": DOCS_URL,
        "redirect_url": redirect_url,
    }
