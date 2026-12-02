"""``onedrive_restore`` (ORGANIZE, M7): ein Element aus dem OneDrive-Papierkorb wiederherstellen.

Standardmäßig aus (D10), in zwei Schritten mit Bestätigungscode (D8, D27, ``two_step.run_two_step``). Grundlage
(Microsoft-Doku, D38): ``POST /me/drive/items/{id}/restore``, laut Microsoft nur bei OneDrive Personal.

Was Graph tatsächlich tut (Live-Tests 0.6.0–0.6.2, D43–D45), anders als dokumentiert:

* Elemente im Papierkorb liefert Graph über die ID nicht, auch nicht mit ``includeDeletedItems=true`` (404).
* ``POST …/restore`` ignoriert den Body (``parentReference`` und ``name``): Das Element kommt **immer in seinen
  ursprünglichen Ordner unter seinem ursprünglichen Namen** zurück. Ist der Name dort vergeben, benennt Graph das
  **vorhandene** Element um (``Name(1)``), ohne Fehler.

Deshalb:

* **Adressierung** (D39): über die Element-ID (``item_id`` aus ``onedrive_get_audit_log``). Liegt das Element nicht im
  Papierkorb (Graph findet es normal), gibt es ``not_in_recycle_bin``.
* **Ursprünglicher Ordner** (D45): über die ID, die ``onedrive_delete`` seit 0.6.3 im Löscheintrag speichert
  (``parent_id``), sonst über ``parentReference`` von Graph, falls Graph das Element doch meldet. Ohne beides:
  ``original_folder_unknown`` (im OneDrive-Web wiederherstellen). Der Ordner muss vorhanden, nicht gelöscht und noch
  unter demselben Pfad sein wie beim Löschen (sonst ``original_folder_missing`` bzw. ``original_folder_moved`` – wie
  Graph dann verfährt, ist nicht geklärt).
* **Konflikte** (D45): Der ursprüngliche Name muss im ursprünglichen Ordner frei sein, sonst ``conflict`` – dagegen
  helfen weder ``destination`` noch ``new_name``. Nie ersetzen, nie etwas anderes umbenennen, keine Ordner anlegen.
* **destination/new_name** (D45): Nach dem Wiederherstellen wird das Element per ``PATCH`` verschoben bzw. umbenannt
  (Graph lehnt dabei einen vergebenen Namen ab); der Name am Endziel wird vorher geprüft. Scheitert das, nennt der Fehler
  den Ort, an dem das Element wiederhergestellt wurde.
* **Bindung** (D41, D45): Der Code gilt nur für denselben Stand (Element-ID, eTag falls geliefert, ursprünglicher
  Ordner, Zielordner, Namen, Zeit des Löscheintrags).
* **Tageszähler** (D41): ``deleted_today`` bleibt unverändert; kein eigenes Limit.
* **Audit-Log** (D41, D44): ``item_id``, ``path`` (ursprünglicher Pfad, falls bekannt), ``target`` (tatsächlicher Pfad
  nach der Ausführung), ``count``.
"""

from __future__ import annotations

from typing import Any, Final

from ...audit import MAX_PATH_CHARS as AUDIT_PATH_CHARS
from ...audit import clean_text
from ...client.graph import GraphError, InvalidPathError, item_by_id_url, item_restore_url, normalize_path
from ...const import Permission
from ..protocol import Tool, ToolResult
from ..registry import ToolContext, ToolSpec
from .common import (
    ITEM_SELECT,
    MAX_NAME_CHARS,
    ArgumentError,
    check_keys,
    exists_at,
    item_path,
    item_summary,
    join_path,
    lookup_item,
    parent_path,
    path_key,
    single_name,
    tool_error,
)
from .delete import NAME as DELETE_NAME
from .two_step import TOKEN_SCHEMA, TWO_STEP, Plan, id_url, run_two_step, summary_with_path

NAME: Final = "onedrive_restore"
# deleted: liegt im Papierkorb; eTag: Bindung des Codes; parentReference: ursprünglicher Ordner, falls Graph ihn nennt.
RESTORE_SELECT: Final = f"{ITEM_SELECT},parentReference,deleted,eTag"
FOLDER_SELECT: Final = f"{ITEM_SELECT},parentReference,deleted,root"

NOT_IN_BIN_MESSAGE: Final = (
    "No item with this item_id is in the OneDrive recycle bin (it may have been restored, permanently deleted, or removed "
    "when the recycle bin was emptied)"
)
# D43: Graph meldet das Element nicht, und es gibt keinen Löscheintrag, auf den sich die Vorschau stützen könnte.
NOT_REPORTED_MESSAGE: Final = (
    f"{NOT_IN_BIN_MESSAGE}. OneDrive does not report items in the recycle bin by item_id, so only items deleted with "
    "onedrive_delete (listed in onedrive_get_audit_log) can be restored here; restore others in the OneDrive website"
)
# D45: OneDrive stellt nur in den ursprünglichen Ordner wieder her; ohne dessen ID lässt sich der Konflikt nicht prüfen.
UNKNOWN_FOLDER_MESSAGE: Final = (
    "The original folder of this item is not known (it was deleted before version 0.6.3 of this integration or outside "
    "it). OneDrive always restores items into their original folder, so restore it in the OneDrive website"
)
ONLY_ORIGINAL: Final = "OneDrive restores items only into their original folder under their original name"


def _item_id(arguments: dict[str, Any]) -> str:
    raw = arguments.get("item_id")
    if not isinstance(raw, str) or not raw.strip():
        raise ArgumentError("item_id is required (the item_id of the onedrive_delete entry in onedrive_get_audit_log)")
    item_id = raw.strip()
    if item_restore_url(item_id) is None:
        raise ArgumentError("item_id has an unexpected format; use the item_id from onedrive_get_audit_log", code="invalid_item_id")
    return item_id


def _destination(arguments: dict[str, Any]) -> str | None:
    raw = arguments.get("destination")
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise ArgumentError("destination must be a folder path")
    try:
        return normalize_path(raw)
    except InvalidPathError as err:
        raise ArgumentError(f"Invalid destination: {err}", code="invalid_path") from err


def _original_path(entry: dict[str, Any] | None) -> str | None:
    """Pfad aus dem Löscheintrag; None, wenn keiner da ist oder er nicht (mehr) gültig ist (z. B. gekürzt)."""
    path = entry.get("path") if entry is not None else None
    if not isinstance(path, str):
        return None
    if len(path) >= AUDIT_PATH_CHARS and path.endswith("\N{HORIZONTAL ELLIPSIS}"):
        return None  # vom Audit-Log gekürzt (clean_text), also nicht der echte Pfad
    try:
        normalized = normalize_path(path)
    except InvalidPathError:
        return None
    return normalized if normalized != "/" else None


async def _deleted_item(context: ToolContext, item_id: str) -> dict[str, Any] | None:
    """Das Element im Papierkorb; Fehler, wenn es nachweislich nicht dort liegt; None, wenn Graph es auch mit
    ``includeDeletedItems=true`` nicht liefert (im Live-Test der Normalfall, D43)."""
    url = item_by_id_url(item_id)
    if url is None:  # durch _item_id ausgeschlossen
        raise ArgumentError("item_id has an unexpected format", code="invalid_item_id")
    try:
        live = await context.graph.get_json(url, {"$select": RESTORE_SELECT})
    except GraphError as err:
        if err.code != "not_found":
            raise
    else:
        if not isinstance(live.get("deleted"), dict):
            where = item_path(live, str(live.get("name", "")))
            raise ArgumentError(
                "This item is not in the recycle bin" + (f"; it is at {where}" if where else ""),
                code="not_in_recycle_bin",
            )
        return live
    try:
        return await context.graph.get_json(url, {"$select": RESTORE_SELECT, "includeDeletedItems": "true"})
    except GraphError as err:
        if err.code == "not_found":
            return None
        raise


async def _folder_at(context: ToolContext, path: str) -> dict[str, Any]:
    """Vorhandener Ordner unter ``path`` (für ``destination``)."""
    try:
        folder, _ = await lookup_item(context.graph, path, FOLDER_SELECT)
    except GraphError as err:
        if err.code == "not_found":
            raise ArgumentError(f"{path} does not exist", code="not_found") from err
        raise
    if not isinstance(folder.get("folder"), dict) or isinstance(folder.get("deleted"), dict):
        raise ArgumentError(f"{path} is not a folder", code="not_a_folder")
    return folder


def _parent_id(entry: dict[str, Any] | None, item: dict[str, Any]) -> tuple[str | None, str]:
    """ID des ursprünglichen Ordners und Herkunft: aus dem Löscheintrag (seit 0.6.3), sonst von Graph (D45)."""
    logged = entry.get("parent_id") if entry is not None else None
    if isinstance(logged, str) and logged:
        return logged, "audit_log"
    parent = item.get("parentReference")
    graph_id = parent.get("id") if isinstance(parent, dict) else None
    return (graph_id if isinstance(graph_id, str) and graph_id else None), "graph"


def _original_missing(folder: str | None) -> ArgumentError:
    where = f"The original folder {folder}" if folder else "The original folder of this item"
    return ArgumentError(
        f"{where} no longer exists or is in the recycle bin itself; restore that folder first ({ONLY_ORIGINAL})",
        code="original_folder_missing",
    )


async def _original_folder(context: ToolContext, parent_id: str | None, original: str | None) -> tuple[str, str]:
    """ID und heutiger Pfad des ursprünglichen Ordners; Fehler, wenn er unbekannt, weg oder verschoben ist (D45)."""
    url = item_by_id_url(parent_id) if parent_id is not None else None
    if parent_id is None or url is None:
        raise ArgumentError(UNKNOWN_FOLDER_MESSAGE, code="original_folder_unknown")
    then = parent_path(original) if original is not None else None
    try:
        folder = await context.graph.get_json(url, {"$select": FOLDER_SELECT})
    except GraphError as err:
        if err.code == "not_found":
            raise _original_missing(then) from err
        raise
    if not isinstance(folder.get("folder"), dict) or isinstance(folder.get("deleted"), dict):
        raise _original_missing(then)
    path = "/" if isinstance(folder.get("root"), dict) else item_path(folder, str(folder.get("name", "")))
    if path is None:
        raise ArgumentError(UNKNOWN_FOLDER_MESSAGE, code="original_folder_unknown")
    if then is not None and path_key(path) != path_key(then):
        # Wie Graph wiederherstellt, wenn der Ordner verschoben/umbenannt wurde, ist nicht geklärt (D45).
        raise ArgumentError(
            f"The original folder {then} was moved or renamed to {path} since the deletion; restore the item in the OneDrive website",
            code="original_folder_moved",
        )
    return parent_id, path


def _restored_name(graph_name: Any, original: str | None) -> str:
    """Name, unter dem Graph wiederherstellt (D44): der Name von Graph, sonst der letzte Teil des ursprünglichen Pfads."""
    if isinstance(graph_name, str) and graph_name:
        return graph_name
    if original is not None:
        return original.rpartition("/")[2]
    raise GraphError("invalid_response", "Microsoft Graph returned an item without name")


async def _check_free(context: ToolContext, restored_path: str, target: str, facts: dict[str, Any]) -> None:
    """Der ursprüngliche Name muss im ursprünglichen Ordner frei sein, sonst benennt Graph das vorhandene Element um;
    ein abweichendes Endziel (``destination``/``new_name``) muss ebenfalls frei sein (D45)."""
    facts["target"] = restored_path
    if await exists_at(context.graph, restored_path) is not None:
        message = f"{restored_path} already exists; {ONLY_ORIGINAL}, so rename or move that item first"
        raise ArgumentError(message, code="conflict", audit={"target": restored_path})
    facts["target"] = target
    if path_key(target) != path_key(restored_path) and await exists_at(context.graph, target) is not None:
        message = f"{target} already exists; give another new_name or destination"
        raise ArgumentError(message, code="conflict", audit={"target": target})


def _actual_path(raw: dict[str, Any], planned: str) -> str:
    """Pfad laut Graphs Antwort; ohne ``parentReference.path`` der geplante Ordner mit dem Namen aus der Antwort."""
    name = raw.get("name")
    if not isinstance(name, str) or not name:
        return planned
    return item_path(raw, name) or join_path(parent_path(planned), name)


async def _restore(context: ToolContext, item_id: str, *, origin: tuple[str, str], final: tuple[str, str]) -> tuple[dict[str, Any], str]:
    """Wiederherstellen (Graph: ursprünglicher Ordner und Name), danach ggf. verschieben/umbenennen (D45).

    ``origin`` = (Ordner-ID, Pfad nach dem Wiederherstellen), ``final`` = (Zielordner-ID, Endpfad).
    """
    restore_url = item_restore_url(item_id)
    if restore_url is None:  # durch _item_id ausgeschlossen
        raise ArgumentError("item_id has an unexpected format", code="invalid_item_id")
    origin_id, restored_path = origin
    folder_id, target = final
    try:
        # parentReference nur als Hinweis: Graph ignoriert den Body (D45).
        restored = await context.graph.send_json("POST", restore_url, {"parentReference": {"id": origin_id}})
    except GraphError as err:
        if err.code == "not_found":  # nicht (mehr) im Papierkorb
            raise ArgumentError(NOT_IN_BIN_MESSAGE, code="not_found") from err
        raise
    path = _actual_path(restored, restored_path)
    change: dict[str, Any] = {}
    if folder_id != origin_id:
        change["parentReference"] = {"id": folder_id}
    # Umbenannt wird nur auf Wunsch (new_name); einen von Graph abweichend gemeldeten Namen lässt das Tool stehen.
    new_name = target.rpartition("/")[2]
    if new_name != restored_path.rpartition("/")[2] and restored.get("name") != new_name:
        change["name"] = new_name
    if not change:
        return restored, path
    try:
        changed = await context.graph.send_json("PATCH", id_url(restored), change)
    except GraphError as err:
        # Wiederhergestellt, aber nicht verschoben/umbenannt: tatsächlichen Ort nennen (Antwort und Audit-Log).
        raise ArgumentError(
            f"Restored to {path}, but moving or renaming it to {target} failed: {err.message}", code=err.code, audit={"target": path}
        ) from err
    return changed, _actual_path(changed, target)


def build(context: ToolContext) -> Tool:
    """Tool für einen Entry bauen."""

    async def handler(arguments: dict[str, Any]) -> ToolResult:
        try:
            check_keys(arguments, ("item_id", "destination", "new_name", "confirm_token"))
            item_id = _item_id(arguments)
            destination = _destination(arguments)
            new_name = single_name(arguments, "new_name") if arguments.get("new_name") is not None else None
        except ArgumentError as err:
            return tool_error(err.message, code=err.code, path=err.path)
        # Inhaltsfreie Fakten für jeden Fehler dieses Aufrufs (D41).
        facts: dict[str, Any] = {"item_id": item_id}

        async def plan() -> Plan:
            # Löscheintrag zuerst: Auch ein früher Fehler nennt so den ursprünglichen Pfad (D41, D43).
            entry = context.audit.last_with_item(tool=DELETE_NAME, outcome="ok", item_id=item_id)
            original = _original_path(entry)
            facts["path"] = original
            found = await _deleted_item(context, item_id)
            if found is None and original is None:
                raise ArgumentError(NOT_REPORTED_MESSAGE, code="not_found")
            # D43: Meldet Graph das Element nicht, stützen sich Vorschau und Prüfungen auf den Löscheintrag.
            item: dict[str, Any] = found if found is not None else {}
            graph_name = item.get("name") if found is not None else (original or "").rpartition("/")[2]
            parent_id, source = _parent_id(entry, item)
            origin_id, origin_path = await _original_folder(context, parent_id, original)
            restored_name = _restored_name(graph_name, original)
            restored_path = join_path(origin_path, restored_name)
            if destination is not None:
                dest = await _folder_at(context, destination)
                folder_id, folder_path = dest.get("id"), destination
                if not isinstance(folder_id, str) or not folder_id:
                    raise GraphError("invalid_response", "Microsoft Graph returned a folder without id")
            else:
                folder_id, folder_path = origin_id, origin_path
            name = new_name if new_name is not None else restored_name
            target = join_path(folder_path, name)
            await _check_free(context, restored_path, target, facts)

            summary = item_summary(item) or {}
            deleted_at = entry.get("time") if entry is not None else None
            logged = entry.get("count") if entry is not None else None
            if isinstance(logged, int) and not isinstance(logged, bool):
                count: int | None = logged
            else:  # ohne Löscheintrag: Datei 1, Ordnerinhalt unbekannt
                count = 1 if summary.get("type") == "file" else None
            preview: dict[str, Any] = {
                "action": "restore",
                "item_id": item_id,
                "name": clean_text(str(graph_name), MAX_NAME_CHARS) if isinstance(graph_name, str) else None,
                "type": summary.get("type"),
                "size": summary.get("size"),
                "deleted_path": original,
                "deleted_at": deleted_at,
                "count": count,
                # D45: OneDrive stellt hier wieder her; ein anderes Ziel wird danach angesteuert.
                "restored_at": restored_path,
                "to": target,
                "target_from": "destination" if destination is not None else source,
                # D43: "graph" = Graph hat das Element im Papierkorb gemeldet, "audit_log" = nur der Löscheintrag.
                "item_from": "graph" if found is not None else "audit_log",
            }
            audit = {"path": original, "item_id": item_id, "target": target, "count": count}

            async def execute() -> dict[str, Any]:
                restored, path = await _restore(context, item_id, origin=(origin_id, restored_path), final=(folder_id, target))
                audit["target"] = path  # D44: tatsächlicher Pfad (run_two_step liest das Audit erst nach execute)
                return {"restored": summary_with_path(restored, path), "from": "recycle_bin", "to": path}

            # D41, D45: Der Code gilt nur für genau diesen Stand.
            state = {
                "id": item_id,
                "etag": item.get("eTag"),
                "origin": origin_id,
                "folder": folder_id,
                "restored": restored_path,  # enthält den ursprünglichen Namen; new_name ist über die Argumente gebunden
                "deleted_at": deleted_at,
            }
            return Plan(preview, execute, audit, state)

        params = {"item_id": item_id, "destination": destination, "new_name": new_name}
        return await run_two_step(context, NAME, arguments, params, plan, error_audit=facts)

    return Tool(
        name=NAME,
        title="Restore OneDrive item from the recycle bin",
        description=(
            "Restore a file or folder from the OneDrive recycle bin by its item_id (from onedrive_delete entries in "
            "onedrive_get_audit_log; items in the recycle bin have no path). Without destination it goes back to its "
            "original folder; with destination into that existing folder; new_name restores it under another name. "
            "Nothing is replaced: if the name is taken or the original folder no longer exists, the call fails with a "
            f"hint. {TWO_STEP}"
        ),
        input_schema={
            "type": "object",
            "properties": {
                "item_id": {"type": "string", "description": "item_id of the deleted item (from onedrive_get_audit_log)."},
                "destination": {
                    "type": "string",
                    "description": 'Optional existing target folder, e.g. "/Archive" ("/" is the root). Default: the original folder.',
                },
                "new_name": {"type": "string", "description": "Optional new name only (no '/'), including the file extension."},
                "confirm_token": TOKEN_SCHEMA,
            },
            "required": ["item_id"],
            "additionalProperties": False,
        },
        level=Permission.ORGANIZE,
        handler=handler,
    )


SPEC: Final = ToolSpec(name=NAME, level=Permission.ORGANIZE, build=build, confirmable=True)
