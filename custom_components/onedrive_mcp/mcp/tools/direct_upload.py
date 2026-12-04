"""``onedrive_request_upload_token`` (ORGANIZE, M8): Einmal-Token für den Direkt-Upload ausgeben (D46, D48).

Die Datei geht nicht durch den Chat: Claude fordert hier ein Token für einen Zielordner an und schickt die Datei dann aus
seiner Arbeitsumgebung per HTTPS an den Upload-Endpunkt (``upload_http.py``). Dieses Tool lädt selbst nichts hoch.

* Standardmäßig aus (D10), zwei Schritte mit Bestätigungscode (D8, D27); die Vorschau nennt Zielordner und Grenzen –
  die Datei selbst ist zu diesem Zeitpunkt noch unbekannt.
* ``destination`` muss ein konfigurierter Basisordner sein oder darunter liegen (Standard: keine Basisordner, dann gibt
  es kein Token), ein vorhandener Ordner sein und wird beim Upload über seine Element-ID angesprochen.
* Das Token gilt einmal und ``upload_token_ttl_minutes`` lang (Standard 2); es steht nie im Audit-Log.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final

from ...client.graph import InvalidPathError, item_by_id_url, normalize_path
from ...const import (
    CONF_DIRECT_UPLOAD_MAX_MB,
    CONF_UPLOAD_BASE_FOLDERS,
    CONF_UPLOAD_TOKEN_TTL_MIN,
    CONFIRM_TTL_MAX_MIN,
    CONFIRM_TTL_MIN_MIN,
    DEFAULT_DIRECT_UPLOAD_MAX_MB,
    DEFAULT_UPLOAD_TOKEN_TTL_MIN,
    HEADER_UPLOAD_FILENAME,
    HEADER_UPLOAD_TOKEN,
    MAX_UPLOAD_BASE_FOLDERS,
    Permission,
)
from ...direct_upload import ALLOWED_TYPES
from ..protocol import REQUEST_USER, Tool, ToolResult
from ..registry import ToolContext, ToolSpec
from .common import ITEM_SELECT, ArgumentError, check_keys, item_path, lookup_item, path_key, tool_error
from .download import limit_mb
from .two_step import TOKEN_SCHEMA, TWO_STEP, Plan, run_two_step

NAME: Final = "onedrive_request_upload_token"
FOLDER_SELECT: Final = f"{ITEM_SELECT},parentReference,root"
MEBIBYTE: Final = 1024 * 1024


def base_folders(options: Mapping[str, Any]) -> list[str]:
    """Konfigurierte Basisordner, normalisiert; Unbrauchbares wird übergangen (Standard: keine)."""
    raw = options.get(CONF_UPLOAD_BASE_FOLDERS)
    if not isinstance(raw, list):
        return []
    folders: list[str] = []
    for value in raw[:MAX_UPLOAD_BASE_FOLDERS]:
        if not isinstance(value, str):
            continue
        try:
            folders.append(normalize_path(value))
        except InvalidPathError:
            continue
    return folders


def in_base_folders(path: str, bases: list[str]) -> bool:
    """Ob ``path`` ein Basisordner ist oder darunter liegt; verglichen wie OneDrive vergleicht (D26a)."""
    key = path_key(path)
    for base in bases:
        if base == "/":
            return True
        base_key = path_key(base)
        if key == base_key or key.startswith(base_key + "/"):
            return True
    return False


def upload_token_ttl_minutes(options: Mapping[str, Any]) -> int:
    """Gültigkeit des Upload-Tokens aus den Optionen (1–30 Minuten); unbrauchbar: Standard 2 Minuten."""
    value = options.get(CONF_UPLOAD_TOKEN_TTL_MIN, DEFAULT_UPLOAD_TOKEN_TTL_MIN)
    if isinstance(value, bool) or not isinstance(value, int | float) or value != int(value):
        return DEFAULT_UPLOAD_TOKEN_TTL_MIN
    minutes = int(value)
    return minutes if CONFIRM_TTL_MIN_MIN <= minutes <= CONFIRM_TTL_MAX_MIN else DEFAULT_UPLOAD_TOKEN_TTL_MIN


def direct_upload_max_bytes(options: Mapping[str, Any]) -> int:
    """Größte Datei für den Direkt-Upload (1–50 MB, Standard 20 MB)."""
    return limit_mb(options, CONF_DIRECT_UPLOAD_MAX_MB, DEFAULT_DIRECT_UPLOAD_MAX_MB) * MEBIBYTE


def _destination(arguments: dict[str, Any]) -> str:
    raw = arguments.get("destination")
    if not isinstance(raw, str):
        raise ArgumentError("destination must be a folder path")
    try:
        return normalize_path(raw)
    except InvalidPathError as err:
        raise ArgumentError(f"Invalid destination: {err}", code="invalid_path", path=raw) from err


def _build(context: ToolContext) -> Tool:
    async def handler(arguments: dict[str, Any]) -> ToolResult:
        try:
            check_keys(arguments, ("destination", "confirm_token"))
            destination = _destination(arguments)
            bases = base_folders(context.options())
            if not bases:
                raise ArgumentError(
                    "No base folders are configured for direct uploads; the person must add one in the integration "
                    "options (OneDrive MCP > Configure) first",
                    code="no_base_folders",
                    path=destination,
                )
            if not in_base_folders(destination, bases):
                allowed = ", ".join(bases)
                raise ArgumentError(
                    f"{destination} is not inside an allowed base folder ({allowed})", code="outside_base_folders", path=destination
                )
        except ArgumentError as err:
            return tool_error(err.message, code=err.code, path=err.path if err.path is not None else arguments.get("destination"))

        async def plan() -> Plan:
            folder, _ = await lookup_item(context.graph, destination, FOLDER_SELECT)
            if not isinstance(folder.get("folder"), dict) and not isinstance(folder.get("root"), dict):
                raise ArgumentError(f"{destination} is not a folder", code="not_a_folder", path=destination)
            folder_id = folder.get("id")
            if not isinstance(folder_id, str) or item_by_id_url(folder_id) is None:
                raise ArgumentError("Microsoft Graph returned a folder without a usable id", code="invalid_response", path=destination)
            # Mit dem echten Pfad (andere Schreibweise, Rückfall aus D22) noch einmal gegen die Basisordner prüfen.
            real = "/" if isinstance(folder.get("root"), dict) else item_path(folder, str(folder.get("name", "")))
            if real is not None and not in_base_folders(real, base_folders(context.options())):
                raise ArgumentError(f"{real} is not inside an allowed base folder", code="outside_base_folders", path=destination)
            target = real or destination
            url = context.upload_url()
            if url is None:
                raise ArgumentError(
                    "Home Assistant has no URL that can be reached from outside (set one or enable Home Assistant Cloud)",
                    code="no_external_url",
                    path=destination,
                )
            options = context.options()
            max_bytes = direct_upload_max_bytes(options)
            minutes = upload_token_ttl_minutes(options)
            preview = {
                "action": "request_upload_token",
                "destination": target,
                "max_bytes": max_bytes,
                "allowed_types": list(ALLOWED_TYPES),
                "if_name_exists": "OneDrive picks a free name (nothing is overwritten)",
                "token_valid_minutes": minutes,
            }

            async def execute() -> dict[str, Any]:
                token = context.uploads.issue(destination=target, folder_id=folder_id, user=REQUEST_USER.get(), ttl_s=minutes * 60)
                return {
                    "upload": {
                        "url": url,
                        "method": "POST",
                        "headers": {
                            HEADER_UPLOAD_TOKEN: token,
                            HEADER_UPLOAD_FILENAME: "<file name with extension, percent-encoded UTF-8>",
                        },
                        "body": "the raw file bytes (not Base64, not multipart)",
                        "destination": target,
                        "max_bytes": max_bytes,
                        "allowed_types": list(ALLOWED_TYPES),
                        "expires_in_seconds": minutes * 60,
                    },
                    "example": (
                        f"curl -sS -X POST --data-binary @<local file> -H '{HEADER_UPLOAD_TOKEN}: {token}' "
                        f"-H '{HEADER_UPLOAD_FILENAME}: <name.jpg>' '{url}'"
                    ),
                    "note": (
                        "Send the file from your own working environment straight to this URL, never through the chat. "
                        "The token works once. The JSON answer names the path the file got (OneDrive may add a number "
                        "if the name exists)."
                    ),
                }

            return Plan(preview, execute, {"path": target}, state={"folder_id": folder_id, "destination": target})

        return await run_two_step(context, NAME, arguments, {"destination": destination}, plan)

    return Tool(
        name=NAME,
        title="Request a direct upload to OneDrive",
        description=(
            "Get a one-time upload address for a file that should go to an OneDrive folder without passing through the "
            "chat (photos, scans, PDFs). Then send the file from your working environment by HTTPS POST to the returned "
            "url with the returned headers and the raw bytes as body. Only images (JPEG, PNG, WebP, GIF, HEIC) and PDFs "
            "inside the configured base folders; the file extension must match the content; an existing name gets a "
            f"free variant, nothing is overwritten. {TWO_STEP}"
        ),
        input_schema={
            "type": "object",
            "properties": {
                "destination": {"type": "string", "description": 'Existing target folder, e.g. "/Obsidian/Attachments".'},
                "confirm_token": TOKEN_SCHEMA,
            },
            "required": ["destination"],
            "additionalProperties": False,
        },
        level=Permission.ORGANIZE,
        handler=handler,
    )


SPEC: Final = ToolSpec(name=NAME, level=Permission.ORGANIZE, build=_build, confirmable=True)
