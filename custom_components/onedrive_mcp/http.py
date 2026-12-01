"""MCP-Endpunkt (Streamable HTTP, zustandslos, nur POST): ``/api/onedrive_mcp/<entry_id>/mcp`` (aus gmx_mail_mcp).

Reihenfolge je Anfrage: Bearer-Token, geprüft mit HAs eigener Prüfung (``auth.py``; sonst 401, echte Fehlversuche zählen
für HAs IP-Sperre) -> Entry geladen (404) -> der für den Entry gewählte HA-Benutzer (D3, D13; sonst 403) ->
Transportregeln. Ohne Token verrät der Endpunkt also nicht, welche Entries existieren. Tokens werden nur aus dem
Authorization-Header gelesen. GET (Server-Sent Events) und DELETE (Sitzungen) gibt es nicht: 405.

Anfragegröße: HA nimmt standardmäßig höchstens 16 MiB je Anfrage an. Uploads kommen Base64-kodiert (D23); nur für den
erlaubten Benutzer und erst nach der Anmeldung wird die Grenze passend zur Upload-Grenze angehoben (wie gmx_mail_mcp
D65).
"""

from __future__ import annotations

import json
import logging
from http import HTTPStatus
from typing import TYPE_CHECKING, Any, Final
from urllib.parse import urlsplit

from aiohttp import web
from homeassistant.config_entries import ConfigEntryState
from homeassistant.helpers.http import KEY_HASS, HomeAssistantView

from .auth import AuthOutcome, async_unauthorized, authenticate
from .const import CONF_ALLOWED_USER, CONF_MAX_UPLOAD_MB, DEFAULT_MAX_UPLOAD_MB, DOMAIN, MAX_FILE_MB
from .mcp.protocol import REQUEST_USER, SUPPORTED_PROTOCOL_VERSIONS, MessageKind, parse_error

if TYPE_CHECKING:
    from homeassistant.auth.models import User

    from .runtime import OneDriveMcpConfigEntry

_LOGGER = logging.getLogger(__name__)

MCP_URL: Final = "/api/onedrive_mcp/{entry_id}/mcp"
HEADER_PROTOCOL_VERSION: Final = "MCP-Protocol-Version"
CONTENT_TYPE_JSON: Final = "application/json"


HA_MAX_REQUEST_BYTES: Final = 16 * 1024 * 1024  # HAs Standard für jede Anfrage
# Platz für das JSON um die Datei: Pfad, Parameter, Escaping.
REQUEST_OVERHEAD_BYTES: Final = 1024 * 1024


def max_request_bytes(upload_mb: Any) -> int:
    """Größte Anfrage des erlaubten Benutzers: Upload-Grenze als Base64 plus Rest, mindestens HAs Standard."""
    try:
        megabytes: int = min(max(int(upload_mb), 1), MAX_FILE_MB)
    except TypeError, ValueError:
        megabytes = DEFAULT_MAX_UPLOAD_MB
    base64_bytes = -(-megabytes * 1024 * 1024 // 3) * 4
    return max(HA_MAX_REQUEST_BYTES, base64_bytes + REQUEST_OVERHEAD_BYTES)


def endpoint_path(entry_id: str) -> str:
    """Path of the endpoint of one config entry."""
    return MCP_URL.format(entry_id=entry_id)


class McpView(HomeAssistantView):
    """One view for all entries; the entry is part of the path."""

    url = MCP_URL
    name = "api:onedrive_mcp:mcp"
    # Authentifizierung in ``post`` mit HAs Prüfung, siehe auth.py.
    requires_auth = False

    async def post(self, request: web.Request, entry_id: str) -> web.Response:
        """Handle one JSON-RPC message."""
        entry = await _admitted_entry(request, entry_id)
        if isinstance(entry, web.Response):
            return entry
        if (rejection := _check_transport(request)) is not None:
            return rejection
        # Erst nach der Anmeldung: größere Anfragen nur vom erlaubten Benutzer (wie HAs file_upload).
        request._client_max_size = max_request_bytes(entry.options.get(CONF_MAX_UPLOAD_MB, DEFAULT_MAX_UPLOAD_MB))  # noqa: SLF001
        try:
            message = json.loads(await request.read())
        except ValueError:  # JSONDecodeError and UnicodeDecodeError
            outcome = parse_error()
        else:
            # Die View lässt nur den erlaubten Benutzer zu, also ist das die ID des Aufrufers; das Audit-Log speichert sie.
            user_token = REQUEST_USER.set(entry.data[CONF_ALLOWED_USER])
            try:
                outcome = await entry.runtime_data.server.handle_message(message)
            finally:
                REQUEST_USER.reset(user_token)

        match outcome.kind:
            case MessageKind.ACCEPTED:
                return web.Response(status=HTTPStatus.ACCEPTED)
            case MessageKind.INVALID:
                return self.json(outcome.body, HTTPStatus.BAD_REQUEST)
            case MessageKind.REQUEST:
                return self.json(outcome.body)


async def _admitted_entry(request: web.Request, entry_id: str) -> OneDriveMcpConfigEntry | web.Response:
    """Authenticate (401), find the loaded entry (404) and check the allowed user (403)."""
    hass = request.app[KEY_HASS]
    auth = authenticate(hass, request)
    if auth.outcome is not AuthOutcome.OK or auth.user is None:
        return await async_unauthorized(hass, request, auth)

    entry: OneDriveMcpConfigEntry | None = hass.config_entries.async_get_entry(entry_id)
    # runtime_data survives an unload, so the state decides whether the endpoint is live.
    if entry is None or entry.domain != DOMAIN or entry.state is not ConfigEntryState.LOADED:
        return _plain(HTTPStatus.NOT_FOUND, "Unknown endpoint")
    # Je Anfrage aus den Entry-Daten gelesen: ein Wechsel im Options-Flow wirkt sofort (D21).
    if not _user_allowed(auth.user, entry.data.get(CONF_ALLOWED_USER)):
        # Gleiche Antwort für jeden Grund; das Log nennt kein Token.
        _LOGGER.warning("MCP-Anfrage eines nicht erlaubten Benutzers für Entry %s abgewiesen", entry.entry_id)
        return _plain(HTTPStatus.FORBIDDEN, "User not allowed")
    return entry


def _check_transport(request: web.Request) -> web.Response | None:
    """Header rules of the Streamable HTTP transport; None if the request may be processed."""
    if not _origin_allowed(request):
        return _plain(HTTPStatus.FORBIDDEN, "Origin not allowed")
    version = request.headers.get(HEADER_PROTOCOL_VERSION)
    if version is not None and version not in SUPPORTED_PROTOCOL_VERSIONS:
        return _plain(HTTPStatus.BAD_REQUEST, "Unsupported MCP-Protocol-Version")
    if request.content_type != CONTENT_TYPE_JSON:
        return _plain(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, "Content-Type must be application/json")
    if not _accepts_json(request.headers.get("Accept")):
        return _plain(HTTPStatus.NOT_ACCEPTABLE, "Client must accept application/json")
    return None


def _user_allowed(user: User, allowed_user_id: object) -> bool:
    return isinstance(allowed_user_id, str) and user.is_active and not user.system_generated and user.id == allowed_user_id


def _origin_allowed(request: web.Request) -> bool:
    """DNS-rebinding protection required by the MCP transport spec.

    MCP clients (Claude Code, the claude.ai backend) send no Origin. Browsers do; then only the same origin
    as the request itself is accepted.
    """
    origin = request.headers.get("Origin")
    if origin is None:
        return True
    parts = urlsplit(origin)
    return parts.scheme == request.scheme and parts.netloc == request.host


def _accepts_json(accept: str | None) -> bool:
    if accept is None:
        return True
    media = {part.split(";", 1)[0].strip().lower() for part in accept.split(",")}
    return bool(media & {CONTENT_TYPE_JSON, "application/*", "*/*"})


def _plain(status: HTTPStatus, text: str) -> web.Response:
    return web.Response(status=status, text=text)
