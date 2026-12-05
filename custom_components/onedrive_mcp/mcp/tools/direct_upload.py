"""``onedrive_request_upload_token`` (ORGANIZE, M8): Einmal-Token für den Direkt-Upload ausgeben (D46, D48, D49).

Die Datei geht nicht durch den Chat: Claude fordert hier ein Token für einen Zielordner an und schickt die Datei dann aus
seiner Arbeitsumgebung per HTTPS an den Upload-Endpunkt (``upload_http.py``). Dieses Tool lädt selbst nichts hoch.

* Standardmäßig aus (D10), zwei Schritte mit Bestätigungscode (D8, D27); die Vorschau nennt Zielordner und Grenzen –
  die Datei selbst ist zu diesem Zeitpunkt noch unbekannt.
* ``destination`` darf jeder vorhandene Ordner sein (seit 1.2.0 ohne Basisordner, D49); er wird beim Upload über seine
  Element-ID angesprochen.
* Das Token gilt einmal und ``upload_token_ttl_minutes`` lang (Standard 2); es steht nie im Audit-Log.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final

from ...client.graph import InvalidPathError, item_by_id_url, normalize_path
from ...const import (
    CONF_DIRECT_UPLOAD_MAX_MB,
    CONF_UPLOAD_TOKEN_TTL_MIN,
    CONFIRM_TTL_MAX_MIN,
    CONFIRM_TTL_MIN_MIN,
    DEFAULT_DIRECT_UPLOAD_MAX_MB,
    DEFAULT_UPLOAD_TOKEN_TTL_MIN,
    HEADER_UPLOAD_FILENAME,
    HEADER_UPLOAD_TOKEN,
    Permission,
)
from ...direct_upload import ALLOWED_TYPES
from ..protocol import REQUEST_USER, Tool, ToolResult
from ..registry import ToolContext, ToolSpec
from .common import ITEM_SELECT, ArgumentError, check_keys, item_path, lookup_item, tool_error
from .download import limit_mb
from .two_step import TOKEN_SCHEMA, TWO_STEP, Plan, run_two_step

NAME: Final = "onedrive_request_upload_token"
FOLDER_SELECT: Final = f"{ITEM_SELECT},parentReference,root"
MEBIBYTE: Final = 1024 * 1024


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
        except ArgumentError as err:
            return tool_error(err.message, code=err.code, path=err.path if err.path is not None else arguments.get("destination"))

        async def plan() -> Plan:
            folder, _ = await lookup_item(context.graph, destination, FOLDER_SELECT)
            if not isinstance(folder.get("folder"), dict) and not isinstance(folder.get("root"), dict):
                raise ArgumentError(f"{destination} is not a folder", code="not_a_folder", path=destination)
            folder_id = folder.get("id")
            if not isinstance(folder_id, str) or item_by_id_url(folder_id) is None:
                raise ArgumentError("Microsoft Graph returned a folder without a usable id", code="invalid_response", path=destination)
            # Echter Pfad aus Graph (Schreibweise in OneDrive, Rückfall aus D22) für Vorschau, Antwort und Audit-Log.
            real = "/" if isinstance(folder.get("root"), dict) else item_path(folder, str(folder.get("name", "")))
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

        # D50: Der Ordner heißt hier ``destination``; ohne error_audit stünde bei Graph-Fehlern (z. B. ``not_found``)
        # und ungültigem Code ``path: null`` im Audit-Log.
        return await run_two_step(context, NAME, arguments, {"destination": destination}, plan, error_audit={"path": destination})

    return Tool(
        name=NAME,
        title="Request a direct upload to OneDrive",
        description=(
            "Get a one-time upload address for a file that should go to an OneDrive folder without passing through the "
            "chat (photos, scans, PDFs). Then send the file from your working environment by HTTPS POST to the returned "
            "url with the returned headers and the raw bytes as body. Any existing folder; only images (JPEG, PNG, WebP, "
            "GIF, HEIC) and PDFs; the file extension must match the content; an existing name gets a "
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
