"""Graph-Client: GET-Anfragen an Microsoft Graph über die OAuth2-Sitzung des Config-Entries.

Sicherheit:
* Anfragen gehen ausschließlich an ``GRAPH_BASE_URL`` – auch ``@odata.nextLink`` aus einer Antwort wird vorher geprüft,
  damit das Access-Token nie an einen anderen Host gelangt.
* Geloggt werden nur HTTP-Status, Graph-Fehlercode und Fehlerklasse – nie Token, Pfade oder Antwortinhalte.
* Fehlermeldungen an Claude sind eigene, feste Texte; Texte aus Graph-Antworten werden nicht weitergereicht.

Fehlerbehandlung:
* 401: Das Access-Token wird einmal als abgelaufen markiert und erneuert, dann wird die Anfrage wiederholt. Scheitert
  auch das, wird der Reauth-Flow gestartet (``on_auth_failed``).
* 429 und 503 (Drosselung, D16): ``Retry-After`` wird beachtet, aber nur bis ``GRAPH_MAX_RETRY_AFTER_S``; verlangt
  Microsoft länger, gibt es sofort einen Fehler mit der Wartezeit. Höchstens ``GRAPH_MAX_ATTEMPTS`` Versuche.
* Fehler beim Token-Refresh: endgültig abgelehnt -> HA startet Reauth selbst; sonst Verbindungsfehler.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
import unicodedata
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from http import HTTPStatus
from ipaddress import ip_address
from typing import Any, Final
from urllib.parse import quote

from aiohttp import ClientError, ClientResponse, ClientTimeout
from homeassistant.exceptions import OAuth2TokenRequestBaseError, OAuth2TokenRequestReauthError
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.config_entry_oauth2_flow import OAuth2Session
from yarl import URL

from ..const import (
    DOWNLOAD_TIMEOUT_S,
    GRAPH_BASE_URL,
    GRAPH_DEFAULT_RETRY_AFTER_S,
    GRAPH_MAX_ATTEMPTS,
    GRAPH_MAX_RETRY_AFTER_S,
    GRAPH_TIMEOUT_S,
    UPLOAD_CHUNK_TIMEOUT_S,
)

_LOGGER = logging.getLogger(__name__)

# Längster Pfad, den OneDrive zulässt (Zeichen).
MAX_PATH_CHARS: Final = 400
# In OneDrive-Namen nicht erlaubte Zeichen; ':' würde außerdem die Graph-Pfadadressierung (root:/…:) brechen.
FORBIDDEN_PATH_CHARS: Final = frozenset('"*:<>?\\|')
# Konfliktverhalten beim Hochladen (Graph ``@microsoft.graph.conflictBehavior``).
CONFLICT_BEHAVIORS: Final = frozenset({"fail", "replace", "rename"})
_RETRYABLE: Final = frozenset({HTTPStatus.TOO_MANY_REQUESTS, HTTPStatus.SERVICE_UNAVAILABLE})
_REDIRECTS: Final = frozenset({301, 302, 303, 307, 308})
# Feste Meldungen je HTTP-Status (Code fürs Audit-Log, Text für Claude); Texte aus Graph werden nie weitergegeben.
_ERRORS: Final[dict[int, tuple[str, str]]] = {
    HTTPStatus.NOT_FOUND: ("not_found", "Not found in OneDrive"),
    HTTPStatus.FORBIDDEN: ("forbidden", "OneDrive denied access to this item"),
    HTTPStatus.CONFLICT: ("conflict", "An item with this name already exists in the target folder"),
    HTTPStatus.INSUFFICIENT_STORAGE: ("insufficient_storage", "OneDrive has not enough free space"),
    HTTPStatus.REQUEST_ENTITY_TOO_LARGE: ("too_large", "OneDrive rejected the file as too large"),
    # If-Match (eTag) passt nicht mehr: Das Element wurde seit dem Lesen geändert (M5, D30).
    HTTPStatus.PRECONDITION_FAILED: ("changed", "The item was changed in OneDrive in the meantime; nothing was done"),
    HTTPStatus.LOCKED: ("locked", "The item is locked in OneDrive (for example open for editing)"),
}

type Sleep = Callable[[float], Awaitable[None]]


class GraphError(Exception):
    """Graph-Anfrage gescheitert. ``code`` ist kurz und inhaltsfrei (Audit-Log), ``message`` ist für Claude."""

    def __init__(self, code: str, message: str, *, status: int | None = None) -> None:
        """Fehler mit kurzem Code und Meldung."""
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


class InvalidPathError(ValueError):
    """Pfad ungültig; die Meldung ist für Claude bestimmt."""


def normalize_path(path: str) -> str:
    """Pfad prüfen und in die Form ``/a/b`` bringen (Wurzel: ``/``).

    Leere Segmente (``a//b``, führende/abschließende ``/``) werden entfernt. Abgelehnt werden ``.``/``..``,
    Steuerzeichen, in OneDrive verbotene Zeichen und zu lange Pfade.
    """
    if len(path) > MAX_PATH_CHARS:
        raise InvalidPathError(f"path is longer than {MAX_PATH_CHARS} characters")
    segments = [segment for segment in path.split("/") if segment]
    for segment in segments:
        if segment in {".", ".."}:
            raise InvalidPathError("path must not contain '.' or '..' segments")
        if any(char in FORBIDDEN_PATH_CHARS for char in segment):
            raise InvalidPathError('path contains a character OneDrive does not allow (" * : < > ? \\ |)')
        if any(unicodedata.category(char) == "Cc" for char in segment):
            raise InvalidPathError("path must not contain control characters")
    return "/" + "/".join(segments)


def _item_address(path: str) -> str:
    """Graph-Adresse eines Elements (ohne Basis-URL); ``path`` muss aus :func:`normalize_path` stammen."""
    if path == "/":
        return "/me/drive/root"
    encoded = "/".join(quote(segment, safe="") for segment in path.strip("/").split("/"))
    return f"/me/drive/root:/{encoded}:"


def _url(address: str) -> URL:
    return URL(f"{GRAPH_BASE_URL}{address}", encoded=True)


def children_url(path: str) -> URL:
    """URL der Kinder eines Ordners."""
    return _url(f"{_item_address(path)}/children")


def item_url(path: str) -> URL:
    """URL der Metadaten eines Elements (bei Pfaden ohne abschließenden Doppelpunkt, wie Graph es erwartet)."""
    return _url(_item_address(path).removesuffix(":"))


def content_url(path: str) -> URL:
    """URL des Inhalts einer Datei."""
    return _url(f"{_item_address(path)}/content")


# Element-IDs persönlicher Laufwerke, z. B. ``ED948E2F00891E58!102`` oder ``ED948E2F00891E58!s4441a…``.
_ITEM_ID_RE: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9!._-]{0,199}")


def content_upload_url(path: str) -> URL:
    """URL für den einfachen Upload an ``path`` (``…:/content``)."""
    return content_url(path)


def upload_session_url(path: str) -> URL:
    """URL zum Anlegen einer Upload-Session für ``path``."""
    return _url(f"{_item_address(path)}/createUploadSession")


def drive_root_url() -> URL:
    """URL der Laufwerkswurzel."""
    return _url("/me/drive/root")


def item_by_id_url(item_id: str) -> URL | None:
    """URL der Metadaten über die Element-ID; None, wenn die ID nicht dem erwarteten Format entspricht."""
    if not _ITEM_ID_RE.fullmatch(item_id):
        return None
    return _url(f"/me/drive/items/{quote(item_id, safe='!')}")


def children_by_id_url(item_id: str) -> URL | None:
    """Inhalt eines Ordners über seine ID (M5); None, wenn die ID nicht dem erwarteten Format entspricht."""
    if not _ITEM_ID_RE.fullmatch(item_id):
        return None
    return _url(f"/me/drive/items/{quote(item_id, safe='!')}/children")


def item_restore_url(item_id: str) -> URL | None:
    """Wiederherstellen aus dem Papierkorb (M7, ``POST …/restore``, laut Microsoft nur OneDrive Personal); None, wenn
    die ID nicht dem erwarteten Format entspricht."""
    if not _ITEM_ID_RE.fullmatch(item_id):
        return None
    return _url(f"/me/drive/items/{quote(item_id, safe='!')}/restore")


def child_content_url(parent_id: str, name: str) -> URL | None:
    """Einfacher Upload einer Datei ``name`` in den Ordner mit der ID ``parent_id`` (M8, D48); None bei unbrauchbarer ID.

    ``name`` muss ein einzelner, geprüfter Name sein (kein ``/``)."""
    if not _ITEM_ID_RE.fullmatch(parent_id) or not name or "/" in name:
        return None
    return _url(f"/me/drive/items/{quote(parent_id, safe='!')}:/{quote(name, safe='')}:/content")


def child_upload_session_url(parent_id: str, name: str) -> URL | None:
    """Upload-Session für ``name`` im Ordner mit der ID ``parent_id`` (M8, D48); None bei unbrauchbarer ID."""
    if not _ITEM_ID_RE.fullmatch(parent_id) or not name or "/" in name:
        return None
    return _url(f"/me/drive/items/{quote(parent_id, safe='!')}:/{quote(name, safe='')}:/createUploadSession")


def item_content_url(item_id: str) -> URL | None:
    """URL des Inhalts über die Element-ID (D18a); None, wenn die ID nicht dem erwarteten Format entspricht."""
    if not _ITEM_ID_RE.fullmatch(item_id):
        return None
    return _url(f"/me/drive/items/{quote(item_id, safe='!')}/content")


def describe_request(url: URL) -> str:
    """Art einer Graph-Anfrage fürs Log, ohne Pfad, Element-ID, Suchbegriff oder Query-Parameter.

    Beispiele: ``/me/drive/root:<path>:/content``, ``/me/drive/items/<id>/content``, ``/me/drive/root/search(<query>)``.
    """
    path = url.raw_path.removeprefix(URL(GRAPH_BASE_URL).raw_path)
    path = re.sub(r"root:/[^:]*(:|$)", lambda m: "root:<path>" + m.group(1), path)
    # Datei in einem Ordner über dessen ID (M8): ``/items/<id>:/<name>:/content``
    path = re.sub(r"/items/[^/:]+:/[^:]*(:|$)", lambda m: "/items/<id>:<path>" + m.group(1), path)
    path = re.sub(r"/items/[^/:]+", "/items/<id>", path)
    return re.sub(r"search\(q=[^)]*\)", "search(<query>)", path)


def search_url(path: str, query: str) -> URL:
    """URL der Suche ab ``path`` (``/`` = ganzes Laufwerk). Einfache Anführungszeichen werden für OData verdoppelt."""
    escaped = quote(query.replace("'", "''"), safe="")
    return _url(f"{_item_address(path)}/search(q='{escaped}')")


def is_graph_url(url: URL) -> bool:
    """Nur https://graph.microsoft.com/v1.0/… ist erlaubt."""
    base = URL(GRAPH_BASE_URL)
    return (
        url.scheme == base.scheme
        and url.host == base.host
        and url.explicit_port is None
        and url.user is None
        and url.raw_path.startswith(base.raw_path + "/")
    )


def parse_retry_after(value: str | None, *, now: float | None = None) -> float | None:
    """``Retry-After`` in Sekunden (Zahl oder HTTP-Datum); None, wenn fehlend oder unlesbar."""
    if value is None:
        return None
    value = value.strip()
    if value.isdigit():
        return float(value)
    try:
        moment = parsedate_to_datetime(value)
    except TypeError, ValueError, IndexError:
        return None
    if moment.tzinfo is None:
        return None
    return max(0.0, moment.timestamp() - (time.time() if now is None else now))


@dataclass(slots=True)
class _Answer:
    """Eine Graph-Antwort: Status, JSON (Fehler/Erfolg), Rohdaten (Inhalt), Retry-After, Location (Weiterleitung)."""

    status: int
    body: Any = None
    data: bytes | None = None
    retry_after: float | None = None
    location: str | None = None


class GraphClient:
    """Zugriffe auf Graph: JSON lesen und schreiben, Dateiinhalte laden und hochladen."""

    def __init__(
        self,
        session: OAuth2Session,
        *,
        on_auth_failed: Callable[[], None],
        sleep: Sleep = asyncio.sleep,
    ) -> None:
        """``on_auth_failed`` startet den Reauth-Flow; ``sleep`` ist für Tests austauschbar."""
        self._session = session
        self._on_auth_failed = on_auth_failed
        self._sleep = sleep

    async def get_json(self, url: URL, params: Mapping[str, str] | None = None) -> dict[str, Any]:
        """GET mit Token-Erneuerung, Drosselungs-Wiederholung und Fehlerabbildung."""
        answer = await self._execute("GET", url, params, max_bytes=None)
        if not isinstance(answer.body, dict):
            raise GraphError("invalid_response", "Microsoft Graph returned an unexpected response", status=answer.status)
        return answer.body

    async def send_json(self, method: str, url: URL, body: Mapping[str, Any], params: Mapping[str, str] | None = None) -> dict[str, Any]:
        """POST/PATCH mit JSON-Body (M4); Antwort als dict (leer bei 204)."""
        answer = await self._execute(method, url, params, json_body=dict(body))
        if answer.status == HTTPStatus.NO_CONTENT:
            return {}
        if not isinstance(answer.body, dict):
            raise GraphError("invalid_response", "Microsoft Graph returned an unexpected response", status=answer.status)
        return answer.body

    async def delete(self, url: URL, *, if_match: str) -> None:
        """DELETE eines Elements (M5, D30): legt es in den OneDrive-Papierkorb.

        ``If-Match`` mit dem eTag aus dem Plan: Hat sich das Element seither geändert, antwortet Graph 412 und löscht
        nichts (``GraphError("changed")``).
        """
        # Erfolg ist laut Doku 204; ``_execute`` gibt nur 2xx zurück, jede davon heißt: gelöscht.
        await self._execute("DELETE", url, None, headers={"If-Match": if_match})

    async def put_content(self, url: URL, data: bytes, params: Mapping[str, str] | None = None) -> dict[str, Any]:
        """Einfacher Upload (bis 4 MB, D23): Bytes per PUT an ``…/content``; Antwort: das DriveItem."""
        answer = await self._execute("PUT", url, params, data=data, headers={"Content-Type": "application/octet-stream"})
        if not isinstance(answer.body, dict):
            raise GraphError("invalid_response", "Microsoft Graph returned an unexpected response", status=answer.status)
        return answer.body

    async def upload_large(self, session_url: URL, data: bytes, *, conflict: str, chunk_size: int) -> dict[str, Any]:
        """Upload über eine Upload-Session (über 4 MB, D23); Antwort: das DriveItem.

        Die Session-URL von Graph ist vorab signiert: Die Teilstücke gehen ohne Authorization-Header dorthin (wie von
        Microsoft vorgeschrieben), nur über HTTPS und nicht an IP-Adressen. Scheitert ein Teilstück, wird die Session
        verworfen. ``conflict``: ``fail``, ``replace`` (D24) oder ``rename`` (Direkt-Upload, D46).
        """
        if conflict not in CONFLICT_BEHAVIORS:
            raise ValueError(f"unknown conflict behavior {conflict!r}")
        created = await self.send_json("POST", session_url, {"item": {"@microsoft.graph.conflictBehavior": conflict}})
        upload_url = created.get("uploadUrl")
        try:
            target = URL(upload_url) if isinstance(upload_url, str) else None
        except ValueError:
            target = None
        if target is None or not is_safe_download_url(target):
            _LOGGER.warning("Upload-Adresse von Microsoft Graph abgelehnt (kein HTTPS oder unzulässiger Host)")
            raise GraphError("invalid_response", "Microsoft Graph returned an invalid upload link")
        http = async_get_clientsession(self._session.hass)
        total = len(data)
        try:
            for start in range(0, total, chunk_size):
                chunk = data[start : start + chunk_size]
                end = start + len(chunk) - 1
                headers = {"Content-Range": f"bytes {start}-{end}/{total}", "Content-Length": str(len(chunk))}
                async with http.put(target, data=chunk, headers=headers, timeout=ClientTimeout(total=UPLOAD_CHUNK_TIMEOUT_S)) as resp:
                    body = await _json_or_none(resp)
                    if resp.status == HTTPStatus.ACCEPTED and end < total - 1:
                        continue
                    if resp.status in (HTTPStatus.OK, HTTPStatus.CREATED) and isinstance(body, dict):
                        return body
                    # Vorab signierte Adresse ohne Token: kein Reauth, nur feste Meldung.
                    _LOGGER.warning("Upload-Session antwortete mit HTTP %s (%s)", resp.status, _graph_error_code(body) or "ohne Fehlercode")
                    known = _ERRORS.get(
                        resp.status, ("server_error" if resp.status >= 500 else "bad_request", "OneDrive rejected the upload")
                    )
                    raise GraphError(known[0], known[1], status=resp.status)
        except (ClientError, TimeoutError) as err:
            _LOGGER.warning("Upload-Session nicht erreichbar: %s", type(err).__name__)
            await self._cancel_upload(target)
            raise GraphError("connection", "Could not upload the file to OneDrive") from err
        except GraphError:
            await self._cancel_upload(target)
            raise
        await self._cancel_upload(target)
        raise GraphError("invalid_response", "Microsoft Graph did not confirm the upload")

    async def _cancel_upload(self, target: URL) -> None:
        """Upload-Session verwerfen (best effort; sie verfällt sonst von selbst)."""
        try:
            async with async_get_clientsession(self._session.hass).delete(target, timeout=ClientTimeout(total=GRAPH_TIMEOUT_S)):
                pass
        except ClientError, TimeoutError:
            _LOGGER.debug("Upload-Session konnte nicht verworfen werden")

    async def get_content(self, url: URL, max_bytes: int) -> bytes:
        """Dateiinhalt laden, höchstens ``max_bytes`` (sonst ``GraphError("too_large")``).

        Graph antwortet auf ``…/content`` mit einer Weiterleitung auf eine vorab signierte Download-URL. Diese wird
        ohne Authorization-Header abgerufen – das Graph-Token verlässt Graph also nie –, nur über HTTPS und nicht an
        IP-Adressen oder ``localhost``.
        """
        answer = await self._execute("GET", url, None, max_bytes=max_bytes)
        if answer.data is not None:
            return answer.data
        if answer.location is None:
            raise GraphError("invalid_response", "Microsoft Graph returned an unexpected response", status=answer.status)
        return await self._download(answer.location, max_bytes)

    async def _execute(
        self,
        method: str,
        url: URL,
        params: Mapping[str, str] | None,
        *,
        max_bytes: int | None = None,
        json_body: dict[str, Any] | None = None,
        data: bytes | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> _Answer:
        """Gemeinsame Schleife: Token erneuern bei 401 (einmal), Drosselung abwarten (D16), Fehler abbilden.

        Wiederholt werden nur Antworten, bei denen Graph die Anfrage nicht ausgeführt hat (401, 429, 503) – also auch
        bei Schreibanfragen ohne Gefahr doppelter Ausführung.
        """
        if not is_graph_url(url):
            # Schützt das Token: nichts außer Graph wird angefragt (z. B. manipulierter nextLink).
            raise GraphError("invalid_response", "Microsoft Graph returned a link to an unexpected host")
        token_refreshed = False
        attempt = 0
        while True:
            attempt += 1
            answer = await self._request(method, url, params, max_bytes=max_bytes, json_body=json_body, data=data, headers=headers)
            if HTTPStatus.OK <= answer.status < HTTPStatus.MULTIPLE_CHOICES or (max_bytes is not None and answer.location is not None):
                return answer
            if answer.status == HTTPStatus.UNAUTHORIZED and not token_refreshed:
                # Token vielleicht widerrufen, obwohl nicht abgelaufen: einmal erneuern und wiederholen.
                token_refreshed = True
                self._expire_token()
                continue
            if answer.status in _RETRYABLE:
                wait = GRAPH_DEFAULT_RETRY_AFTER_S if answer.retry_after is None else answer.retry_after
                if wait > GRAPH_MAX_RETRY_AFTER_S or attempt >= GRAPH_MAX_ATTEMPTS:
                    _LOGGER.warning(
                        "Microsoft Graph drosselt %s (HTTP %s), Versuch %s; Abbruch", describe_request(url), answer.status, attempt
                    )
                    raise GraphError(
                        "throttled",
                        f"OneDrive is throttling requests; try again in about {max(1, round(wait))} seconds",
                        status=answer.status,
                    )
                _LOGGER.debug("Microsoft Graph drosselt (HTTP %s), warte %.1f s", answer.status, wait)
                await self._sleep(wait)
                continue
            raise self._error_for(answer.status, answer.body, url)

    async def _request(
        self,
        method: str,
        url: URL,
        params: Mapping[str, str] | None,
        *,
        max_bytes: int | None,
        json_body: dict[str, Any] | None,
        data: bytes | None,
        headers: Mapping[str, str] | None,
    ) -> _Answer:
        """Eine Anfrage. Mit ``max_bytes`` (Inhalt): keine automatische Weiterleitung, Body begrenzt gelesen."""
        try:
            await self._session.async_ensure_token_valid()
        except OAuth2TokenRequestReauthError as err:
            # Die Sitzung hat den Reauth-Flow bereits gestartet.
            raise GraphError("unauthorized", "OneDrive access was revoked or has expired; sign in again in Home Assistant") from err
        except OAuth2TokenRequestBaseError as err:
            _LOGGER.warning("Token-Erneuerung für Microsoft Graph gescheitert: %s", type(err).__name__)
            raise GraphError("connection", "Could not reach Microsoft to renew the access token") from err
        try:
            extra: dict[str, Any] = {}
            if json_body is not None:
                extra["json"] = json_body
            if data is not None:
                extra["data"] = data
            if headers:
                extra["headers"] = dict(headers)
            response = await self._session.async_request(
                method,
                str(url),
                params=dict(params) if params else None,
                timeout=ClientTimeout(total=UPLOAD_CHUNK_TIMEOUT_S if data is not None else GRAPH_TIMEOUT_S),
                # Beim Inhalt die Weiterleitung selbst behandeln, damit das Token nicht mitgeschickt wird.
                allow_redirects=max_bytes is None,
                **extra,
            )
            async with response:
                answer = _Answer(status=response.status, retry_after=parse_retry_after(response.headers.get("Retry-After")))
                if max_bytes is not None and response.status == HTTPStatus.OK:
                    answer.data = await _read_limited(response, max_bytes)
                elif max_bytes is not None and response.status in _REDIRECTS:
                    answer.location = response.headers.get("Location")
                    if not answer.location:
                        raise GraphError("invalid_response", "Microsoft Graph returned an unexpected response")
                else:
                    answer.body = await _json_or_none(response)
                return answer
        except (ClientError, TimeoutError) as err:
            _LOGGER.warning("Microsoft Graph nicht erreichbar (%s): %s", describe_request(url), type(err).__name__)
            raise GraphError("connection", "Could not reach Microsoft Graph") from err

    async def _download(self, location: str, max_bytes: int) -> bytes:
        """Vorab signierte Download-URL ohne Token abrufen."""
        try:
            target = URL(location)
        except ValueError as err:
            raise GraphError("invalid_response", "Microsoft Graph returned an invalid download link") from err
        if not is_safe_download_url(target):
            _LOGGER.warning("Download-Link von Microsoft Graph abgelehnt (kein HTTPS oder unzulässiger Host)")
            raise GraphError("invalid_response", "Microsoft Graph returned an invalid download link")
        session = async_get_clientsession(self._session.hass)
        try:
            async with session.get(target, timeout=ClientTimeout(total=DOWNLOAD_TIMEOUT_S)) as response:
                if response.status != HTTPStatus.OK:
                    _LOGGER.warning("OneDrive-Download antwortete mit HTTP %s", response.status)
                    if response.status == HTTPStatus.NOT_FOUND:
                        raise GraphError("not_found", "Not found in OneDrive", status=response.status)
                    raise GraphError("server_error", f"OneDrive download failed (HTTP {response.status})", status=response.status)
                return await _read_limited(response, max_bytes)
        except (ClientError, TimeoutError) as err:
            _LOGGER.warning("OneDrive-Download nicht erreichbar: %s", type(err).__name__)
            raise GraphError("connection", "Could not download the file from OneDrive") from err

    def _expire_token(self) -> None:
        """Gespeichertes Token als abgelaufen markieren, damit die nächste Anfrage es erneuert."""
        entry = self._session.config_entry
        token = {**entry.data["token"], "expires_at": 0}
        self._session.hass.config_entries.async_update_entry(entry, data={**entry.data, "token": token})

    def _error_for(self, status: int, body: Any, url: URL) -> GraphError:
        code = _graph_error_code(body)
        _LOGGER.warning("Microsoft Graph antwortete auf %s mit HTTP %s (%s)", describe_request(url), status, code or "ohne Fehlercode")
        if status == HTTPStatus.UNAUTHORIZED:
            self._on_auth_failed()
            return GraphError("unauthorized", "OneDrive access was revoked or has expired; sign in again in Home Assistant", status=status)
        if (known := _ERRORS.get(status)) is not None:
            return GraphError(known[0], known[1], status=status)
        if status >= HTTPStatus.INTERNAL_SERVER_ERROR:
            return GraphError("server_error", f"OneDrive is temporarily unavailable (HTTP {status})", status=status)
        return GraphError("bad_request", f"OneDrive rejected the request (HTTP {status})", status=status)


def is_safe_download_url(url: URL) -> bool:
    """HTTPS, ohne Zugangsdaten in der URL, Hostname (keine IP-Adresse, nicht ``localhost``) mit Punkt."""
    host = url.host
    if url.scheme != "https" or not host or url.user is not None or url.password is not None:
        return False
    try:
        ip_address(host.strip("[]"))
    except ValueError:
        pass
    else:
        return False
    return "." in host and host.rstrip(".").lower() not in {"localhost"} and not host.lower().endswith(".localhost")


async def _read_limited(response: ClientResponse, max_bytes: int) -> bytes:
    """Body lesen, aber nie mehr als ``max_bytes`` – unabhängig von Content-Length oder Metadaten."""
    chunks: list[bytes] = []
    total = 0
    async for chunk in response.content.iter_chunked(64 * 1024):
        total += len(chunk)
        if total > max_bytes:
            raise GraphError("too_large", "The file is larger than the configured limit")
        chunks.append(chunk)
    return b"".join(chunks)


async def _json_or_none(response: ClientResponse) -> Any:
    try:
        return await response.json(content_type=None)
    except ClientError, ValueError:
        return None


def _graph_error_code(body: Any) -> str | None:
    """``error.code`` aus einer Graph-Fehlerantwort, gekürzt und nur aus einfachen Zeichen (für Logs)."""
    if not isinstance(body, dict) or not isinstance(error := body.get("error"), dict):
        return None
    code = error.get("code")
    if not isinstance(code, str):
        return None
    cleaned = "".join(char for char in code[:64] if char.isascii() and (char.isalnum() or char in "._-"))
    return cleaned or None
