"""Config-Flow (M1–M3): Microsoft-Login per OAuth2, erlaubter HA-Benutzer; Options-Dialog mit Einstellungen.

Ablauf: Anwendungsanmeldedaten wählen (application_credentials) -> Microsoft-Login (/consumers/, nur persönliche
Konten) -> Token holen (HA-Helfer ``config_entry_oauth2_flow``) -> einmal ``GET /me/drive`` als Nachweis, dass das
Token für Graph taugt, und als stabile Kennung des Laufwerks (unique_id) -> erlaubten HA-Benutzer wählen (D3, D13)
-> Config-Entry anlegen.

Das Token (Access- und Refresh-Token) speichert Home Assistant im Config-Entry (``.storage``) – es gelangt nie in
Code, Logs oder dieses Repo (CLAUDE.md §3). Auch die Antwort von Graph wird nicht geloggt.

Reauth: Läuft der Refresh-Token ab oder wird der Zugriff widerrufen, startet HA den Reauth-Flow; er muss mit
demselben OneDrive abgeschlossen werden (``wrong_account`` sonst); der erlaubte Benutzer bleibt erhalten.

Options-Dialog (M3/M4, D17, D23–D27): Tool-Schalter, Audit-Aufbewahrung, Größenlimits, erlaubter Benutzer,
Upload-Grenze, Zwischenordner, Bestätigungscode (Gültigkeit, Ausnahmen je Tool), Verbindungsdaten.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any, override

import probatio
from aiohttp import ClientError, ClientTimeout
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntry, ConfigEntryState, ConfigFlowResult, OptionsFlow
from homeassistant.const import CONF_ACCESS_TOKEN, CONF_TOKEN
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.config_entry_oauth2_flow import AbstractOAuth2FlowHandler
from homeassistant.helpers.selector import (
    BooleanSelector,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
)

from .client.graph import InvalidPathError, normalize_path
from .connect_info import claude_code_command, connection_url
from .const import (
    AUDIT_RETENTION_MAX_DAYS,
    AUDIT_RETENTION_MIN_DAYS,
    CONF_ALLOWED_USER,
    CONF_AUDIT_RETENTION_DAYS,
    CONF_CONFIRM_TTL_MIN,
    CONF_CREATE_MISSING_FOLDERS,
    CONF_DIRECT_UPLOAD_MAX_MB,
    CONF_ENABLED_TOOLS,
    CONF_KNOWN_TOOLS,
    CONF_MAX_DELETE_PER_DAY,
    CONF_MAX_FILE_MB,
    CONF_MAX_TEXT_MB,
    CONF_MAX_UPLOAD_MB,
    CONF_TOOLS_WITHOUT_CONFIRMATION,
    CONF_UPLOAD_BASE_FOLDERS,
    CONF_UPLOAD_TOKEN_TTL_MIN,
    CONFIRM_TTL_MAX_MIN,
    CONFIRM_TTL_MIN_MIN,
    DEFAULT_AUDIT_RETENTION_DAYS,
    DEFAULT_CONFIRM_TTL_MIN,
    DEFAULT_CREATE_MISSING_FOLDERS,
    DEFAULT_DIRECT_UPLOAD_MAX_MB,
    DEFAULT_MAX_FILE_MB,
    DEFAULT_MAX_TEXT_MB,
    DEFAULT_MAX_UPLOAD_MB,
    DEFAULT_TITLE,
    DOMAIN,
    GRAPH_BASE_URL,
    GRAPH_TIMEOUT_S,
    MAX_DELETE_PER_DAY_LIMIT,
    MAX_FILE_MB,
    MAX_UPLOAD_BASE_FOLDERS,
    MIN_LIMIT_MB,
    OAUTH2_SCOPES,
)
from .limits import delete_limit
from .mcp.registry import CONFIRMABLE_TOOLS, TOOL_NAMES, TOOL_SPECS, enabled_tool_names
from .mcp.tools.common import path_key
from .mcp.tools.direct_upload import base_folders, upload_token_ttl_minutes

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
        """Options-Dialog."""
        return OneDriveMcpOptionsFlow()

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        """Von HA gestartet, wenn der Token-Refresh endgültig scheitert."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Hinweis anzeigen, danach erneuter Microsoft-Login."""
        if user_input is None:
            return self.async_show_form(step_id="reauth_confirm")
        return await self.async_step_user()


def _int_in_range(value: Any, minimum: int, maximum: int) -> int | None:
    """Ganzzahl (auch aus NumberSelector-float) in [minimum, maximum]; sonst None."""
    if isinstance(value, bool) or not isinstance(value, int | float) or value != int(value):
        return None
    number = int(value)
    return number if minimum <= number <= maximum else None


def _upload_folders(value: Any) -> list[str] | None:
    """Basisordner fürs Direkt-Upload (D46): Pfade normalisiert, doppelte (wie OneDrive verglichen) entfernt; leere
    Zeilen übergangen. None bei unbrauchbarer Eingabe oder mehr als ``MAX_UPLOAD_BASE_FOLDERS`` Ordnern."""
    if value is None:
        return []
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        return None
    folders: list[str] = []
    seen: set[str] = set()
    for raw in value:
        if not isinstance(raw, str):
            return None
        if not raw.strip():
            continue
        try:
            folder = normalize_path(raw.strip())
        except InvalidPathError:
            return None
        if path_key(folder) not in seen:
            seen.add(path_key(folder))
            folders.append(folder)
    return folders if len(folders) <= MAX_UPLOAD_BASE_FOLDERS else None


def _options_schema(users: list[tuple[str, str]]) -> probatio.Schema:
    tool_options = [SelectOptionDict(value=spec.name, label=f"{spec.name} ({spec.level.value})") for spec in TOOL_SPECS]
    # Nur Tools mit Vorschau + Code können von der Bestätigung ausgenommen werden (D8).
    confirm_options = [SelectOptionDict(value=name, label=name) for name in CONFIRMABLE_TOOLS]

    def _number(minimum: int, maximum: int, unit: str) -> NumberSelector:
        return NumberSelector(NumberSelectorConfig(min=minimum, max=maximum, step=1, mode=NumberSelectorMode.BOX, unit_of_measurement=unit))

    return probatio.Schema(
        {
            probatio.Required(CONF_ALLOWED_USER): _user_selector(users),
            probatio.Optional(CONF_ENABLED_TOOLS): SelectSelector(
                SelectSelectorConfig(options=tool_options, multiple=True, mode=SelectSelectorMode.LIST)
            ),
            probatio.Required(CONF_AUDIT_RETENTION_DAYS): _number(AUDIT_RETENTION_MIN_DAYS, AUDIT_RETENTION_MAX_DAYS, "d"),
            probatio.Required(CONF_MAX_TEXT_MB): _number(MIN_LIMIT_MB, MAX_FILE_MB, "MB"),
            probatio.Required(CONF_MAX_FILE_MB): _number(MIN_LIMIT_MB, MAX_FILE_MB, "MB"),
            # M4 (D23–D27)
            probatio.Required(CONF_MAX_UPLOAD_MB): _number(MIN_LIMIT_MB, MAX_FILE_MB, "MB"),
            probatio.Required(CONF_CREATE_MISSING_FOLDERS): BooleanSelector(),
            probatio.Required(CONF_CONFIRM_TTL_MIN): _number(CONFIRM_TTL_MIN_MIN, CONFIRM_TTL_MAX_MIN, "min"),
            probatio.Optional(CONF_TOOLS_WITHOUT_CONFIRMATION): SelectSelector(
                SelectSelectorConfig(options=confirm_options, multiple=True, mode=SelectSelectorMode.LIST)
            ),
            # M5 (D32): Elemente je Tag, 0 = ohne Limit.
            probatio.Required(CONF_MAX_DELETE_PER_DAY): NumberSelector(
                NumberSelectorConfig(min=0, max=MAX_DELETE_PER_DAY_LIMIT, step=1, mode=NumberSelectorMode.BOX)
            ),
            # M8 (D46): Direkt-Upload – Basisordner (Standard leer), Gültigkeit des Tokens, größte Datei.
            probatio.Optional(CONF_UPLOAD_BASE_FOLDERS): TextSelector(TextSelectorConfig(multiple=True)),
            probatio.Required(CONF_UPLOAD_TOKEN_TTL_MIN): _number(CONFIRM_TTL_MIN_MIN, CONFIRM_TTL_MAX_MIN, "min"),
            probatio.Required(CONF_DIRECT_UPLOAD_MAX_MB): _number(MIN_LIMIT_MB, MAX_FILE_MB, "MB"),
        }
    )


class OneDriveMcpOptionsFlow(OptionsFlow):
    """Konfigurationsdialog (D17, D20, D21, D23–D27, D32, D46): Tool-Schalter, Aufbewahrung, Größenlimits, erlaubter
    Benutzer, Upload-Grenze, Zwischenordner, Gültigkeit und Ausnahmen des Bestätigungscodes, Tageslimit fürs Löschen,
    Direkt-Upload (Basisordner, Gültigkeit des Tokens, größte Datei).

    Zeigt außerdem Verbindungs-URL und Claude-Code-Befehl. Alle Einstellungen wirken ohne Neuladen: Tools, Limits und
    Aufbewahrung werden je Aufruf gelesen, der erlaubte Benutzer je Anfrage aus den Entry-Daten.
    """

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Formular zeigen bzw. Eingaben prüfen und speichern."""
        entry = self.config_entry
        users = await selectable_users(self.hass)
        errors: dict[str, str] = {}
        if user_input is not None:
            options, errors = self._validate(user_input, {user_id for user_id, _ in users})
            if not errors:
                self._apply_allowed_user(str(user_input[CONF_ALLOWED_USER]))
                return self.async_create_entry(data={**entry.options, **options})

        current = {
            CONF_ALLOWED_USER: entry.data.get(CONF_ALLOWED_USER),
            CONF_ENABLED_TOOLS: sorted(enabled_tool_names(entry.options)),
            CONF_AUDIT_RETENTION_DAYS: entry.options.get(CONF_AUDIT_RETENTION_DAYS, DEFAULT_AUDIT_RETENTION_DAYS),
            CONF_MAX_TEXT_MB: entry.options.get(CONF_MAX_TEXT_MB, DEFAULT_MAX_TEXT_MB),
            CONF_MAX_FILE_MB: entry.options.get(CONF_MAX_FILE_MB, DEFAULT_MAX_FILE_MB),
            CONF_MAX_UPLOAD_MB: entry.options.get(CONF_MAX_UPLOAD_MB, DEFAULT_MAX_UPLOAD_MB),
            CONF_CREATE_MISSING_FOLDERS: entry.options.get(CONF_CREATE_MISSING_FOLDERS, DEFAULT_CREATE_MISSING_FOLDERS),
            CONF_CONFIRM_TTL_MIN: entry.options.get(CONF_CONFIRM_TTL_MIN, DEFAULT_CONFIRM_TTL_MIN),
            CONF_TOOLS_WITHOUT_CONFIRMATION: list(entry.options.get(CONF_TOOLS_WITHOUT_CONFIRMATION, [])),
            CONF_MAX_DELETE_PER_DAY: delete_limit(entry.options),
            CONF_UPLOAD_BASE_FOLDERS: base_folders(entry.options),
            CONF_UPLOAD_TOKEN_TTL_MIN: upload_token_ttl_minutes(entry.options),
            CONF_DIRECT_UPLOAD_MAX_MB: entry.options.get(CONF_DIRECT_UPLOAD_MAX_MB, DEFAULT_DIRECT_UPLOAD_MAX_MB),
        }
        url = connection_url(self.hass, entry.entry_id)
        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(_options_schema(users), {**current, **(user_input or {})}),
            errors=errors,
            description_placeholders={"url": url, "claude_code": claude_code_command(url)},
        )

    @staticmethod
    def _validate(user_input: dict[str, Any], user_ids: set[str]) -> tuple[dict[str, Any], dict[str, str]]:
        """Eingaben prüfen; gibt (zu speichernde Optionen, Fehler je Feld) zurück."""
        errors: dict[str, str] = {}
        if user_input.get(CONF_ALLOWED_USER) not in user_ids:
            errors[CONF_ALLOWED_USER] = "invalid_user"
        chosen = user_input.get(CONF_ENABLED_TOOLS) or []
        if not isinstance(chosen, list) or not set(chosen) <= TOOL_NAMES:
            errors[CONF_ENABLED_TOOLS] = "invalid_tools"
        numbers: dict[str, int] = {}
        for key, minimum, maximum in (
            (CONF_AUDIT_RETENTION_DAYS, AUDIT_RETENTION_MIN_DAYS, AUDIT_RETENTION_MAX_DAYS),
            (CONF_MAX_TEXT_MB, MIN_LIMIT_MB, MAX_FILE_MB),
            (CONF_MAX_FILE_MB, MIN_LIMIT_MB, MAX_FILE_MB),
            (CONF_MAX_UPLOAD_MB, MIN_LIMIT_MB, MAX_FILE_MB),
            (CONF_CONFIRM_TTL_MIN, CONFIRM_TTL_MIN_MIN, CONFIRM_TTL_MAX_MIN),
            (CONF_MAX_DELETE_PER_DAY, 0, MAX_DELETE_PER_DAY_LIMIT),
            (CONF_UPLOAD_TOKEN_TTL_MIN, CONFIRM_TTL_MIN_MIN, CONFIRM_TTL_MAX_MIN),
            (CONF_DIRECT_UPLOAD_MAX_MB, MIN_LIMIT_MB, MAX_FILE_MB),
        ):
            if (number := _int_in_range(user_input.get(key), minimum, maximum)) is None:
                errors[key] = "out_of_range"
            else:
                numbers[key] = number
        skipped = user_input.get(CONF_TOOLS_WITHOUT_CONFIRMATION) or []
        if not isinstance(skipped, list) or not set(skipped) <= set(CONFIRMABLE_TOOLS):
            errors[CONF_TOOLS_WITHOUT_CONFIRMATION] = "invalid_tools"
        folders = _upload_folders(user_input.get(CONF_UPLOAD_BASE_FOLDERS))
        if folders is None:
            errors[CONF_UPLOAD_BASE_FOLDERS] = "invalid_folders"
        create_missing = user_input.get(CONF_CREATE_MISSING_FOLDERS)
        if not isinstance(create_missing, bool):
            errors[CONF_CREATE_MISSING_FOLDERS] = "invalid_value"
        if errors:
            return {}, errors
        options = {
            # Katalogreihenfolge; ab jetzt explizit gespeichert (D10).
            CONF_ENABLED_TOOLS: [spec.name for spec in TOOL_SPECS if spec.name in set(chosen)],
            CONF_KNOWN_TOOLS: [spec.name for spec in TOOL_SPECS],
            CONF_TOOLS_WITHOUT_CONFIRMATION: [name for name in CONFIRMABLE_TOOLS if name in set(skipped)],
            CONF_CREATE_MISSING_FOLDERS: create_missing,
            CONF_UPLOAD_BASE_FOLDERS: folders,
            **numbers,
        }
        return options, {}

    def _apply_allowed_user(self, new_user: str) -> None:
        """Erlaubten Benutzer ändern (Entry-Daten) und den Wechsel im Audit-Log vermerken (D21)."""
        entry = self.config_entry
        previous = entry.data.get(CONF_ALLOWED_USER)
        if new_user == previous:
            return
        self.hass.config_entries.async_update_entry(entry, data={**entry.data, CONF_ALLOWED_USER: new_user})
        _LOGGER.info("Erlaubter Benutzer für %s geändert", entry.title)
        # Nur ein geladener Entry hat ein aktives Audit-Log (bei Setup-Fehler gibt es keinen Endpunkt, der etwas zuließe).
        if entry.state is ConfigEntryState.LOADED:
            entry.runtime_data.audit.audit.record(
                tool="options",
                level="config",
                outcome="allowed_user_changed",
                user=new_user,
                previous_user=previous if isinstance(previous, str) else None,
            )
