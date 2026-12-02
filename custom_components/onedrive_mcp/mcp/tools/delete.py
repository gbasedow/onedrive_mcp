"""``onedrive_delete`` (DELETE, M5): Datei oder Ordner in den OneDrive-Papierkorb legen.

Standardmäßig aus (D10) und in zwei Schritten wie die ändernden Tools (D27, ``two_step.run_two_step``):

* **Nur Papierkorb** (D30): ``DELETE /me/drive/items/{id}`` – das Element bleibt bei Microsoft wiederherstellbar.
  Endgültiges Löschen (``permanentDelete``) wird nicht angeboten.
* **Gesperrt** (D30): die OneDrive-Wurzel und Microsofts Spezialordner selbst (Facette ``specialFolder``: Dokumente,
  Bilder, Eigene Aufnahmen, Apps …); Dateien darin bleiben löschbar.
* **Ordner mit Inhalt** (D31): erlaubt. Die Vorschau zählt den Inhalt über alle Ebenen (bis 1000 Elemente bzw.
  200 aufgelistete Ordner, darüber „mehr als“), nennt Gesamtgröße und die ersten 20 Namen. Der Code ist an Element-ID,
  eTag und Zählung gebunden: Ändert sich bis zur Bestätigung etwas, gibt es ``changed_since_preview`` statt Löschen.
  Zwischen Plan und Löschen schützt ``If-Match`` mit dem eTag (Graph 412 -> nichts gelöscht).
* **Tageslimit** (D32): Option ``max_delete_per_day`` (0 = ohne, Standard). Gezählt wird jedes Element, ein Ordner mit
  seinem Inhalt; ist ein Limit gesetzt und der Inhalt nicht vollständig gezählt, wird abgelehnt.
* **Audit-Log** (D33): Pfad, Anzahl, Element-ID (für ein späteres Wiederherstellen).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Final

from ...audit import clean_text
from ...client.graph import GraphClient, GraphError, children_by_id_url
from ...const import DELETE_COUNT_MAX_ITEMS, DELETE_COUNT_MAX_LISTINGS, DELETE_PREVIEW_NAMES, Permission
from ...limits import delete_limit
from ..protocol import Tool, ToolResult
from ..registry import ToolContext, ToolSpec
from .common import (
    ITEM_SELECT,
    MAX_NAME_CHARS,
    ArgumentError,
    check_keys,
    collect,
    get_path,
    item_summary,
    lookup_item,
    tool_error,
)
from .two_step import TOKEN_SCHEMA, TWO_STEP, Plan, id_url, run_two_step, summary_with_path

NAME: Final = "onedrive_delete"
# eTag für If-Match, specialFolder/root für die Sperren.
# parentReference: ID des Elternordners für onedrive_restore (D45).
DELETE_SELECT: Final = f"{ITEM_SELECT},eTag,specialFolder,root,parentReference"
CHILD_SELECT: Final = "id,name,size,folder,file"


@dataclass(slots=True)
class Contents:
    """Inhalt eines Ordners über alle Ebenen, höchstens bis zu den Zählgrenzen."""

    files: int = 0
    folders: int = 0
    complete: bool = True
    first: list[str] = field(default_factory=list)

    @property
    def items(self) -> int:
        """Gezählte Dateien und Ordner (ohne den Ordner selbst)."""
        return self.files + self.folders


def _child(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict) or not isinstance(raw.get("name"), str) or not isinstance(raw.get("id"), str):
        return None
    return raw


def _child_count(raw: dict[str, Any]) -> int | None:
    folder = raw.get("folder")
    count = folder.get("childCount") if isinstance(folder, dict) else None
    return count if isinstance(count, int) and not isinstance(count, bool) else None


async def count_contents(graph: GraphClient, folder_id: str) -> Contents:
    """Inhalt zählen (Breitensuche über die IDs, D31). Stoppt bei mehr als ``DELETE_COUNT_MAX_ITEMS`` Elementen oder
    ``DELETE_COUNT_MAX_LISTINGS`` aufgelisteten Ordnern; dann ``complete=False``. Leere Ordner (``childCount`` 0) werden
    nicht aufgelistet."""
    contents = Contents()
    queue: list[tuple[str, str]] = [(folder_id, "")]
    listings = 0
    while queue:
        if listings >= DELETE_COUNT_MAX_LISTINGS:
            contents.complete = False
            break
        current_id, prefix = queue.pop(0)
        url = children_by_id_url(current_id)
        if url is None:
            raise GraphError("invalid_response", "Microsoft Graph returned an item without a usable id")
        listings += 1
        # Höchstens ein Element über der Grenze holen: Ist es da, wird ``complete=False`` (eine gekürzte Seite heißt
        # genau das, deshalb wird ``truncated`` nicht gebraucht).
        remaining = DELETE_COUNT_MAX_ITEMS - contents.items
        children, _truncated = await collect(graph, url, limit=remaining + 1, select=CHILD_SELECT, convert=_child)
        for raw in children:
            if contents.items >= DELETE_COUNT_MAX_ITEMS:
                contents.complete = False
                return contents
            name = clean_text(raw["name"], MAX_NAME_CHARS)
            relative = f"{prefix}/{name}" if prefix else name
            if len(contents.first) < DELETE_PREVIEW_NAMES:
                contents.first.append(relative)
            if isinstance(raw.get("folder"), dict):
                contents.folders += 1
                if _child_count(raw) != 0:
                    queue.append((str(raw["id"]), relative))
            else:
                contents.files += 1
    return contents


def _protected(item: dict[str, Any], path: str) -> None:
    """Wurzel und Spezialordner selbst sind gesperrt (D30)."""
    if path == "/" or isinstance(item.get("root"), dict):
        raise ArgumentError("The OneDrive root cannot be deleted", code="protected_item", path=path)
    special = item.get("specialFolder")
    if isinstance(special, dict):
        kind = clean_text(str(special.get("name", "")), 40) or "special folder"
        raise ArgumentError(
            f"{path} is a special OneDrive folder ({kind}) and cannot be deleted; files inside it can be",
            code="protected_item",
            path=path,
        )


def _check_limit(context: ToolContext, path: str, count: int, *, complete: bool) -> dict[str, int] | None:
    """Tageslimit (D32); gibt die Angaben für die Vorschau zurück (None ohne Limit) oder wirft ``daily_delete_limit``.

    Bei nicht vollständiger Zählung ist ``count`` eine Untergrenze (Ordner plus gezählte Elemente).
    """
    limit = delete_limit(context.options())
    if limit == 0:
        return None
    used = context.deletes.used()
    remaining = max(0, limit - used)
    if not complete:
        raise ArgumentError(
            f"{path} holds more than {count - 1} items, more than can be counted for the daily delete limit "
            f"({limit} items per day, {remaining} left today); delete its subfolders one by one or change the limit",
            code="daily_delete_limit",
            path=path,
            audit={"count": count},  # D37: wie viele Elemente es gewesen wären
        )
    if count > remaining:
        raise ArgumentError(
            f"Deleting {path} would move {count} items to the recycle bin, but the daily delete limit set in the "
            f"integration options allows only {remaining} more today (limit {limit})",
            code="daily_delete_limit",
            path=path,
            audit={"count": count},  # D37: wie viele Elemente es gewesen wären
        )
    return {"limit": limit, "used_today": used, "remaining_after": remaining - count}


def build(context: ToolContext) -> Tool:
    """Tool für einen Entry bauen."""

    async def handler(arguments: dict[str, Any]) -> ToolResult:
        try:
            check_keys(arguments, ("path", "confirm_token"))
            path = get_path(arguments)
            if path == "/":
                raise ArgumentError("The OneDrive root cannot be deleted", code="protected_item", path=path)
        except ArgumentError as err:
            return tool_error(err.message, code=err.code, path=err.path if err.path is not None else arguments.get("path"))

        async def plan() -> Plan:
            item, _ = await lookup_item(context.graph, path, DELETE_SELECT)
            _protected(item, path)
            etag = item.get("eTag")
            item_id = item.get("id")
            if not isinstance(etag, str) or not etag or not isinstance(item_id, str):
                raise GraphError("invalid_response", "Microsoft Graph returned an item without id or eTag")
            url = id_url(item)
            summary = item_summary(item) or {}
            contents = await count_contents(context.graph, item_id) if isinstance(item.get("folder"), dict) else None
            count = 1 + (contents.items if contents is not None else 0)
            complete = contents is None or contents.complete
            limit_info = _check_limit(context, path, count, complete=complete)
            preview: dict[str, Any] = {
                "action": "delete",
                "path": path,
                "type": summary.get("type"),
                "size": summary.get("size"),
                "modified": summary.get("modified"),
                "to": "recycle_bin",
                "count": count,
                "count_complete": complete,
            }
            if contents is not None:
                preview["contents"] = {
                    "files": contents.files,
                    "folders": contents.folders,
                    "complete": contents.complete,
                    "first": contents.first,
                }
            if limit_info is not None:
                preview["daily_limit"] = limit_info

            async def execute() -> dict[str, Any]:
                # Unmittelbar vor dem Löschen erneut prüfen und vormerken (kein await dazwischen): zwei gleichzeitige
                # Aufrufe können das Limit so nicht gemeinsam überschreiten.
                _check_limit(context, path, count, complete=complete)
                context.deletes.add(count)
                try:
                    await context.graph.delete(url, if_match=etag)
                except GraphError as err:
                    if err.status is not None:  # Graph hat eindeutig abgelehnt: nichts gelöscht, Vormerkung zurück
                        context.deletes.add(-count)
                    raise
                return {"deleted": summary_with_path(item, path), "to": "recycle_bin", "count": count, "count_complete": complete}

            # D31: Der Code gilt nur für genau diesen Stand (gleiche ID, eTag und Zählung wie in der Vorschau).
            state = {"id": item_id, "etag": etag, "count": count, "complete": complete}
            # D45: Graph stellt nur in den ursprünglichen Ordner wieder her; seine ID braucht onedrive_restore zur Prüfung.
            parent = item.get("parentReference")
            parent_id = parent.get("id") if isinstance(parent, dict) else None
            audit = {"path": path, "count": count, "item_id": item_id, "parent_id": parent_id}
            return Plan(preview, execute, audit, state)

        return await run_two_step(context, NAME, arguments, {"path": path}, plan)

    return Tool(
        name=NAME,
        title="Delete OneDrive item (to recycle bin)",
        description=(
            "Move a file or folder (with everything in it) to the OneDrive recycle bin, from where the person can restore "
            "it. The preview shows what would be deleted, for folders the number of files and folders in it and the "
            "first names. The OneDrive root and special folders (Documents, Pictures, …) cannot be deleted. "
            f"{TWO_STEP}"
        ),
        input_schema={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Path of the file or folder to delete."},
                "confirm_token": TOKEN_SCHEMA,
            },
            "required": ["path"],
            "additionalProperties": False,
        },
        level=Permission.DELETE,
        handler=handler,
    )


SPEC: Final = ToolSpec(name=NAME, level=Permission.DELETE, build=build, confirmable=True)
