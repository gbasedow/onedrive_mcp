"""Minimales Audit-Log (D9, D14) – frei von Home-Assistant-Imports.

Jeder ``tools/call`` eines vorhandenen, eingeschalteten Tools wird festgehalten: Zeitpunkt (UTC), Tool, Stufe, Ergebnis,
Anzahl, Pfad, HA-Benutzer-ID und ggf. ein kurzer Fehlercode. Niemals Dateiinhalte oder Tokens. Pfade werden von
Steuer- und unsichtbaren Zeichen bereinigt und gekürzt.

Außerdem vermerkt: der Wechsel des erlaubten Benutzers im Options-Flow (``tool="options"``, D21).

Aufbewahrung: ``retention_days`` (Options-Flow, 1–365 Tage, Standard 90) und höchstens ``MAX_ENTRIES`` Einträge.
Die Persistenz (``Store``) verdrahtet ``storage.py``; hier wird nur ``on_change`` aufgerufen.
"""

from __future__ import annotations

import time
import unicodedata
from collections.abc import Callable, Iterable, Mapping
from datetime import UTC, datetime
from typing import Any, Final

from .const import DEFAULT_AUDIT_RETENTION_DAYS

MAX_ENTRIES: Final = 5000
MAX_PATH_CHARS: Final = 400
MAX_ERROR_CHARS: Final = 64
MAX_ITEM_ID_CHARS: Final = 200
_SECONDS_PER_DAY: Final = 86_400


def _iso(timestamp: float) -> str:
    return datetime.fromtimestamp(timestamp, UTC).isoformat(timespec="seconds")


def clean_text(value: str, max_len: int) -> str:
    """Einzeilig: Steuer-, Format- und Trennzeichen (Unicode Cc/Cf/Zl/Zp) entfernt, gekürzt."""
    text = "".join(char for char in value if unicodedata.category(char) not in {"Cc", "Cf", "Zl", "Zp"}).strip()
    return text if len(text) <= max_len else text[: max(0, max_len - 1)] + "…"


class AuditLog:
    """Ringpuffer der Tool-Aufrufe eines Entries, neueste zuletzt; nach Alter und Anzahl beschnitten."""

    def __init__(
        self,
        *,
        retention_days: Callable[[], int] = lambda: DEFAULT_AUDIT_RETENTION_DAYS,
        clock: Callable[[], float] = time.time,
        on_change: Callable[[], None] = lambda: None,
        entries: Iterable[Any] = (),
    ) -> None:
        """``entries`` sind gespeicherte Einträge; fehlerhafte werden verworfen."""
        self._retention_days = retention_days
        self._clock = clock
        self.on_change = on_change
        self._entries: list[dict[str, Any]] = [
            dict(e) for e in entries if isinstance(e, Mapping) and isinstance(e.get("time"), str) and isinstance(e.get("tool"), str)
        ]
        self._prune()

    def _prune(self) -> bool:
        cutoff = _iso(self._clock() - max(1, int(self._retention_days())) * _SECONDS_PER_DAY)
        kept = [e for e in self._entries if str(e["time"]) >= cutoff][-MAX_ENTRIES:]
        changed = len(kept) != len(self._entries)
        self._entries = kept
        return changed

    def record(
        self,
        *,
        tool: str,
        level: str,
        outcome: str,
        path: Any = None,
        count: Any = None,
        user: str | None = None,
        error: Any = None,
        previous_user: str | None = None,
        detail: Any = None,
        target: Any = None,
        replaced: Any = None,
        raw_count: Any = None,
        item_id: Any = None,
        parent_id: Any = None,
        size: Any = None,
    ) -> dict[str, Any]:
        """Einen Eintrag speichern. Nur Werte passenden Typs werden übernommen."""
        entry: dict[str, Any] = {
            "time": _iso(self._clock()),
            "tool": tool,
            "level": level,
            "outcome": outcome,
            "path": clean_text(path, MAX_PATH_CHARS) if isinstance(path, str) else None,
            "count": count if isinstance(count, int) and not isinstance(count, bool) else None,
            "user": user,
        }
        if isinstance(error, str) and error:
            entry["error"] = clean_text(error, MAX_ERROR_CHARS)
        if previous_user:
            entry["previous_user"] = previous_user
        if isinstance(detail, str) and detail:
            entry["detail"] = clean_text(detail, MAX_ERROR_CHARS)
        if isinstance(target, str) and target:
            entry["target"] = clean_text(target, MAX_PATH_CHARS)  # Ziel bei Verschieben/Umbenennen (M4)
        if replaced is True:
            entry["replaced"] = True  # Upload ersetzt eine vorhandene Datei (D28)
        if isinstance(raw_count, int) and not isinstance(raw_count, bool) and raw_count >= 0:
            entry["raw_count"] = raw_count  # Suche: von Graph gelieferte Einträge vor dem Filtern (D28)
        if isinstance(item_id, str) and item_id:
            entry["item_id"] = clean_text(item_id, MAX_ITEM_ID_CHARS)  # gelöschtes Element, z. B. zum Wiederherstellen (D33)
        if isinstance(parent_id, str) and parent_id:
            entry["parent_id"] = clean_text(parent_id, MAX_ITEM_ID_CHARS)  # Elternordner beim Löschen (D45)
        if isinstance(size, int) and not isinstance(size, bool) and size >= 0:
            entry["size"] = size  # Größe einer per Direkt-Upload angenommenen Datei in Bytes (M8)
        self._entries.append(entry)
        self._prune()
        self.on_change()
        return entry

    def latest(self, limit: int) -> list[dict[str, Any]]:
        """Neueste Einträge zuerst."""
        if self._prune():
            self.on_change()
        return [dict(e) for e in reversed(self._entries[-limit:])] if limit > 0 else []

    def last_with_item(self, *, tool: str, outcome: str, item_id: str) -> dict[str, Any] | None:
        """Neuester Eintrag von ``tool`` mit ``outcome`` und genau dieser ``item_id`` (innerhalb der Aufbewahrung), z. B.
        der Löscheintrag eines Elements im Papierkorb (M7); None, wenn es keinen gibt."""
        if self._prune():
            self.on_change()
        for entry in reversed(self._entries):
            if entry.get("tool") == tool and entry.get("outcome") == outcome and entry.get("item_id") == item_id:
                return dict(entry)
        return None

    def __len__(self) -> int:
        """Anzahl gespeicherter Einträge."""
        return len(self._entries)

    def snapshot(self) -> dict[str, Any]:
        """Zu speichernde Daten."""
        return {"entries": [dict(e) for e in self._entries]}
