"""Config-Flow (M1): Microsoft-Login per OAuth2 und Speichern des Tokens.

Ablauf: Anwendungsanmeldedaten wählen (application_credentials) -> Microsoft-Login (/consumers/, nur persönliche
Konten) -> Token holen (HA-Helfer ``config_entry_oauth2_flow``) -> einmal ``GET /me/drive`` als Nachweis, dass das
Token für Graph taugt, und als stabile Kennung des Laufwerks (unique_id) -> Config-Entry anlegen.

Das Token (Access- und Refresh-Token) speichert Home Assistant im Config-Entry (``.storage``) – es gelangt nie in
Code, Logs oder dieses Repo (CLAUDE.md §3). Auch die Antwort von Graph wird nicht geloggt.

Reauth: Läuft der Refresh-Token ab oder wird der Zugriff widerrufen, startet HA den Reauth-Flow; er muss mit
demselben OneDrive abgeschlossen werden (``wrong_account`` sonst).

Noch nicht enthalten (M2): Auswahl des erlaubten HA-Benutzers (CONF_ALLOWED_USER), Options-Flow.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any, override

from aiohttp import ClientError, ClientTimeout
from homeassistant.config_entries import SOURCE_REAUTH, ConfigFlowResult
from homeassistant.const import CONF_ACCESS_TOKEN, CONF_TOKEN
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.config_entry_oauth2_flow import AbstractOAuth2FlowHandler

from .const import DEFAULT_TITLE, DOMAIN, GRAPH_BASE_URL, GRAPH_TIMEOUT_S, OAUTH2_SCOPES

_LOGGER = logging.getLogger(__name__)


class DriveLookupError(Exception):
    """``GET /me/drive`` hat keine verwertbare Antwort geliefert."""


async def async_get_drive(hass: HomeAssistant, access_token: str) -> dict[str, Any]:
    """Laufwerk des angemeldeten Kontos abfragen (nur id, driveType, owner).

    Wirft ``DriveLookupError`` bei Netzwerkfehler, HTTP-Status != 200 oder fehlender ``id``. Loggt weder Token noch
    Antwortinhalt, nur HTTP-Status bzw. Fehlerklasse.
    """
    session = async_get_clientsession(hass)
    try:
        async with session.get(
            f"{GRAPH_BASE_URL}/me/drive",
            params={"$select": "id,driveType,owner"},
            headers={"Authorization": f"Bearer {access_token}"},
            timeout=ClientTimeout(total=GRAPH_TIMEOUT_S),
        ) as resp:
            if resp.status != 200:
                _LOGGER.warning("Microsoft Graph /me/drive antwortete mit HTTP %s", resp.status)
                raise DriveLookupError
            drive = await resp.json()
    except (ClientError, TimeoutError, ValueError) as err:
        _LOGGER.warning("Microsoft Graph /me/drive nicht erreichbar: %s", type(err).__name__)
        raise DriveLookupError from err
    if not isinstance(drive, dict) or not isinstance(drive.get("id"), str) or not drive["id"]:
        _LOGGER.warning("Microsoft Graph /me/drive lieferte keine Laufwerks-ID")
        raise DriveLookupError
    return drive


def _title_from_drive(drive: Mapping[str, Any]) -> str:
    """„OneDrive MCP (<Anzeigename des Kontoinhabers>)", ohne Anzeigenamen „OneDrive MCP"."""
    owner = drive.get("owner")
    user = owner.get("user") if isinstance(owner, Mapping) else None
    name = user.get("displayName") if isinstance(user, Mapping) else None
    if isinstance(name, str) and name.strip():
        return f"{DEFAULT_TITLE} ({name.strip()})"
    return DEFAULT_TITLE


class OneDriveMcpFlowHandler(AbstractOAuth2FlowHandler, domain=DOMAIN):
    """OAuth2-Flow gegen die Azure-App „onedrive-mcp-ha"."""

    DOMAIN = DOMAIN
    VERSION = 1
    MINOR_VERSION = 1

    @property
    @override
    def logger(self) -> logging.Logger:
        return _LOGGER

    @property
    @override
    def extra_authorize_data(self) -> dict[str, Any]:
        """Scopes (D4) und erzwungene Kontoauswahl.

        ``prompt=select_account`` verhindert, dass Microsoft still ein gerade im Browser angemeldetes, anderes
        Konto verwendet – wichtig vor allem beim Reauth.
        """
        return {"scope": " ".join(OAUTH2_SCOPES), "prompt": "select_account"}

    @override
    async def async_oauth_create_entry(self, data: dict[str, Any]) -> ConfigFlowResult:
        """Token prüfen (``GET /me/drive``), Laufwerk als unique_id setzen, Entry anlegen bzw. aktualisieren."""
        try:
            drive = await async_get_drive(self.hass, data[CONF_TOKEN][CONF_ACCESS_TOKEN])
        except DriveLookupError:
            return self.async_abort(reason="cannot_connect")

        await self.async_set_unique_id(drive["id"])

        if self.source == SOURCE_REAUTH:
            self._abort_if_unique_id_mismatch(reason="wrong_account")
            return self.async_update_reload_and_abort(self._get_reauth_entry(), data_updates=data)

        self._abort_if_unique_id_configured()
        return self.async_create_entry(title=_title_from_drive(drive), data=data)

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        """Von HA gestartet, wenn der Token-Refresh endgültig scheitert."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Hinweis anzeigen, danach erneuter Microsoft-Login."""
        if user_input is None:
            return self.async_show_form(step_id="reauth_confirm")
        return await self.async_step_user()
