"""``onedrive_restore`` (ORGANIZE, M7): ein Element aus dem OneDrive-Papierkorb wiederherstellen.

Standardmäßig aus (D10), in zwei Schritten mit Bestätigungscode (D8, D27, ``two_step.run_two_step``). Grundlage
(Microsoft-Doku, D38): ``POST /me/drive/items/{id}/restore`` mit optional ``parentReference`` und ``name`` – laut
Microsoft nur bei OneDrive Personal; gelöschte Elemente liefert ``GET /me/drive/items/{id}?includeDeletedItems=true``.

* **Adressierung** (D39): über die Element-ID (``item_id`` aus ``onedrive_get_audit_log``), denn Elemente im Papierkorb
  haben keinen Pfad. Jede ID ist erlaubt, nicht nur selbst gelöschte.
* **Im Papierkorb?** Ohne ``includeDeletedItems`` gefunden und ohne Facette ``deleted`` = liegt nicht im Papierkorb
  (Fehler). Sonst sollte Graph es mit ``includeDeletedItems=true`` finden. Im Live-Test von 0.6.0 (D43) antwortete Graph
  aber auch so mit 404: Dann gilt der neueste erfolgreiche Löscheintrag dieser ID im Audit-Log als Grundlage für
  Vorschau und Ziel, und erst ``POST …/restore`` zeigt, ob das Element noch im Papierkorb liegt (404 -> ``not_found``).
  Ohne Löscheintrag bleibt es bei ``not_found``.
* **Ziel** (D40): ``destination`` (vorhandener Ordner) oder der ursprüngliche Ordner – zuerst aus dem Löscheintrag im
  Audit-Log, sonst aus ``parentReference`` von Graph; ist er unbekannt, muss ``destination`` angegeben werden. Der
  Zielordner wird immer ausdrücklich als ``parentReference.id`` mitgegeben (Graphs Standardverhalten ist nicht
  dokumentiert).
* **Konflikte** (D40, D44): Liegt am Ziel schon ein Element gleichen Namens oder fehlt der ursprüngliche Ordner (z. B.
  selbst im Papierkorb), gibt es vorab einen Fehler mit Hinweis – nie ersetzen, nie automatisch umbenennen, keine Ordner
  anlegen. Graph stellt immer unter dem **ursprünglichen** Namen wieder her (``name`` im Body wird ignoriert) und benennt
  bei Namensgleichheit das **vorhandene** Element um (Live-Test 0.6.1). Deshalb muss der ursprüngliche Name am Ziel
  immer frei sein, auch mit ``new_name``; ``new_name`` benennt das Element danach per ``PATCH`` um (vorher ebenfalls
  geprüft).
* **Bindung** (D41, D43): Der Code gilt nur für denselben Stand (Element-ID, eTag falls geliefert, Zielordner-ID, Name,
  Zeit des Löscheintrags).
* **Tageszähler** (D41): ``deleted_today`` bleibt unverändert; kein eigenes Limit.
* **Audit-Log** (D41): ``item_id``, ``path`` (ursprünglicher Pfad, falls bekannt), ``target``, ``count``.
"""

from __future__ import annotations

from typing import Any, Final

from yarl import URL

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


async def _folder_at(context: ToolContext, path: str, *, missing: ArgumentError) -> dict[str, Any]:
    """Vorhandener Ordner unter ``path``; ``missing``, wenn dort nichts liegt."""
    try:
        folder, _ = await lookup_item(context.graph, path, FOLDER_SELECT)
    except GraphError as err:
        if err.code == "not_found":
            raise missing from err
        raise
    if not isinstance(folder.get("folder"), dict) or isinstance(folder.get("deleted"), dict):
        raise ArgumentError(f"{path} is not a folder; give destination", code="not_a_folder")
    return folder


def _original_missing(folder: str | None) -> ArgumentError:
    where = f"The original folder {folder}" if folder else "The original folder of this item"
    return ArgumentError(
        f"{where} no longer exists (it may be in the recycle bin itself, or was moved or renamed); restore that folder "
        "first or give destination",
        code="original_folder_missing",
    )


async def _folder_from_graph(context: ToolContext, item: dict[str, Any]) -> tuple[dict[str, Any], str]:
    """Ursprünglicher Ordner laut ``parentReference`` von Graph (ob Graph ihn für gelöschte Elemente liefert, ist nicht
    dokumentiert); Fehler, wenn er fehlt, selbst gelöscht ist oder sein Pfad unbekannt bleibt."""
    parent = item.get("parentReference")
    parent_id = parent.get("id") if isinstance(parent, dict) else None
    url = item_by_id_url(parent_id) if isinstance(parent_id, str) else None
    if url is None:
        raise ArgumentError(
            "The original location of this item is unknown (no onedrive_delete entry in the audit log, and OneDrive does "
            "not name it); give destination",
            code="destination_required",
        )
    try:
        folder = await context.graph.get_json(url, {"$select": FOLDER_SELECT})
    except GraphError as err:
        if err.code == "not_found":
            raise _original_missing(None) from err
        raise
    if not isinstance(folder.get("folder"), dict) or isinstance(folder.get("deleted"), dict):
        raise _original_missing(None)
    path = "/" if isinstance(folder.get("root"), dict) else item_path(folder, str(folder.get("name", "")))
    if path is None:
        raise ArgumentError("The path of the original folder is unknown; give destination", code="destination_required")
    return folder, path


async def _target_folder(context: ToolContext, item: dict[str, Any], destination: str | None, original: str | None) -> tuple[str, str, str]:
    """Zielordner (ID, Pfad, Herkunft): ``destination``, sonst ursprünglicher Ordner aus dem Audit-Log, sonst von Graph."""
    if destination is not None:
        source, folder_path = "destination", destination
        folder = await _folder_at(context, destination, missing=ArgumentError(f"{destination} does not exist", code="not_found"))
    elif original is not None:
        source, folder_path = "audit_log", parent_path(original)
        folder = await _folder_at(context, folder_path, missing=_original_missing(folder_path))
    else:
        source = "graph"
        folder, folder_path = await _folder_from_graph(context, item)
    folder_id = folder.get("id")
    if not isinstance(folder_id, str) or not folder_id:
        raise GraphError("invalid_response", "Microsoft Graph returned a folder without id")
    return folder_id, folder_path, source


def _restored_name(graph_name: Any, original: str | None) -> str:
    """Name, unter dem Graph wiederherstellt (D44): der Name von Graph, sonst der letzte Teil des ursprünglichen Pfads."""
    if isinstance(graph_name, str) and graph_name:
        return graph_name
    if original is not None:
        return original.rpartition("/")[2]
    raise GraphError("invalid_response", "Microsoft Graph returned an item without name")


async def _free_names(
    context: ToolContext, folder_path: str, restored_name: str, new_name: str | None, facts: dict[str, Any]
) -> tuple[str, str]:
    """Pfad nach dem Wiederherstellen und Endziel (nach ``new_name``); Fehler, wenn einer der Namen vergeben ist.

    D44: Graph stellt immer unter dem ursprünglichen Namen wieder her; ist er am Ziel vergeben, benennt Graph das
    **vorhandene** Element um. Er muss daher immer frei sein – ``new_name`` hilft dagegen nicht, nur ``destination``.
    """
    restored_path = join_path(folder_path, restored_name)
    facts["target"] = restored_path
    if await exists_at(context.graph, restored_path) is not None:
        hint = "give destination (OneDrive restores under the original name)" if new_name is not None else "give destination"
        raise ArgumentError(f"{restored_path} already exists; {hint}", code="conflict", audit={"target": restored_path})
    target = join_path(folder_path, new_name) if new_name is not None else restored_path
    facts["target"] = target
    if target != restored_path and await exists_at(context.graph, target) is not None:
        message = f"{target} already exists; give another new_name or destination"
        raise ArgumentError(message, code="conflict", audit={"target": target})
    return restored_path, target


async def _restore(
    context: ToolContext, restore_url: URL, *, folder_id: str, folder_path: str, restored_path: str, new_name: str | None
) -> tuple[dict[str, Any], str]:
    """Wiederherstellen und, falls ``new_name``, danach umbenennen (D44); Ergebnis und tatsächlicher Pfad."""
    # Kein "name" im Body: Graph ignoriert ihn (D44).
    try:
        restored = await context.graph.send_json("POST", restore_url, {"parentReference": {"id": folder_id}})
    except GraphError as err:
        if err.code == "not_found":  # nicht (mehr) im Papierkorb
            raise ArgumentError(NOT_IN_BIN_MESSAGE, code="not_found") from err
        raise
    actual = restored.get("name")
    path = join_path(folder_path, actual) if isinstance(actual, str) and actual else restored_path
    if new_name is None or actual == new_name:
        return restored, path
    try:
        rename_url = id_url(restored)
        renamed = await context.graph.send_json("PATCH", rename_url, {"name": new_name})
    except GraphError as err:
        # Wiederhergestellt, aber nicht umbenannt: tatsächlichen Pfad nennen (Antwort und Audit-Log).
        raise ArgumentError(
            f"Restored to {path}, but renaming it to {new_name} failed: {err.message}", code=err.code, audit={"target": path}
        ) from err
    return renamed, join_path(folder_path, new_name)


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
            # D43: Meldet Graph das Element nicht, stützen sich Vorschau und Ziel allein auf den Löscheintrag.
            item: dict[str, Any] = found if found is not None else {}
            graph_name = item.get("name") if found is not None else (original or "").rpartition("/")[2]
            folder_id, folder_path, source = await _target_folder(context, item, destination, original)
            restored_path, target = await _free_names(context, folder_path, _restored_name(graph_name, original), new_name, facts)
            name = target.rpartition("/")[2]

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
                "to": target,
                "target_from": source,
                # D43: "graph" = Graph hat das Element im Papierkorb gemeldet, "audit_log" = nur der Löscheintrag.
                "item_from": "graph" if found is not None else "audit_log",
            }
            restore_url = item_restore_url(item_id)
            if restore_url is None:  # durch _item_id ausgeschlossen
                raise ArgumentError("item_id has an unexpected format", code="invalid_item_id")
            audit = {"path": original, "item_id": item_id, "target": target, "count": count}

            async def execute() -> dict[str, Any]:
                restored, path = await _restore(
                    context, restore_url, folder_id=folder_id, folder_path=folder_path, restored_path=restored_path, new_name=new_name
                )
                audit["target"] = path  # D44: tatsächlicher Pfad (run_two_step liest das Audit erst nach execute)
                return {"restored": summary_with_path(restored, path), "from": "recycle_bin", "to": path}

            # D41: Der Code gilt nur für genau diesen Stand.
            state = {"id": item_id, "etag": item.get("eTag"), "folder": folder_id, "name": name, "deleted_at": deleted_at}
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
