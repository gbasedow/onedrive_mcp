"""Gemeinsame Bausteine der Tools: Argumentprüfung, Fehlerergebnis, Eintragsform, seitenweises Abrufen.

Namen und Pfade aus OneDrive sind externe Daten (CLAUDE.md §3): Sie werden bereinigt und nur als JSON-Werte ausgegeben.
"""

from __future__ import annotations

import json
import unicodedata
from collections.abc import Callable, Iterable, Mapping
from typing import Any, Final
from urllib.parse import unquote

from yarl import URL

from ...audit import clean_text
from ...client.graph import (
    GraphClient,
    GraphError,
    InvalidPathError,
    children_url,
    drive_root_url,
    item_by_id_url,
    item_url,
    normalize_path,
)
from ...const import LIST_DEFAULT_LIMIT, LIST_MAX_LIMIT, LIST_PAGE_SIZE
from ..protocol import ToolResult

MAX_NAME_CHARS: Final = 400
MAX_PATH_CHARS: Final = 1000
# Längster neuer Name (Umbenennen, Wiederherstellen unter anderem Namen).
MAX_NEW_NAME_CHARS: Final = 255
# Schutz vor endlosem Blättern (gleicher nextLink, leere Seiten).
MAX_PAGES: Final = 50
# Felder eines DriveItems, die die Tools ausgeben.
ITEM_SELECT: Final = "id,name,size,lastModifiedDateTime,folder,file"

PATH_SCHEMA: Final[dict[str, Any]] = {
    "type": "string",
    "description": 'Path from the OneDrive root, e.g. "/Documents/Invoices".',
}
LIMIT_SCHEMA: Final[dict[str, Any]] = {
    "type": "integer",
    "description": f"Maximum number of items to return (1-{LIST_MAX_LIMIT}). Default: {LIST_DEFAULT_LIMIT}.",
    "minimum": 1,
    "maximum": LIST_MAX_LIMIT,
    "default": LIST_DEFAULT_LIMIT,
}


class ArgumentError(Exception):
    """Ungültiges Argument; ``message`` ist für Claude, ``code`` fürs Audit-Log."""

    def __init__(self, message: str, *, code: str = "invalid_arguments", path: Any = None, audit: Mapping[str, Any] | None = None) -> None:
        """Fehler mit Meldung, Code, ggf. dem (rohen) Pfad und weiteren inhaltsfreien Fakten fürs Audit-Log."""
        super().__init__(message)
        self.message = message
        self.code = code
        self.path = path
        self.audit: dict[str, Any] = dict(audit or {})


def error_text(message: str, code: str) -> str:
    """Fehlermeldung für Claude mit dem Code aus dem Audit-Log am Ende (D50), z. B. ``Not found (code: not_found)``."""
    return f"{message} (code: {code})"


def tool_error(message: str, *, code: str, path: Any = None, audit: Mapping[str, Any] | None = None) -> ToolResult:
    """Fehlerergebnis mit inhaltsfreien Fakten fürs Audit-Log (``audit``: z. B. ``count`` oder ``target``, D37).

    Der Text nennt denselben Code wie das Audit-Log (D50), damit Claude Fehler unterscheiden kann, ohne die Meldung
    auszuwerten.
    """
    facts: dict[str, Any] = {**(audit or {}), "outcome": "error", "error": code}
    if path is not None:
        facts["path"] = path
    return ToolResult(content=[{"type": "text", "text": error_text(message, code)}], is_error=True, audit=facts)


def json_result(payload: dict[str, Any], *, audit: dict[str, Any], extra: Iterable[dict[str, Any]] = ()) -> ToolResult:
    """Erfolg: JSON als erster Textblock, optional weitere Blöcke (Text, Bild)."""
    return ToolResult(content=[{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}, *extra], audit={"outcome": "ok", **audit})


def check_keys(arguments: dict[str, Any], allowed: Iterable[str]) -> None:
    """Unbekannte Argumente ablehnen."""
    unknown = sorted(set(arguments) - set(allowed))
    if unknown:
        raise ArgumentError(f"Unknown argument(s): {', '.join(clean_text(str(key), 40) for key in unknown)}")


def get_path(arguments: dict[str, Any], *, default: str | None = None) -> str:
    """``path`` prüfen und normalisieren (siehe :func:`normalize_path`); ohne ``default`` Pflicht."""
    raw = arguments.get("path", default)
    if raw is None:
        raise ArgumentError("path is required")
    if not isinstance(raw, str):
        raise ArgumentError("path must be a string")
    try:
        return normalize_path(raw)
    except InvalidPathError as err:
        raise ArgumentError(f"Invalid path: {err}", code="invalid_path", path=raw) from err


def get_int(arguments: dict[str, Any], key: str, *, default: int, minimum: int, maximum: int, path: Any = None) -> int:
    """Ganzzahl in [minimum, maximum]; bool zählt nicht als Zahl."""
    value = arguments.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
        raise ArgumentError(f"{key} must be an integer from {minimum} to {maximum}", path=path)
    return value


def single_name(arguments: dict[str, Any], key: str) -> str:
    """Ein einzelner neuer Name (``new_name`` beim Umbenennen und Wiederherstellen): kein ``/``, gleiche Regeln wie
    Pfadsegmente, höchstens ``MAX_NEW_NAME_CHARS`` Zeichen (D26)."""
    raw = arguments.get(key)
    if not isinstance(raw, str):
        raise ArgumentError(f"{key} must be a string")
    name = raw.strip()
    if not name or "/" in name or len(name) > MAX_NEW_NAME_CHARS:
        raise ArgumentError(f"{key} must be a single name (1-{MAX_NEW_NAME_CHARS} characters, no '/')")
    try:
        normalize_path("/" + name)
    except InvalidPathError as err:
        raise ArgumentError(f"Invalid {key}: {err}", code="invalid_path") from err
    return name


def parent_path(path: str) -> str:
    """Übergeordneter Ordner eines normalisierten Pfads (``/`` für Elemente in der Wurzel)."""
    return path.rpartition("/")[0] or "/"


def join_path(folder: str, name: str) -> str:
    """Pfad von ``name`` in ``folder``."""
    return f"/{name}" if folder == "/" else f"{folder}/{name}"


async def exists_at(graph: GraphClient, path: str) -> dict[str, Any] | None:
    """Metadaten bei exaktem Pfad, sonst None (ohne Rückfall aus D22: hier zählt genau dieser Name)."""
    try:
        return await graph.get_json(item_url(path), {"$select": ITEM_SELECT})
    except GraphError as err:
        if err.code == "not_found":
            return None
        raise


def _int_or_none(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def item_summary(raw: Any) -> dict[str, Any] | None:
    """Ein Graph-DriveItem in die Ausgabeform; None, wenn unbrauchbar."""
    if not isinstance(raw, dict) or not isinstance(raw.get("name"), str):
        return None
    folder = raw.get("folder")
    item: dict[str, Any] = {
        "name": clean_text(raw["name"], MAX_NAME_CHARS),
        "type": "folder" if isinstance(folder, dict) else "file" if isinstance(raw.get("file"), dict) else "other",
        "size": _int_or_none(raw.get("size")),
        "modified": raw["lastModifiedDateTime"] if isinstance(raw.get("lastModifiedDateTime"), str) else None,
        "id": raw["id"] if isinstance(raw.get("id"), str) else None,
    }
    if isinstance(folder, dict) and (child_count := _int_or_none(folder.get("childCount"))) is not None:
        item["child_count"] = child_count
    return item


def item_path(raw: dict[str, Any], name: str) -> str | None:
    """Pfad eines Elements aus ``parentReference.path`` (``/drive/root:/a/b``); None, wenn Graph ihn nicht liefert."""
    parent = raw.get("parentReference")
    parent_path = parent.get("path") if isinstance(parent, dict) else None
    if not isinstance(parent_path, str) or "root:" not in parent_path:
        return None
    # Graph liefert den Pfad prozentkodiert (/drive/root:/Test%20MCP); der Name selbst ist es nicht (D19a).
    folder = unquote(parent_path.split("root:", 1)[1]).strip("/")
    path = f"/{folder}/{name}" if folder else f"/{name}"
    return clean_text(path, MAX_PATH_CHARS)


def path_key(path: str) -> str:
    """Pfad für den Vergleich, wie OneDrive ihn sieht (D26a): jedes Segment wie in :func:`normalize_name`."""
    return "/".join(normalize_name(segment) for segment in path.split("/"))


def normalize_name(name: str) -> str:
    """Name für den nachsichtigen Vergleich (D22): Unicode-NFC, alle Leerzeichen-Arten (z. B. geschütztes Leerzeichen)
    als normales Leerzeichen, unsichtbare Formatzeichen entfernt, ohne Groß-/Kleinschreibung."""
    text = unicodedata.normalize("NFC", name)
    text = "".join(" " if unicodedata.category(char) == "Zs" else char for char in text if unicodedata.category(char) != "Cf")
    return text.casefold()


def _child_ref(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict) or not isinstance(raw.get("name"), str) or not isinstance(raw.get("id"), str):
        return None
    return {"id": raw["id"], "name": raw["name"]}


async def find_child_id(graph: GraphClient, path: str) -> str | None:
    """Element-ID zu ``path`` über die Liste des übergeordneten Ordners (Rückfall, D22).

    Erst exakter Name, dann :func:`normalize_name`; nur ein eindeutiger Treffer zählt, sonst None. Ist der übergeordnete
    Ordner selbst nicht auffindbar, wirft Graph ``GraphError("not_found")``.
    """
    parent, _, name = path.rpartition("/")
    children, _truncated = await collect(
        graph, children_url(parent or "/"), limit=MAX_PAGES * LIST_PAGE_SIZE, select="id,name", convert=_child_ref
    )
    for matches in (
        [child for child in children if child["name"] == name],
        [child for child in children if normalize_name(child["name"]) == normalize_name(name)],
    ):
        if len(matches) == 1:
            return str(matches[0]["id"])
        if len(matches) > 1:
            return None  # mehrdeutig: lieber "nicht gefunden" als die falsche Datei
    return None


async def lookup_item(graph: GraphClient, path: str, select: str) -> tuple[dict[str, Any], bool]:
    """Metadaten eines Elements über den Pfad; bei 404 Rückfall über den übergeordneten Ordner (D22).

    Gibt (Metadaten, Rückfall benutzt) zurück; wirft ``GraphError``, auch ``not_found``, wenn nichts eindeutig passt.
    Die Wurzel ``/`` wird direkt abgefragt.
    """
    if path == "/":
        return await graph.get_json(drive_root_url(), {"$select": select}), False
    try:
        return await graph.get_json(item_url(path), {"$select": select}), False
    except GraphError as err:
        if err.code != "not_found":
            raise
        not_found = err
    item_id = await find_child_id(graph, path)
    url = item_by_id_url(item_id) if item_id is not None else None
    if url is None:
        raise not_found
    return await graph.get_json(url, {"$select": select}), True


async def collect(
    graph: GraphClient,
    url: URL,
    *,
    limit: int,
    select: str = ITEM_SELECT,
    convert: Callable[[Any], dict[str, Any] | None] = item_summary,
) -> tuple[list[dict[str, Any]], bool]:
    """Einträge seitenweise holen, bis ``limit`` erreicht ist. Gibt (Einträge, gekürzt) zurück.

    Unerwartete Antworten (keine Liste, kaputter oder wiederholter nextLink, zu viele Seiten) werden als
    ``GraphError("invalid_response")`` gemeldet; ``convert`` liefert None für Einträge, die übersprungen werden.
    """
    items: list[dict[str, Any]] = []
    params: dict[str, str] | None = {"$select": select, "$top": str(min(LIST_PAGE_SIZE, limit))}
    seen_links: set[str] = set()
    for _page in range(MAX_PAGES):
        page = await graph.get_json(url, params)
        values = page.get("value")
        if not isinstance(values, list):
            raise GraphError("invalid_response", "Microsoft Graph returned an unexpected response")
        for item in filter(None, map(convert, values)):
            if len(items) >= limit:
                return items, True
            items.append(item)
        next_link = page.get("@odata.nextLink")
        if not isinstance(next_link, str) or not next_link:
            return items, False
        if len(items) >= limit:
            return items, True
        if next_link in seen_links:
            raise GraphError("invalid_response", "Microsoft Graph returned a repeating page link")
        seen_links.add(next_link)
        try:
            url = URL(next_link, encoded=True)  # bereits kodiert; der Graph-Client prüft den Host
        except ValueError as err:
            raise GraphError("invalid_response", "Microsoft Graph returned an unexpected response") from err
        params = None  # nextLink enthält alle Parameter selbst
    raise GraphError("invalid_response", "Microsoft Graph returned too many pages")
