"""Persistenz des Audit-Logs in ``.storage`` (D14)."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

from .audit import AuditLog
from .const import CONF_AUDIT_RETENTION_DAYS, DEFAULT_AUDIT_RETENTION_DAYS, DOMAIN

STORAGE_VERSION = 1
SAVE_DELAY_S = 5


def audit_store_key(entry_id: str) -> str:
    """Name der Datei unter ``.storage``."""
    return f"{DOMAIN}.{entry_id}.audit"


@dataclass(slots=True)
class AuditStorage:
    """Audit-Log eines Entries mit seinem Store."""

    audit: AuditLog
    store: Store[dict[str, Any]]

    async def async_flush(self) -> None:
        """Sofort schreiben (Unload)."""
        await self.store.async_save(self.audit.snapshot())


def _retention(options: Mapping[str, Any]) -> int:
    # M2: kein Options-Flow-Feld, also immer der Standard (90 Tage); ab M3 einstellbar.
    try:
        return int(options.get(CONF_AUDIT_RETENTION_DAYS, DEFAULT_AUDIT_RETENTION_DAYS))
    except TypeError, ValueError:
        return DEFAULT_AUDIT_RETENTION_DAYS


async def async_load_audit(hass: HomeAssistant, entry_id: str, options: Callable[[], Mapping[str, Any]]) -> AuditStorage:
    """Laden; ``options`` wird je Nutzung gelesen, damit eine geänderte Aufbewahrung sofort gilt."""
    store: Store[dict[str, Any]] = Store(hass, STORAGE_VERSION, audit_store_key(entry_id), private=True)
    stored = await store.async_load() or {}
    entries = stored.get("entries") if isinstance(stored, dict) else None
    audit = AuditLog(retention_days=lambda: _retention(options()), entries=entries if isinstance(entries, list) else ())
    audit.on_change = lambda: store.async_delay_save(audit.snapshot, SAVE_DELAY_S)
    return AuditStorage(audit=audit, store=store)


async def async_remove_audit(hass: HomeAssistant, entry_id: str) -> None:
    """Store löschen (Entry entfernt)."""
    await Store[dict[str, Any]](hass, STORAGE_VERSION, audit_store_key(entry_id)).async_remove()
