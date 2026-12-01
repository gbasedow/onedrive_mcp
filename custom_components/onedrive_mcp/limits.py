"""Tageslimit für ``onedrive_delete`` (D32) – frei von Home-Assistant-Imports.

Gezählt wird jedes in den Papierkorb gelegte Element: eine Datei als 1, ein Ordner mit allem, was er enthält
(Zahl aus der Vorschau). Der Zähler gilt je lokalem Kalendertag, wird mit dem Audit-Log gespeichert und übersteht so
Neustarts. Er zählt auch ohne Limit, damit ``onedrive_get_audit_log`` die heutige Zahl nennen kann.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import date
from typing import Any

from .const import CONF_MAX_DELETE_PER_DAY, DEFAULT_MAX_DELETE_PER_DAY, MAX_DELETE_PER_DAY_LIMIT


def delete_limit(options: Mapping[str, Any]) -> int:
    """Tageslimit aus den Optionen; 0 = ohne. Unbrauchbare Werte führen zum Standard (0)."""
    value = options.get(CONF_MAX_DELETE_PER_DAY, DEFAULT_MAX_DELETE_PER_DAY)
    if isinstance(value, bool) or not isinstance(value, int | float) or value != int(value):
        return DEFAULT_MAX_DELETE_PER_DAY
    number = int(value)
    return number if 0 <= number <= MAX_DELETE_PER_DAY_LIMIT else DEFAULT_MAX_DELETE_PER_DAY


def _today() -> str:
    return date.today().isoformat()


class DeleteCounter:
    """Gelöschte Elemente des heutigen Tages."""

    def __init__(
        self,
        *,
        today: Callable[[], str] = _today,
        stored: Any = None,
        on_change: Callable[[], None] = lambda: None,
    ) -> None:
        """``stored`` ist der gespeicherte Stand (``{"day": ..., "count": ...}``); Unbrauchbares wird verworfen."""
        self._today = today
        self.on_change = on_change
        self._day = ""
        self._count = 0
        if isinstance(stored, Mapping):
            day, count = stored.get("day"), stored.get("count")
            if isinstance(day, str) and isinstance(count, int) and not isinstance(count, bool) and count >= 0:
                self._day, self._count = day, count

    def used(self) -> int:
        """Heute schon gezählte Elemente."""
        return self._count if self._day == self._today() else 0

    def add(self, count: int) -> None:
        """``count`` Elemente zählen (negativ: Vormerkung zurücknehmen, nie unter 0)."""
        today = self._today()
        current = self._count if self._day == today else 0
        self._day, self._count = today, max(0, current + count)
        self.on_change()

    def snapshot(self) -> dict[str, Any]:
        """Zu speichernde Daten."""
        return {"day": self._day, "count": self._count}
