"""``onedrive_get_audit_log`` (READ, D20): die neuesten Einträge des Audit-Logs.

Parameter: ``limit`` (1–500, Standard 50). Der Aufruf selbst wird – wie jeder andere – ebenfalls protokolliert; er
erscheint als neuester Eintrag erst beim nächsten Abruf. Einträge enthalten nie Dateiinhalte oder Tokens (D14).
"""

from __future__ import annotations

from typing import Any, Final

from ...const import AUDIT_LOG_DEFAULT_LIMIT, AUDIT_LOG_MAX_LIMIT, CONF_AUDIT_RETENTION_DAYS, DEFAULT_AUDIT_RETENTION_DAYS, Permission
from ...limits import delete_limit
from ..protocol import Tool, ToolResult
from ..registry import ToolContext, ToolSpec
from .common import ArgumentError, check_keys, get_int, json_result, tool_error

NAME: Final = "onedrive_get_audit_log"

INPUT_SCHEMA: Final[dict[str, Any]] = {
    "type": "object",
    "properties": {
        "limit": {
            "type": "integer",
            "description": f"Number of entries, newest first (1-{AUDIT_LOG_MAX_LIMIT}). Default: {AUDIT_LOG_DEFAULT_LIMIT}.",
            "minimum": 1,
            "maximum": AUDIT_LOG_MAX_LIMIT,
            "default": AUDIT_LOG_DEFAULT_LIMIT,
        },
    },
    "additionalProperties": False,
}

DESCRIPTION: Final = (
    "Read the audit log of this OneDrive MCP server, newest first: time (UTC), tool, level, outcome, path, count, "
    "Home Assistant user id and error code of every tool call. Never contains file contents. Also deleted_today (items "
    "moved to the recycle bin today) and max_delete_per_day (daily delete limit, null = none)."
)


def build(context: ToolContext) -> Tool:
    """Tool für einen Entry bauen."""

    async def handler(arguments: dict[str, Any]) -> ToolResult:
        try:
            check_keys(arguments, ("limit",))
            limit = get_int(arguments, "limit", default=AUDIT_LOG_DEFAULT_LIMIT, minimum=1, maximum=AUDIT_LOG_MAX_LIMIT)
        except ArgumentError as err:
            return tool_error(err.message, code=err.code)
        entries = context.audit.latest(limit)
        retention = context.options().get(CONF_AUDIT_RETENTION_DAYS, DEFAULT_AUDIT_RETENTION_DAYS)
        limit_per_day = delete_limit(context.options())
        return json_result(
            {
                "count": len(entries),
                "total": len(context.audit),
                "retention_days": retention,
                # D32: heute gelöschte Elemente und Tageslimit (None = ohne)
                "deleted_today": context.deletes.used(),
                "max_delete_per_day": limit_per_day or None,
                "entries": entries,
            },
            audit={"count": len(entries)},
        )

    return Tool(
        name=NAME,
        title="Read OneDrive MCP audit log",
        description=DESCRIPTION,
        input_schema=INPUT_SCHEMA,
        level=Permission.READ,
        handler=handler,
    )


SPEC: Final = ToolSpec(name=NAME, level=Permission.READ, build=build)
