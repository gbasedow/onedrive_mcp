"""Zwei-Schritt-Ablauf mit Bestätigungscode für ändernde und löschende Tools (D8, D27, D27a, D31).

Der erste Aufruf ohne ``confirm_token`` ändert nichts und liefert eine Vorschau plus Code; erst der zweite Aufruf mit
denselben Argumenten und dem Code führt aus. Der Code ist an Tool und genaue Argumente gebunden, einmalig und läuft ab
(``confirm.py``); optional zusätzlich an den Stand der Vorschau (D31). Wer ein Tool in ``tools_without_confirmation``
gewählt hat, bekommt sofort die Ausführung.

Beide Schritte prüfen den **aktuellen** Zustand (der Plan wird jedes Mal neu erstellt): Hat sich zwischen Vorschau und
Bestätigung etwas geändert, gibt es einen Fehler statt einer anderen Aktion als gezeigt.

Bis 0.4.0 lag das in ``organize.py`` und wurde von ``delete.py`` über private Namen importiert (M6, D37).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Final

from ...client.graph import GraphError, item_by_id_url
from ...confirm import InvalidTokenError, StateChangedError
from ..protocol import ToolResult
from ..registry import ToolContext, skips_confirmation
from .common import ArgumentError, item_summary, json_result, tool_error

MAX_TOKEN_CHARS: Final = 1000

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


def _error(err: ArgumentError | GraphError, path: Any, error_audit: Mapping[str, Any]) -> ToolResult:
    """Fehlerergebnis; zusätzliche Audit-Fakten des Aufrufs (z. B. ``target``) und des Fehlers (z. B. ``count``)."""
    facts = {**error_audit, **(err.audit if isinstance(err, ArgumentError) else {})}
    return tool_error(err.message, code=err.code, path=path, audit=facts)


async def run_two_step(
    context: ToolContext,
    name: str,
    arguments: dict[str, Any],
    params: dict[str, Any],
    plan_fn: Callable[[], Awaitable[Plan]],
    *,
    error_audit: Mapping[str, Any] | None = None,
) -> ToolResult:
    """Gemeinsamer Ablauf: Plan erstellen -> Vorschau mit Code, oder Code prüfen -> Plan -> ausführen.

    Ein mitgegebener Code wird schon **vor** dem Plan geprüft (D27a), damit ein ungültiger, abgelaufener oder schon
    benutzter Code immer als solcher gemeldet wird (und nicht z. B. als „nicht gefunden“, weil die Quelle schon
    verschoben ist). Verbraucht wird er erst nach dem Plan, unmittelbar vor der Ausführung.

    ``error_audit``: inhaltsfreie Fakten, die jeder Fehler dieses Aufrufs im Audit-Log tragen soll (z. B. das Ziel
    beim Verschieben, D37).
    """
    # Erst im Fehlerfall gelesen: Ein Tool kann darin während des Plans Fakten ergänzen (z. B. ``target``, M7).
    extra: Mapping[str, Any] = error_audit if error_audit is not None else {}
    skip = skips_confirmation(context.options(), name)
    try:
        token = _checked_token(context, name, arguments, params, skip=skip)
        plan = await plan_fn()
    except ArgumentError as err:
        return _error(err, err.path if err.path is not None else params.get("path"), extra)
    except GraphError as err:
        return _error(err, params.get("path"), extra)

    if not skip and token is None:
        token = context.tokens.issue(name, params, plan.state)
        payload = {"preview": plan.preview, "confirm_token": token, "expires_in_seconds": context.tokens.ttl}
        return json_result(payload, audit={**plan.audit, "outcome": "preview"})
    try:
        if not skip:
            _consume(context, name, token or "", params, plan)
        result = await plan.execute()
    except (ArgumentError, GraphError) as err:
        return _error(err, plan.audit.get("path"), extra)
    confirmation = "skipped" if skip else "code"
    return json_result(
        {**result, "confirmation": confirmation},
        audit={**plan.audit, "detail": "confirmation_skipped" if skip else "confirmed_by_code"},
    )


def summary_with_path(raw: dict[str, Any], path: str) -> dict[str, Any]:
    """Eintragsform eines Elements mit dem Pfad, unter dem das Tool es anspricht."""
    return {"path": path, **(item_summary(raw) or {})}


def id_url(raw: dict[str, Any]) -> Any:
    """Adresse des Elements über seine ID (D26, D30); Fehler, wenn Graph keine brauchbare ID liefert."""
    item_id = raw.get("id")
    url = item_by_id_url(item_id) if isinstance(item_id, str) else None
    if url is None:
        raise GraphError("invalid_response", "Microsoft Graph returned an item without a usable id")
    return url
