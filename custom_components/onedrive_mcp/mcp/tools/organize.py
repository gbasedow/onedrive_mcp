"""Ordnende Tools (ORGANIZE, M4): Ordner anlegen, hochladen, verschieben, umbenennen.

Alle sind standardmäßig ausgeschaltet (D10) und laufen in zwei Schritten (D8, D27): Der erste Aufruf ohne
``confirm_token`` ändert nichts und liefert eine Vorschau plus Code; erst der zweite Aufruf mit denselben Argumenten und
dem Code führt aus. Der Code ist an Tool und genaue Argumente gebunden, einmalig und läuft ab (``confirm.py``). Wer ein
Tool in ``tools_without_confirmation`` gewählt hat, bekommt sofort die Ausführung.

Beide Schritte prüfen den **aktuellen** Zustand (Plan wird jedes Mal neu erstellt): Hat sich zwischen Vorschau und
Bestätigung etwas geändert (z. B. Ziel existiert jetzt), gibt es einen Fehler statt einer anderen Aktion als gezeigt.
Hochgeladene Inhalte stehen nie im Audit-Log; der Code ist an ihren SHA-256 gebunden.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Final

from ...client.graph import (
    GraphClient,
    GraphError,
    children_url,
    content_upload_url,
    item_by_id_url,
    item_url,
    normalize_path,
    upload_session_url,
)
from ...confirm import InvalidTokenError, StateChangedError
from ...const import (
    CONF_CREATE_MISSING_FOLDERS,
    CONF_MAX_UPLOAD_MB,
    DEFAULT_CREATE_MISSING_FOLDERS,
    DEFAULT_MAX_UPLOAD_MB,
    SIMPLE_UPLOAD_MAX_BYTES,
    UPLOAD_CHUNK_BYTES,
    Permission,
)
from ..protocol import Tool, ToolResult
from ..registry import ToolContext, ToolSpec, skips_confirmation
from .common import (
    ArgumentError,
    check_keys,
    get_path,
    item_path,
    item_summary,
    json_result,
    lookup_item,
    path_key,
    tool_error,
)
from .download import limit_mb

CREATE_FOLDER: Final = "onedrive_create_folder"
UPLOAD: Final = "onedrive_upload"
MOVE: Final = "onedrive_move"
RENAME: Final = "onedrive_rename"

MEBIBYTE: Final = 1024 * 1024
MAX_NAME_CHARS: Final = 255
MAX_TOKEN_CHARS: Final = 1000
ITEM_SELECT: Final = "id,name,size,lastModifiedDateTime,folder,file"

TOKEN_SCHEMA: Final[dict[str, Any]] = {
    "type": "string",
    "description": "confirm_token from the preview of the first call (same arguments, valid a few minutes, once).",
}
TWO_STEP: Final = (
    "Two steps: the first call (without confirm_token) changes nothing and returns a preview and a confirm_token; show "
    "the preview to the person and ask. Only after their consent call again with exactly the same arguments plus the "
    "confirm_token. If the person switched confirmation off for this tool, the first call executes at once "
    "(confirmation: skipped)."
)
INVALID_CODE_MESSAGE: Final = (
    "The confirm_token is invalid, expired, already used or for other arguments; call again without it for a new preview."
)
CHANGED_MESSAGE: Final = (
    "The item changed since the preview (for example its content or the number of items in it); nothing was done. "
    "Call again without confirm_token for a new preview."
)


@dataclass(slots=True)
class Plan:
    """Was ein Aufruf tun würde: Vorschau für Claude, Ausführung, inhaltsfreie Fakten fürs Audit-Log."""

    preview: dict[str, Any]
    execute: Callable[[], Awaitable[dict[str, Any]]]
    audit: dict[str, Any] = field(default_factory=dict)
    # Stand, den die Vorschau zeigt (D31); der Code gilt nur, solange der Plan bei der Bestätigung denselben ergibt.
    state: Any = None


def _token(arguments: dict[str, Any]) -> str | None:
    token = arguments.get("confirm_token")
    if token is None:
        return None
    if not isinstance(token, str) or not token or len(token) > MAX_TOKEN_CHARS:
        raise ArgumentError("confirm_token must be a non-empty string")
    return token


def _checked_token(context: ToolContext, name: str, arguments: dict[str, Any], params: dict[str, Any], *, skip: bool) -> str | None:
    """Code aus den Argumenten; ein mitgegebener Code wird geprüft, aber nicht verbraucht (D27a)."""
    token = _token(arguments)
    if token is not None and not skip:
        try:
            context.tokens.check(token, name, params)
        except InvalidTokenError as err:
            raise ArgumentError(INVALID_CODE_MESSAGE, code="confirm_token_invalid", path=params.get("path")) from err
    return token


def _consume(context: ToolContext, name: str, token: str, params: dict[str, Any], plan: Plan) -> None:
    """Code nach dem Plan verbrauchen; anderer Stand als in der Vorschau -> ``changed_since_preview`` (D31)."""
    try:
        context.tokens.consume(token, name, params, plan.state)
    except StateChangedError as err:
        raise ArgumentError(CHANGED_MESSAGE, code="changed_since_preview", path=plan.audit.get("path")) from err
    except InvalidTokenError as err:
        raise ArgumentError(INVALID_CODE_MESSAGE, code="confirm_token_invalid", path=plan.audit.get("path")) from err


async def _two_step(
    context: ToolContext,
    name: str,
    arguments: dict[str, Any],
    params: dict[str, Any],
    plan_fn: Callable[[], Awaitable[Plan]],
) -> ToolResult:
    """Gemeinsamer Ablauf: Plan erstellen -> Vorschau mit Code, oder Code prüfen -> Plan -> ausführen.

    Ein mitgegebener Code wird schon **vor** dem Plan geprüft (D27a), damit ein ungültiger, abgelaufener oder schon
    benutzter Code immer als solcher gemeldet wird (und nicht z. B. als „nicht gefunden“, weil die Quelle schon
    verschoben ist). Verbraucht wird er erst nach dem Plan, unmittelbar vor der Ausführung.
    """
    skip = skips_confirmation(context.options(), name)
    try:
        token = _checked_token(context, name, arguments, params, skip=skip)
        plan = await plan_fn()
    except ArgumentError as err:
        return tool_error(err.message, code=err.code, path=err.path if err.path is not None else params.get("path"))
    except GraphError as err:
        return tool_error(err.message, code=err.code, path=params.get("path"))

    if not skip and token is None:
        token = context.tokens.issue(name, params, plan.state)
        payload = {"preview": plan.preview, "confirm_token": token, "expires_in_seconds": context.tokens.ttl}
        return json_result(payload, audit={**plan.audit, "outcome": "preview"})
    try:
        if not skip:
            _consume(context, name, token or "", params, plan)
        result = await plan.execute()
    except (ArgumentError, GraphError) as err:
        return tool_error(err.message, code=err.code, path=plan.audit.get("path"))
    confirmation = "skipped" if skip else "code"
    return json_result(
        {**result, "confirmation": confirmation},
        audit={**plan.audit, "detail": "confirmation_skipped" if skip else "confirmed_by_code"},
    )


# --------------------------------------------------------------------------- gemeinsame Bausteine


def _parent(path: str) -> str:
    return path.rpartition("/")[0] or "/"


def _join(folder: str, name: str) -> str:
    return f"/{name}" if folder == "/" else f"{folder}/{name}"


def _not_root(path: str) -> None:
    if path == "/":
        raise ArgumentError("The OneDrive root cannot be changed", code="invalid_path", path=path)


async def _exists(graph: GraphClient, path: str) -> dict[str, Any] | None:
    """Metadaten bei exaktem Pfad, sonst None (ohne Rückfall: hier zählt genau dieser Name)."""
    try:
        return await graph.get_json(item_url(path), {"$select": ITEM_SELECT})
    except GraphError as err:
        if err.code == "not_found":
            return None
        raise


async def _missing_folders(graph: GraphClient, folder: str) -> list[str]:
    """Fehlende Ordner von oben nach unten bis einschließlich ``folder``; Fehler, wenn unterwegs eine Datei liegt."""
    missing: list[str] = []
    segments = [segment for segment in folder.split("/") if segment]
    for depth in range(1, len(segments) + 1):
        prefix = "/" + "/".join(segments[:depth])
        if missing:
            missing.append(prefix)  # unterhalb eines fehlenden Ordners fehlt alles
            continue
        raw = await _exists(graph, prefix)
        if raw is None:
            missing.append(prefix)
        elif not isinstance(raw.get("folder"), dict):
            raise ArgumentError(f"{prefix} is a file, not a folder", code="not_a_folder", path=prefix)
    return missing


def _check_parents(context: ToolContext, missing: list[str], *, allowed_missing: int) -> None:
    """Ohne Option ``create_missing_folders`` dürfen nur ``allowed_missing`` Ordner fehlen."""
    create = context.options().get(CONF_CREATE_MISSING_FOLDERS, DEFAULT_CREATE_MISSING_FOLDERS)
    if len(missing) > allowed_missing and create is not True:
        first = missing[0]
        raise ArgumentError(
            f"Folder {first} does not exist and creating missing folders is switched off", code="parent_missing", path=first
        )


async def _create(graph: GraphClient, folder: str) -> dict[str, Any]:
    parent, _, name = folder.rpartition("/")
    body = {"name": name, "folder": {}, "@microsoft.graph.conflictBehavior": "fail"}
    return await graph.send_json("POST", children_url(parent or "/"), body)


async def _create_all(graph: GraphClient, folders: list[str]) -> dict[str, Any] | None:
    created: dict[str, Any] | None = None
    for folder in folders:
        created = await _create(graph, folder)
    return created


def _summary(raw: dict[str, Any], path: str) -> dict[str, Any]:
    return {"path": path, **(item_summary(raw) or {})}


def _id_url(raw: dict[str, Any]) -> Any:
    item_id = raw.get("id")
    url = item_by_id_url(item_id) if isinstance(item_id, str) else None
    if url is None:
        raise GraphError("invalid_response", "Microsoft Graph returned an item without a usable id")
    return url


def _new_name(arguments: dict[str, Any], key: str) -> str:
    raw = arguments.get(key)
    if not isinstance(raw, str):
        raise ArgumentError(f"{key} must be a string")
    name = raw.strip()
    if not name or "/" in name or len(name) > MAX_NAME_CHARS:
        raise ArgumentError(f"{key} must be a single name (1-{MAX_NAME_CHARS} characters, no '/')")
    try:
        normalize_path("/" + name)
    except ValueError as err:
        raise ArgumentError(f"Invalid {key}: {err}", code="invalid_path") from err
    return name


# --------------------------------------------------------------------------- onedrive_create_folder


def _build_create_folder(context: ToolContext) -> Tool:
    async def handler(arguments: dict[str, Any]) -> ToolResult:
        try:
            check_keys(arguments, ("path", "confirm_token"))
            path = get_path(arguments)
            _not_root(path)
        except ArgumentError as err:
            return tool_error(err.message, code=err.code, path=err.path)

        async def plan() -> Plan:
            missing = await _missing_folders(context.graph, path)
            if not missing:
                raise ArgumentError(f"{path} already exists", code="already_exists", path=path)
            _check_parents(context, missing, allowed_missing=1)

            async def execute() -> dict[str, Any]:
                created = await _create_all(context.graph, missing)
                return {"created": missing, "folder": _summary(created or {}, path)}

            return Plan({"action": "create_folder", "path": path, "creates": missing}, execute, {"path": path, "count": len(missing)})

        return await _two_step(context, CREATE_FOLDER, arguments, {"path": path}, plan)

    return Tool(
        name=CREATE_FOLDER,
        title="Create OneDrive folder",
        description=f"Create a folder (and, if enabled, missing parent folders). {TWO_STEP}",
        input_schema={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": 'New folder path, e.g. "/Projects/2027".'},
                "confirm_token": TOKEN_SCHEMA,
            },
            "required": ["path"],
            "additionalProperties": False,
        },
        level=Permission.ORGANIZE,
        handler=handler,
    )


# --------------------------------------------------------------------------- onedrive_upload


def _content(arguments: dict[str, Any], max_bytes: int) -> bytes:
    text, encoded = arguments.get("text"), arguments.get("base64")
    if (text is None) == (encoded is None):
        raise ArgumentError("Give exactly one of text or base64")
    if text is not None:
        if not isinstance(text, str):
            raise ArgumentError("text must be a string")
        data = text.encode("utf-8")
    else:
        if not isinstance(encoded, str):
            raise ArgumentError("base64 must be a string")
        if len(encoded) > (max_bytes // 3 + 1) * 4 + 4:
            raise ArgumentError(f"The file is larger than the upload limit ({max_bytes // MEBIBYTE} MB)", code="too_large")
        try:
            data = base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError) as err:
            raise ArgumentError("base64 is not valid Base64") from err
    if len(data) > max_bytes:
        raise ArgumentError(f"The file is larger than the upload limit ({max_bytes // MEBIBYTE} MB)", code="too_large")
    return data


def _build_upload(context: ToolContext) -> Tool:
    async def handler(arguments: dict[str, Any]) -> ToolResult:
        try:
            check_keys(arguments, ("path", "text", "base64", "overwrite", "confirm_token"))
            path = get_path(arguments)
            _not_root(path)
            overwrite = arguments.get("overwrite", False)
            if not isinstance(overwrite, bool):
                raise ArgumentError("overwrite must be true or false", path=path)
            max_bytes = limit_mb(context.options(), CONF_MAX_UPLOAD_MB, DEFAULT_MAX_UPLOAD_MB) * MEBIBYTE
            data = _content(arguments, max_bytes)
        except ArgumentError as err:
            return tool_error(err.message, code=err.code, path=err.path if err.path is not None else arguments.get("path"))
        params = {"path": path, "overwrite": overwrite, "sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}

        async def plan() -> Plan:
            existing = await _exists(context.graph, path)
            if existing is not None and isinstance(existing.get("folder"), dict):
                raise ArgumentError(f"{path} is a folder", code="is_folder", path=path)
            if existing is not None and not overwrite:
                raise ArgumentError(f"{path} already exists; set overwrite=true to replace it", code="already_exists", path=path)
            parent = _parent(path)
            missing = await _missing_folders(context.graph, parent) if parent != "/" else []
            _check_parents(context, missing, allowed_missing=0)
            preview = {
                "action": "upload",
                "path": path,
                "size": len(data),
                "replaces": _summary(existing, path) if existing is not None else None,
                "creates_folders": missing,
            }

            async def execute() -> dict[str, Any]:
                await _create_all(context.graph, missing)
                behavior = "replace" if overwrite else "fail"
                if len(data) <= SIMPLE_UPLOAD_MAX_BYTES:
                    item = await context.graph.put_content(content_upload_url(path), data, {"@microsoft.graph.conflictBehavior": behavior})
                else:
                    item = await context.graph.upload_large(
                        upload_session_url(path), data, replace=overwrite, chunk_size=UPLOAD_CHUNK_BYTES
                    )
                return {"uploaded": _summary(item, path), "replaced": existing is not None, "created_folders": missing}

            # D28: Ersetzen im Audit-Log erkennbar (Vorschau und Ausführung).
            return Plan(preview, execute, {"path": path, "count": 1, "replaced": existing is not None})

        return await _two_step(context, UPLOAD, arguments, params, plan)

    return Tool(
        name=UPLOAD,
        title="Upload file to OneDrive",
        description=(
            "Upload a file to a path in OneDrive. Give the content either as text (stored as UTF-8) or as base64 "
            "(binary files). An existing file is only replaced with overwrite=true (its old version stays in the "
            f"OneDrive version history). Missing parent folders are created if enabled. {TWO_STEP}"
        ),
        input_schema={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": 'Target file path, e.g. "/Documents/notes.txt".'},
                "text": {"type": "string", "description": "File content as text (UTF-8). Use either text or base64."},
                "base64": {"type": "string", "description": "File content as Base64. Use either text or base64."},
                "overwrite": {"type": "boolean", "description": "Replace an existing file. Default: false.", "default": False},
                "confirm_token": TOKEN_SCHEMA,
            },
            "required": ["path"],
            "additionalProperties": False,
        },
        level=Permission.ORGANIZE,
        handler=handler,
    )


# --------------------------------------------------------------------------- onedrive_move


MOVE_SELECT: Final = f"{ITEM_SELECT},parentReference"


def _check_move_target(source: str, destination: str, path: str) -> None:
    """Nicht in sich selbst oder einen Unterordner, nicht in den bisherigen Ordner (D26).

    Verglichen wird wie OneDrive vergleicht – ohne Unterschied bei Groß-/Kleinschreibung, Unicode-Form und
    Leerzeichen-Arten (D26a); sonst käme ``/Ebene 1`` -> ``/ebene 1/Sub`` an der Prüfung vorbei.
    """
    source_key, destination_key = path_key(source), path_key(destination)
    if destination_key == source_key or destination_key.startswith(source_key + "/"):
        raise ArgumentError("A folder cannot be moved into itself", path=path)
    if destination_key == path_key(_parent(source)):
        raise ArgumentError(f"{path} is already in {destination}", path=path)


def _build_move(context: ToolContext) -> Tool:
    async def handler(arguments: dict[str, Any]) -> ToolResult:
        try:
            check_keys(arguments, ("path", "destination", "confirm_token"))
            path = get_path(arguments)
            _not_root(path)
            destination = normalize_path(arguments["destination"]) if isinstance(arguments.get("destination"), str) else None
            if destination is None:
                raise ArgumentError("destination must be a folder path", path=path)
            _check_move_target(path, destination, path)
        except ArgumentError as err:
            return tool_error(err.message, code=err.code, path=err.path)
        except ValueError as err:
            return tool_error(f"Invalid destination: {err}", code="invalid_path", path=arguments.get("path"))

        async def plan() -> Plan:
            source, _ = await lookup_item(context.graph, path, MOVE_SELECT)
            target_folder, _ = await lookup_item(context.graph, destination, MOVE_SELECT)
            if not isinstance(target_folder.get("folder"), dict):
                raise ArgumentError(f"{destination} is not a folder", code="not_a_folder", path=path)
            # D26a: dieselben Regeln mit den Pfaden, unter denen OneDrive die Elemente wirklich führt (deckt andere
            # Schreibweisen und den Rückfall aus D22 ab); dazu dieselbe ID = derselbe Ordner.
            if source.get("id") is not None and source.get("id") == target_folder.get("id"):
                raise ArgumentError("A folder cannot be moved into itself", path=path)
            real_source = item_path(source, str(source.get("name", "")))
            real_target = "/" if destination == "/" else item_path(target_folder, str(target_folder.get("name", "")))
            if real_source is not None and real_target is not None:
                _check_move_target(real_source, real_target, path)
            name = str(source.get("name", path.rpartition("/")[2]))
            new_path = _join(destination, name)
            if await _exists(context.graph, new_path) is not None:
                raise ArgumentError(f"{new_path} already exists", code="conflict", path=path)
            url = _id_url(source)
            folder_id = target_folder.get("id")

            async def execute() -> dict[str, Any]:
                moved = await context.graph.send_json("PATCH", url, {"parentReference": {"id": folder_id}})
                return {"moved": _summary(moved, new_path), "from": path, "to": new_path}

            preview = {"action": "move", "from": path, "to": new_path, "type": (item_summary(source) or {}).get("type")}
            return Plan(preview, execute, {"path": path, "target": new_path, "count": 1})

        return await _two_step(context, MOVE, arguments, {"path": path, "destination": destination}, plan)

    return Tool(
        name=MOVE,
        title="Move OneDrive item",
        description=f"Move a file or folder into another existing folder (keeps its name). {TWO_STEP}",
        input_schema={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Path of the file or folder to move."},
                "destination": {"type": "string", "description": 'Existing target folder, e.g. "/Archive". "/" is the root.'},
                "confirm_token": TOKEN_SCHEMA,
            },
            "required": ["path", "destination"],
            "additionalProperties": False,
        },
        level=Permission.ORGANIZE,
        handler=handler,
    )


# --------------------------------------------------------------------------- onedrive_rename


def _build_rename(context: ToolContext) -> Tool:
    async def handler(arguments: dict[str, Any]) -> ToolResult:
        try:
            check_keys(arguments, ("path", "new_name", "confirm_token"))
            path = get_path(arguments)
            _not_root(path)
            new_name = _new_name(arguments, "new_name")
        except ArgumentError as err:
            return tool_error(err.message, code=err.code, path=err.path if err.path is not None else arguments.get("path"))
        new_path = _join(_parent(path), new_name)

        async def plan() -> Plan:
            source, _ = await lookup_item(context.graph, path, ITEM_SELECT)
            if source.get("name") == new_name:
                raise ArgumentError(f"{path} already has this name", path=path)
            other = await _exists(context.graph, new_path)
            if other is not None and other.get("id") != source.get("id"):  # gleiche ID: nur Groß-/Kleinschreibung
                raise ArgumentError(f"{new_path} already exists", code="conflict", path=path)
            url = _id_url(source)

            async def execute() -> dict[str, Any]:
                renamed = await context.graph.send_json("PATCH", url, {"name": new_name})
                return {"renamed": _summary(renamed, new_path), "from": path, "to": new_path}

            preview = {"action": "rename", "from": path, "to": new_path, "type": (item_summary(source) or {}).get("type")}
            return Plan(preview, execute, {"path": path, "target": new_path, "count": 1})

        return await _two_step(context, RENAME, arguments, {"path": path, "new_name": new_name}, plan)

    return Tool(
        name=RENAME,
        title="Rename OneDrive item",
        description=f"Rename a file or folder in place (same folder). {TWO_STEP}",
        input_schema={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Path of the file or folder to rename."},
                "new_name": {"type": "string", "description": "New name only (no '/'), including the file extension."},
                "confirm_token": TOKEN_SCHEMA,
            },
            "required": ["path", "new_name"],
            "additionalProperties": False,
        },
        level=Permission.ORGANIZE,
        handler=handler,
    )


SPECS: Final = (
    ToolSpec(name=CREATE_FOLDER, level=Permission.ORGANIZE, build=_build_create_folder, confirmable=True),
    ToolSpec(name=UPLOAD, level=Permission.ORGANIZE, build=_build_upload, confirmable=True),
    ToolSpec(name=MOVE, level=Permission.ORGANIZE, build=_build_move, confirmable=True),
    ToolSpec(name=RENAME, level=Permission.ORGANIZE, build=_build_rename, confirmable=True),
)
