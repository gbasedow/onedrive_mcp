"""Tool-Katalog: alle Tools, Standard-Schalter (D10) und Filter je Entry; jeder Aufruf geht ins Audit-Log (D14).

Der Katalog ist statisch (``TOOL_SPECS``), damit Name und Stufe auch ohne geladenen Entry bekannt sind (Options-Flow).
Die Tool-Objekte werden je Entry aus einem :class:`ToolContext` gebaut.
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from ..audit import AuditLog
from ..confirm import ConfirmTokens
from ..const import CONF_ENABLED_TOOLS, CONF_TOOLS_WITHOUT_CONFIRMATION, Permission
from ..direct_upload import UploadTokens
from ..limits import DeleteCounter
from .protocol import REQUEST_USER, Tool, ToolResult

if TYPE_CHECKING:
    from ..client.graph import GraphClient

_LOGGER = logging.getLogger(__name__)

type Executor = Callable[..., Awaitable[Any]]


async def _run_inline(target: Callable[..., Any], *args: Any) -> Any:
    return target(*args)


@dataclass(frozen=True, slots=True)
class ToolContext:
    """Was ein Tool nutzen darf; wächst mit den Meilensteinen."""

    graph: GraphClient
    audit: AuditLog
    # Aktuelle Entry-Optionen; je Aufruf gelesen, damit Änderungen ohne Neuladen wirken.
    options: Callable[[], Mapping[str, Any]] = field(default=dict)
    # Führt blockierende Arbeit (PDF-Text) außerhalb der Event-Loop aus; in HA: hass.async_add_executor_job.
    # Ohne Home Assistant (Tests): direkt ausführen.
    executor: Executor = _run_inline
    # Bestätigungscodes (D27); Schlüssel nur im Speicher.
    tokens: ConfirmTokens = field(default_factory=ConfirmTokens)
    # Zähler des Tageslimits für onedrive_delete (D32); in HA mit dem Audit-Log gespeichert.
    deletes: DeleteCounter = field(default_factory=DeleteCounter)
    # Offene Upload-Tokens für den Direkt-Upload (M8, D46); nur im Speicher, geteilt mit dem Upload-Endpunkt.
    uploads: UploadTokens = field(default_factory=UploadTokens)
    # Externe Adresse des Upload-Endpunkts dieses Entries; None, wenn HA keine kennt.
    upload_url: Callable[[], str | None] = field(default=lambda: None)


@dataclass(frozen=True, slots=True)
class ToolSpec:
    """Statische Beschreibung eines Tools."""

    name: str
    level: Permission
    build: Callable[[ToolContext], Tool]
    # Zwei Schritte (Vorschau + Bestätigungscode), außer in ``tools_without_confirmation`` gewählt (D8).
    confirmable: bool = False


# D52 (1.3.0): umbenannte Tools; gespeicherte Optionen mit alten Namen gelten unter dem neuen Namen weiter.
RENAMED_TOOLS: dict[str, str] = {
    "onedrive_upload": "onedrive_write_file",
    "onedrive_request_upload_token": "onedrive_upload_local_file",
}


def current_tool_names(names: Iterable[Any]) -> list[str]:
    """Namen aus den Optionen auf die aktuellen Tool-Namen abbilden (alte Namen umbenannter Tools ersetzt)."""
    result: list[str] = []
    for name in names:
        current = RENAMED_TOOLS.get(str(name), str(name))
        if current not in result:
            result.append(current)
    return result


def skips_confirmation(options: Mapping[str, Any], name: str) -> bool:
    """Ob ``name`` ohne Vorschau und Code läuft (D8); nur bestätigungspflichtige Tools können gewählt werden."""
    chosen = options.get(CONF_TOOLS_WITHOUT_CONFIRMATION)
    # Vor dem Katalog definiert: Tool-Module importieren diese Funktion; CONFIRMABLE_TOOLS wird erst beim Aufruf gelesen.
    return name in CONFIRMABLE_TOOLS and isinstance(chosen, list) and name in current_tool_names(chosen)


def _specs() -> tuple[ToolSpec, ...]:
    # Hier importiert: die Tool-Module importieren ToolContext/ToolSpec aus diesem Modul.
    from .tools import audit_log, delete, direct_upload, download, list_folder, organize, restore, search  # noqa: PLC0415

    return (
        list_folder.SPEC,
        search.SPEC,
        download.SPEC,
        audit_log.SPEC,
        *organize.SPECS,
        delete.SPEC,
        restore.SPEC,
        direct_upload.SPEC,
    )


TOOL_SPECS: tuple[ToolSpec, ...] = _specs()
TOOL_NAMES: frozenset[str] = frozenset(spec.name for spec in TOOL_SPECS)
CONFIRMABLE_TOOLS: tuple[str, ...] = tuple(spec.name for spec in TOOL_SPECS if spec.confirmable)


def default_enabled_tools() -> list[str]:
    """Standard: alle Tools der Stufe READ an, alles andere aus (D10)."""
    return [spec.name for spec in TOOL_SPECS if spec.level is Permission.READ]


def enabled_tool_names(options: Mapping[str, Any]) -> frozenset[str]:
    """In den Optionen eingeschaltete Tools; unbekannte Namen werden ignoriert. Ohne Auswahl gilt der Standard."""
    if CONF_ENABLED_TOOLS not in options:
        return frozenset(default_enabled_tools())
    chosen = options[CONF_ENABLED_TOOLS]
    if not isinstance(chosen, list):
        return frozenset(default_enabled_tools())
    return frozenset(current_tool_names(chosen)) & TOOL_NAMES


def _audited(tool: Tool, audit: AuditLog) -> Tool:
    """Jeden Aufruf festhalten: Ergebnis, Fehler, interner Fehler, Abbruch (auch durch das Zeitlimit)."""
    inner = tool.handler

    def _record(arguments: Mapping[str, Any], facts: Mapping[str, Any]) -> None:
        try:
            audit.record(
                tool=tool.name,
                level=tool.level.value,
                outcome=str(facts.get("outcome", "ok")),
                path=facts.get("path", arguments.get("path")),
                count=facts.get("count"),
                user=REQUEST_USER.get(),
                error=facts.get("error"),
                detail=facts.get("detail"),
                target=facts.get("target"),
                replaced=facts.get("replaced"),
                raw_count=facts.get("raw_count"),
                item_id=facts.get("item_id"),
                parent_id=facts.get("parent_id"),
            )
        except Exception:
            _LOGGER.exception("Audit-Eintrag für %s konnte nicht geschrieben werden", tool.name)  # Aufruf läuft weiter

    async def handler(arguments: dict[str, Any]) -> ToolResult:
        try:
            result = await inner(arguments)
        except asyncio.CancelledError:
            _record(arguments, {"outcome": "cancelled"})
            raise
        except Exception:
            _record(arguments, {"outcome": "internal_error"})
            raise
        facts = dict(result.audit or {})
        facts.setdefault("outcome", "error" if result.is_error else "ok")
        _record(arguments, facts)
        return result

    return dataclasses.replace(tool, handler=handler)


def build_tools(context: ToolContext) -> tuple[Tool, ...]:
    """Alle Tools eines Entries in Katalogreihenfolge bauen, jedes mit Audit-Log (D14)."""
    tools = tuple(spec.build(context) for spec in TOOL_SPECS)
    for spec, tool in zip(TOOL_SPECS, tools, strict=True):
        if (tool.name, tool.level) != (spec.name, spec.level):
            raise ValueError(f"tool {tool.name} does not match its spec")
    return tuple(_audited(tool, context.audit) for tool in tools)


def enabled_tools(tools: Iterable[Tool], options: Mapping[str, Any]) -> tuple[Tool, ...]:
    """Gebaute Tools nach den Schaltern in ``options`` filtern."""
    names = enabled_tool_names(options)
    return tuple(tool for tool in tools if tool.name in names)
