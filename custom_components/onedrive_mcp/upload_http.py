"""Upload-Endpunkt für den Direkt-Upload (M8, D46, D48): ``POST /api/onedrive_mcp/<entry_id>/upload``.

Die Arbeitsumgebung von claude.ai hat kein HA-Token; der Endpunkt prüft deshalb nicht HAs Anmeldung, sondern allein das
Einmal-Token aus ``onedrive_upload_local_file`` (Header ``X-Upload-Token``, nie in der URL).

Ablauf je Anfrage:

1. Entry unbekannt oder nicht geladen, Tool ausgeschaltet (offene Tokens werden dann verworfen) oder **kein Token offen**
   -> der Endpunkt gilt als aus: ``404`` wie ein unbekannter Pfad, nichts wird gezählt (D46).
2. Token fehlt oder passt nicht -> ``404`` (dieselbe Antwort), aber als Fehlversuch für HAs IP-Sperre gezählt
   (``process_wrong_login``, Wahl des Nutzers) und im Audit-Log vermerkt.
3. Gültiges Token: Dateiname (Header ``X-Upload-Filename``, prozentkodiertes UTF-8) und angekündigte Größe prüfen. Fehler
   hier verbrauchen das Token nicht (Antwort als JSON mit ``error``).
4. Token verbrauchen, Body gestreamt lesen (nie mehr als die Grenze; HAs 16-MiB-Grenze gilt nur für ``request.read``),
   Art an den Bytes prüfen (muss zur Endung passen und in den Optionen erlaubt sein, D51: ``file_types.py``), nur im
   Arbeitsspeicher, sofort zu OneDrive: in den Ordner aus dem Token **über dessen Element-ID**, bei vergebenem Namen
   vergibt OneDrive einen freien (``conflictBehavior=rename``).
5. Antwort ``201`` mit dem tatsächlichen Pfad; Audit-Eintrag ``tool="upload_endpoint"`` ohne Inhalt und ohne Token.

Geloggt werden nie Token, Dateiname oder Inhalt.
"""

from __future__ import annotations

import asyncio
import logging
from http import HTTPStatus
from typing import TYPE_CHECKING, Any, Final
from urllib.parse import unquote

from aiohttp import web
from homeassistant.components.http.ban import process_wrong_login
from homeassistant.config_entries import ConfigEntryState
from homeassistant.helpers.http import KEY_HASS, HomeAssistantView

from .client.graph import (
    GraphError,
    InvalidPathError,
    child_content_url,
    child_upload_session_url,
    normalize_path,
)
from .const import (
    DOMAIN,
    HEADER_UPLOAD_FILENAME,
    HEADER_UPLOAD_TOKEN,
    SIMPLE_UPLOAD_MAX_BYTES,
    TOOL_CALL_TIMEOUT_S,
    UPLOAD_CHUNK_BYTES,
    Permission,
)
from .direct_upload import PendingUpload
from .file_types import MACROS_NOT_ALLOWED, allowed_extensions, allowed_groups, check_content, extension_kind, kind_group
from .mcp.registry import enabled_tool_names
from .mcp.tools.common import MAX_NEW_NAME_CHARS, item_path, item_summary, join_path
from .mcp.tools.direct_upload import NAME as TOOL_NAME
from .mcp.tools.direct_upload import direct_upload_max_bytes

if TYPE_CHECKING:
    from .runtime import OneDriveMcpConfigEntry

_LOGGER = logging.getLogger(__name__)

UPLOAD_URL: Final = "/api/onedrive_mcp/{entry_id}/upload"
AUDIT_TOOL: Final = "upload_endpoint"
READ_CHUNK_BYTES: Final = 64 * 1024
# Header-Wert für den Namen: höchstens so lang (prozentkodiert bis zu 9 Zeichen je Zeichen).
MAX_FILENAME_HEADER_CHARS: Final = 4096
# Wie aiohttp für unbekannte Pfade: Ohne gültiges Token ist nicht zu erkennen, dass es den Endpunkt gibt.
NOT_FOUND_TEXT: Final = "404: Not Found"


def upload_path(entry_id: str) -> str:
    """Path of the upload endpoint of one config entry."""
    return UPLOAD_URL.format(entry_id=entry_id)


class UploadError(Exception):
    """Abgelehnter Upload nach gültigem Token: HTTP-Status, kurzer Code (Audit-Log), Meldung (für Claude).

    ``name``: bereits geprüfter Dateiname, falls bekannt (für den Pfad im Audit-Log, D53).
    """

    def __init__(self, status: HTTPStatus, code: str, message: str, *, name: str | None = None) -> None:
        """Fehler mit Status, Code, Meldung und optional dem geprüften Namen."""
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.name = name


def parse_filename(raw: str | None, groups: tuple[str, ...]) -> tuple[str, str]:
    """Dateiname aus dem Header prüfen; gibt (Name, erwartete Art) zurück oder wirft :class:`UploadError`.

    ``groups``: eingeschaltete Gruppen von Dateiarten (D51); eine bekannte, aber abgeschaltete Art ist nicht erlaubt.
    """
    if raw is None or not raw.strip():
        raise UploadError(HTTPStatus.BAD_REQUEST, "filename_missing", f"Header {HEADER_UPLOAD_FILENAME} with the file name is missing")
    if len(raw) > MAX_FILENAME_HEADER_CHARS:
        raise UploadError(HTTPStatus.BAD_REQUEST, "invalid_filename", "The file name is too long")
    try:
        name = unquote(raw.strip(), errors="strict")
    except UnicodeDecodeError as err:
        raise UploadError(HTTPStatus.BAD_REQUEST, "invalid_filename", "The file name is not valid percent-encoded UTF-8") from err
    name = name.strip()
    if not name or "/" in name or len(name) > MAX_NEW_NAME_CHARS:
        raise UploadError(
            HTTPStatus.BAD_REQUEST, "invalid_filename", f"The file name must be a single name (1-{MAX_NEW_NAME_CHARS} characters, no '/')"
        )
    try:
        normalize_path("/" + name)
    except InvalidPathError as err:
        raise UploadError(HTTPStatus.BAD_REQUEST, "invalid_filename", f"Invalid file name: {err}") from err
    expected = extension_kind(name)
    if expected is None or kind_group(expected) not in groups:
        raise UploadError(
            HTTPStatus.UNSUPPORTED_MEDIA_TYPE,
            "type_not_allowed",
            "Only these file extensions are allowed: " + ", ".join(allowed_extensions(groups)) + " (the content must match the extension)",
            name=name,
        )
    return name, expected


class DirectUploadView(HomeAssistantView):
    """Nimmt genau eine Datei je Upload-Token an und lädt sie sofort zu OneDrive hoch."""

    url = UPLOAD_URL
    name = "api:onedrive_mcp:upload"
    # Kein HA-Token in der Arbeitsumgebung; geschützt allein durch das Einmal-Token (D46).
    requires_auth = False

    async def post(self, request: web.Request, entry_id: str) -> web.Response:  # noqa: PLR0911 - one return per step reads best
        """Einen Upload annehmen (Ablauf siehe Moduldoku)."""
        hass = request.app[KEY_HASS]
        entry: OneDriveMcpConfigEntry | None = hass.config_entries.async_get_entry(entry_id)
        if entry is None or entry.domain != DOMAIN or entry.state is not ConfigEntryState.LOADED:
            return _not_found()
        runtime = entry.runtime_data
        if TOOL_NAME not in enabled_tool_names(entry.options):
            runtime.uploads.clear()
        if not runtime.uploads.active():
            return _not_found()

        token = request.headers.get(HEADER_UPLOAD_TOKEN)
        pending = runtime.uploads.peek(token)
        if token is None or pending is None:
            # Endpunkt ist aktiv, aber kein passendes Token: Fehlversuch (IP-Sperre), ohne Details nach außen.
            _LOGGER.warning("Direkt-Upload mit fehlendem oder ungültigem Token abgewiesen")
            _audit(entry, outcome="rejected", error="invalid_upload_token")
            await process_wrong_login(request)
            return _not_found()

        try:
            name, expected = parse_filename(request.headers.get(HEADER_UPLOAD_FILENAME), allowed_groups(entry.options))
            max_bytes = direct_upload_max_bytes(entry.options)
            if request.content_length is not None and request.content_length > max_bytes:
                raise UploadError(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "too_large", _too_large_text(max_bytes), name=name)
        except UploadError as err:
            # Token bleibt gültig: Name oder Größe lassen sich korrigieren. Pfad mit Namen nur, wenn der Name gültig ist.
            path = join_path(pending.destination, err.name) if err.name is not None else None
            _audit(entry, pending, outcome="error", error=err.code, path=path)
            return _error(err)

        if runtime.uploads.consume(token) is None:  # gleichzeitig eingelöst oder eben abgelaufen
            return _not_found()
        try:
            data = await _read_limited(request, max_bytes)
            # ZIP-Verzeichnis und Text prüfen kostet bei großen Dateien Rechenzeit: nicht in der Ereignisschleife.
            if (problem := await hass.async_add_executor_job(check_content, expected, data)) is not None:
                raise UploadError(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, problem, _content_text(problem, expected, name))
            async with asyncio.timeout(TOOL_CALL_TIMEOUT_S):
                item = await _upload(runtime.graph, pending.folder_id, name, data)
        except UploadError as err:
            _audit(entry, pending, outcome="error", error=err.code, path=join_path(pending.destination, name))
            return _error(err)
        except GraphError as err:
            _audit(entry, pending, outcome="error", error=err.code, path=join_path(pending.destination, name))
            return _error(UploadError(HTTPStatus.BAD_GATEWAY, err.code, err.message))
        except TimeoutError:
            _audit(entry, pending, outcome="error", error="timeout", path=join_path(pending.destination, name))
            return _error(UploadError(HTTPStatus.GATEWAY_TIMEOUT, "timeout", "Uploading to OneDrive took too long"))

        summary = item_summary(item) or {}
        actual_name = str(summary.get("name") or name)
        path = item_path(item, actual_name) or join_path(pending.destination, actual_name)
        renamed = actual_name != name
        _audit(entry, pending, outcome="ok", path=path, detail="renamed_by_onedrive" if renamed else None, size=len(data))
        body = {"ok": True, "path": path, "name": actual_name, "requested_name": name, "renamed": renamed, **_public(summary)}
        return web.json_response(body, status=HTTPStatus.CREATED)


async def _upload(graph: Any, folder_id: str, name: str, data: bytes) -> dict[str, Any]:
    """In den Ordner mit ``folder_id`` hochladen; bei vergebenem Namen vergibt OneDrive einen freien (D46)."""
    if len(data) <= SIMPLE_UPLOAD_MAX_BYTES:
        url = child_content_url(folder_id, name)
        if url is None:
            raise GraphError("invalid_response", "The target folder has no usable id")
        result: dict[str, Any] = await graph.put_content(url, data, {"@microsoft.graph.conflictBehavior": "rename"})
        return result
    session = child_upload_session_url(folder_id, name)
    if session is None:
        raise GraphError("invalid_response", "The target folder has no usable id")
    large: dict[str, Any] = await graph.upload_large(session, data, conflict="rename", chunk_size=UPLOAD_CHUNK_BYTES)
    return large


async def _read_limited(request: web.Request, max_bytes: int) -> bytes:
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.content.iter_chunked(READ_CHUNK_BYTES):
        total += len(chunk)
        if total > max_bytes:
            raise UploadError(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "too_large", _too_large_text(max_bytes))
        chunks.append(chunk)
    if total == 0:
        raise UploadError(HTTPStatus.BAD_REQUEST, "empty", "The request body is empty; send the raw file bytes")
    return b"".join(chunks)


def _public(summary: dict[str, Any]) -> dict[str, Any]:
    return {key: summary[key] for key in ("size", "id", "modified") if key in summary}


def _content_text(problem: str, kind: str, name: str) -> str:
    if problem == MACROS_NOT_ALLOWED:
        return f"{name!r} contains macros or ActiveX controls; such files are not accepted (save it without macros)"
    return f"The content is not a {kind} file as the name {name!r} says"


def _too_large_text(max_bytes: int) -> str:
    return f"The file is larger than the direct upload limit ({max_bytes // (1024 * 1024)} MB)"


def _audit(
    entry: OneDriveMcpConfigEntry,
    pending: PendingUpload | None = None,
    *,
    outcome: str,
    error: str | None = None,
    path: str | None = None,
    detail: str | None = None,
    size: int | None = None,
) -> None:
    """Eintrag ohne Inhalt, Token oder Dateinamen-Header (der Pfad steht erst nach der Prüfung fest)."""
    try:
        entry.runtime_data.audit.audit.record(
            tool=AUDIT_TOOL,
            level=Permission.ORGANIZE.value,
            outcome=outcome,
            path=path if path is not None else (pending.destination if pending is not None else None),
            count=1 if outcome == "ok" else None,
            user=pending.user if pending is not None else None,
            error=error,
            detail=detail,
            size=size,
        )
    except Exception:
        _LOGGER.exception("Audit-Eintrag für den Direkt-Upload konnte nicht geschrieben werden")


def _not_found() -> web.Response:
    return web.Response(status=HTTPStatus.NOT_FOUND, text=NOT_FOUND_TEXT)


def _error(err: UploadError) -> web.Response:
    return web.json_response({"ok": False, "error": err.code, "message": err.message}, status=err.status)
