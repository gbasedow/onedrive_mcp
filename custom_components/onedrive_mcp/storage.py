"""Persistenz des Audit-Logs in ``.storage`` (D14) – samt Zähler des Tageslimits für ``onedrive_delete`` (D32)."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .audit import AuditLog
from .const import (
    AUDIT_RETENTION_MAX_DAYS,
    AUDIT_RETENTION_MIN_DAYS,
    CONF_AUDIT_RETENTION_DAYS,
    DEFAULT_AUDIT_RETENTION_DAYS,
    DOMAIN,
)
from .limits import DeleteCounter

STORAGE_VERSION = 1
SAVE_DELAY_S = 5


def audit_store_key(entry_id: str) -> str:
    """Name der Datei unter ``.storage``."""
    return f"{DOMAIN}.{entry_id}.audit"


@dataclass(slots=True)
class AuditStorage:
    """Audit-Log und Löschzähler eines Entries mit ihrem gemeinsamen Store."""

    audit: AuditLog
    store: Store[dict[str, Any]]
    deletes: DeleteCounter

    def snapshot(self) -> dict[str, Any]:
        """Zu speichernde Daten: Einträge und Löschzähler (D32)."""
        return {**self.audit.snapshot(), "deletes": self.deletes.snapshot()}

    async def async_flush(self) -> None:
        """Sofort schreiben (Unload)."""
        await self.store.async_save(self.snapshot())


def _retention(options: Mapping[str, Any]) -> int:
    # Options-Flow (D20); fehlt der Wert oder ist er unbrauchbar: Standard (90 Tage).
    try:
        days = int(options.get(CONF_AUDIT_RETENTION_DAYS, DEFAULT_AUDIT_RETENTION_DAYS))
    except TypeError, ValueError:
        return DEFAULT_AUDIT_RETENTION_DAYS
    if not AUDIT_RETENTION_MIN_DAYS <= days <= AUDIT_RETENTION_MAX_DAYS:
        return DEFAULT_AUDIT_RETENTION_DAYS
    return days


async def async_load_audit(hass: HomeAssistant, entry_id: str, options: Callable[[], Mapping[str, Any]]) -> AuditStorage:
    """Laden; ``options`` wird je Nutzung gelesen, damit eine geänderte Aufbewahrung sofort gilt."""
    store: Store[dict[str, Any]] = Store(hass, STORAGE_VERSION, audit_store_key(entry_id), private=True)
    stored = await store.async_load() or {}
    entries = stored.get("entries") if isinstance(stored, dict) else None
    audit = AuditLog(retention_days=lambda: _retention(options()), entries=entries if isinstance(entries, list) else ())
    # Tageslimit je lokalem Kalendertag (Zeitzone von Home Assistant).
    deletes = DeleteCounter(
        today=lambda: dt_util.now().date().isoformat(), stored=stored.get("deletes") if isinstance(stored, dict) else None
    )
    storage = AuditStorage(audit=audit, store=store, deletes=deletes)
    audit.on_change = deletes.on_change = lambda: store.async_delay_save(storage.snapshot, SAVE_DELAY_S)
    return storage


async def async_remove_audit(hass: HomeAssistant, entry_id: str) -> None:
    """Store löschen (Entry entfernt)."""
    await Store[dict[str, Any]](hass, STORAGE_VERSION, audit_store_key(entry_id)).async_remove()
