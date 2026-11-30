"""Config-Flow (M1, M2): Microsoft-Login per OAuth2, erlaubter HA-Benutzer; Options-Dialog mit den Verbindungsdaten.

Ablauf: Anwendungsanmeldedaten wählen (application_credentials) -> Microsoft-Login (/consumers/, nur persönliche
Konten) -> Token holen (HA-Helfer ``config_entry_oauth2_flow``) -> einmal ``GET /me/drive`` als Nachweis, dass das
Token für Graph taugt, und als stabile Kennung des Laufwerks (unique_id) -> erlaubten HA-Benutzer wählen (D3, D13)
-> Config-Entry anlegen.

Das Token (Access- und Refresh-Token) speichert Home Assistant im Config-Entry (``.storage``) – es gelangt nie in
Code, Logs oder dieses Repo (CLAUDE.md §3). Auch die Antwort von Graph wird nicht geloggt.

Reauth: Läuft der Refresh-Token ab oder wird der Zugriff widerrufen, startet HA den Reauth-Flow; er muss mit
demselben OneDrive abgeschlossen werden (``wrong_account`` sonst); der erlaubte Benutzer bleibt erhalten.

Options-Dialog (M2): zeigt nur Verbindungs-URL und Claude-Code-Befehl; Tool-Schalter usw. folgen in M5.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any, override

import probatio
from aiohttp import ClientError, ClientTimeout
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntry, ConfigFlowResult, OptionsFlow
from homeassistant.const import CONF_ACCESS_TOKEN, CONF_TOKEN
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.config_entry_oauth2_flow import AbstractOAuth2FlowHandler
from homeassistant.helpers.selector import SelectOptionDict, SelectSelector, SelectSelectorConfig, SelectSelectorMode

from .connect_info import claude_code_command, connection_url
from .const import CONF_ALLOWED_USER, DEFAULT_TITLE, DOMAIN, GRAPH_BASE_URL, GRAPH_TIMEOUT_S, OAUTH2_SCOPES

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


async def selectable_users(hass: HomeAssistant) -> list[tuple[str, str]]:
    """Aktive, nicht systemeigene Benutzer als (ID, Anzeige); Nicht-Administratoren zuerst, dann nach Name (D13)."""
    users = [user for user in await hass.auth.async_get_users() if user.is_active and not user.system_generated]
    users.sort(key=lambda user: (user.is_admin, (user.name or user.id).casefold()))
    return [(user.id, f"{user.name or user.id} (Administrator)" if user.is_admin else user.name or user.id) for user in users]


def _user_selector(users: list[tuple[str, str]]) -> SelectSelector:
    options = [SelectOptionDict(value=user_id, label=label) for user_id, label in users]
    return SelectSelector(SelectSelectorConfig(options=options, mode=SelectSelectorMode.DROPDOWN))


class OneDriveMcpFlowHandler(AbstractOAuth2FlowHandler, domain=DOMAIN):
    """OAuth2-Flow gegen die Azure-App „onedrive-mcp-ha"."""

    DOMAIN = DOMAIN
    VERSION = 1
    MINOR_VERSION = 1

    def __init__(self) -> None:
        """Zwischenstand zwischen Microsoft-Login und Benutzerauswahl."""
        super().__init__()
        self._oauth_data: dict[str, Any] = {}
        self._title = DEFAULT_TITLE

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
        self._oauth_data = data
        self._title = _title_from_drive(drive)
        return await self.async_step_allowed_user()

    async def async_step_allowed_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Den einzigen HA-Benutzer wählen, dessen Token den MCP-Endpunkt nutzen darf (D3, D13)."""
        users = await selectable_users(self.hass)
        errors: dict[str, str] = {}
        if user_input is not None:
            if user_input.get(CONF_ALLOWED_USER) in {user_id for user_id, _ in users}:
                return self.async_create_entry(
                    title=self._title, data={**self._oauth_data, CONF_ALLOWED_USER: user_input[CONF_ALLOWED_USER]}
                )
            errors[CONF_ALLOWED_USER] = "invalid_user"
        return self.async_show_form(
            step_id="allowed_user",
            data_schema=probatio.Schema({probatio.Required(CONF_ALLOWED_USER): _user_selector(users)}),
            errors=errors,
        )

    @staticmethod
    @callback
    @override
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        """Options-Dialog (M2: nur Verbindungsdaten)."""
        return OneDriveMcpOptionsFlow()

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        """Von HA gestartet, wenn der Token-Refresh endgültig scheitert."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Hinweis anzeigen, danach erneuter Microsoft-Login."""
        if user_input is None:
            return self.async_show_form(step_id="reauth_confirm")
        return await self.async_step_user()


class OneDriveMcpOptionsFlow(OptionsFlow):
    """Zeigt Verbindungs-URL und Claude-Code-Befehl; ändert keine Optionen (Schalter folgen in M5)."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Hinweis anzeigen; Absenden lässt die Optionen unverändert."""
        if user_input is not None:
            return self.async_create_entry(data=dict(self.config_entry.options))
        url = connection_url(self.hass, self.config_entry.entry_id)
        return self.async_show_form(
            step_id="init",
            data_schema=probatio.Schema({}),
            description_placeholders={"url": url, "claude_code": claude_code_command(url)},
        )
