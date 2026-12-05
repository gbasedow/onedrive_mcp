"""Minimales Audit-Log (D14): Inhalt, Bereinigung, Aufbewahrung, Persistenz."""

from __future__ import annotations

import time
from datetime import UTC, datetime
from typing import Any

import pytest
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.onedrive_mcp.audit import MAX_ENTRIES, AuditLog
from custom_components.onedrive_mcp.storage import STORAGE_VERSION, _retention, audit_store_key

DAY = 86_400


class Clock:
    def __init__(self, now: float = 1_800_000_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def test_record_fields_and_types() -> None:
    log = AuditLog(clock=Clock())
    entry = log.record(tool="onedrive_list", level="read", outcome="ok", path="/a", count=3, user="u1")
    assert entry == {
        "time": "2027-01-15T08:00:00+00:00",
        "tool": "onedrive_list",
        "level": "read",
        "outcome": "ok",
        "path": "/a",
        "count": 3,
        "user": "u1",
    }
    # Falsche Typen werden nicht übernommen.
    entry = log.record(tool="t", level="read", outcome="error", path=5, count=True, error=["x"])
    assert (entry["path"], entry["count"], "error" in entry) == (None, None, False)
    # D45: Elternordner beim Löschen; nur als nicht leere Zeichenkette, gekürzt.
    entry = log.record(tool="onedrive_delete", level="delete", outcome="ok", item_id="I1", parent_id="P1")
    assert (entry["item_id"], entry["parent_id"]) == ("I1", "P1")
    assert "parent_id" not in log.record(tool="t", level="read", outcome="ok", parent_id=7)
    assert "parent_id" not in log.record(tool="t", level="read", outcome="ok", parent_id="")
    assert len(log.record(tool="t", level="read", outcome="ok", parent_id="x" * 500)["parent_id"]) <= 200


def test_path_and_error_are_cleaned_and_shortened() -> None:
    log = AuditLog(clock=Clock())
    entry = log.record(tool="t", level="read", outcome="error", path="/a\n\u202eb\x00" + "x" * 500, error="code\nwith\x07junk")
    assert "\n" not in entry["path"]
    assert "\u202e" not in entry["path"]
    assert len(entry["path"]) == 400
    assert entry["path"].startswith("/ab")
    assert entry["error"] == "codewithjunk"


def test_retention_and_max_entries() -> None:
    clock = Clock()
    changes: list[int] = []
    log = AuditLog(clock=clock, retention_days=lambda: 90, on_change=lambda: changes.append(1))
    log.record(tool="old", level="read", outcome="ok")
    clock.now += 91 * DAY
    log.record(tool="new", level="read", outcome="ok")
    assert [e["tool"] for e in log.latest(10)] == ["new"]

    for i in range(MAX_ENTRIES + 5):
        log.record(tool=f"t{i}", level="read", outcome="ok")
    assert len(log) == MAX_ENTRIES
    assert log.latest(1)[0]["tool"] == f"t{MAX_ENTRIES + 4}"
    assert len(changes) == 2 + MAX_ENTRIES + 5  # jeder record() stößt das Speichern an
    assert log.latest(0) == []


def test_malformed_stored_entries_are_dropped() -> None:
    clock = Clock()
    good = {"time": "2027-01-15T07:00:00+00:00", "tool": "onedrive_list", "level": "read", "outcome": "ok"}
    log = AuditLog(clock=clock, entries=[good, {"time": 5}, "x", None, {"tool": "no time"}])
    assert log.latest(10) == [good]


async def test_stored_entries_are_loaded_on_setup(
    hass: HomeAssistant, config_entry: MockConfigEntry, setup_credentials: None, hass_storage: dict[str, Any]
) -> None:
    """Nach einem Neustart sind die bisherigen Einträge wieder da."""
    stored = {
        "time": datetime.fromtimestamp(time.time() - 60, UTC).isoformat(timespec="seconds"),
        "tool": "onedrive_list",
        "level": "read",
        "outcome": "ok",
        "path": "/",
    }
    hass_storage[audit_store_key(config_entry.entry_id)] = {"version": STORAGE_VERSION, "key": "x", "data": {"entries": [stored]}}

    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.runtime_data.audit.audit.latest(5) == [stored]


@pytest.mark.parametrize(
    ("options", "days"),
    [
        ({}, 90),
        ({"audit_retention_days": 7}, 7),
        ({"audit_retention_days": 365}, 365),
        ({"audit_retention_days": 0}, 90),
        ({"audit_retention_days": 366}, 90),
        ({"audit_retention_days": "x"}, 90),
        ({"audit_retention_days": None}, 90),
    ],
)
def test_retention_option_is_validated(options: dict[str, Any], days: int) -> None:
    """Unbrauchbare oder außerhalb von 1–365 liegende Werte führen zum Standard (90 Tage)."""
    assert _retention(options) == days


def test_replaced_and_raw_count_only_with_valid_values() -> None:
    """D28: ``replaced`` nur bei True, ``raw_count`` nur als nicht negative Ganzzahl (kein bool)."""
    log = AuditLog(clock=Clock())
    entry = log.record(tool="onedrive_write_file", level="organize", outcome="ok", replaced=True)
    assert entry["replaced"] is True
    for bad in (False, "yes", 1, None):
        assert "replaced" not in log.record(tool="onedrive_write_file", level="organize", outcome="ok", replaced=bad)
    assert log.record(tool="onedrive_search", level="read", outcome="ok", raw_count=0)["raw_count"] == 0
    for bad_count in (True, -1, "3", 2.0, None):
        assert "raw_count" not in log.record(tool="onedrive_search", level="read", outcome="ok", raw_count=bad_count)


def test_last_with_item_finds_newest_matching_entry_within_retention() -> None:
    """M7: Löscheintrag einer Element-ID für onedrive_restore – nur passendes Tool, Ergebnis und genau diese ID."""
    clock = Clock()
    log = AuditLog(clock=clock, retention_days=lambda: 90)
    log.record(tool="onedrive_delete", level="delete", outcome="ok", path="/alt", item_id="X1")
    clock.now += 10
    log.record(tool="onedrive_delete", level="delete", outcome="ok", path="/neu", item_id="X1")
    log.record(tool="onedrive_delete", level="delete", outcome="preview", path="/vorschau", item_id="X1")
    log.record(tool="onedrive_restore", level="organize", outcome="ok", path="/anders", item_id="X1")
    log.record(tool="onedrive_delete", level="delete", outcome="ok", path="/x10", item_id="X10")

    found = log.last_with_item(tool="onedrive_delete", outcome="ok", item_id="X1")
    assert found is not None
    assert found["path"] == "/neu"
    found["path"] = "/geändert"  # eine Kopie, das Log bleibt unverändert
    assert log.last_with_item(tool="onedrive_delete", outcome="ok", item_id="X1") == {**found, "path": "/neu"}
    assert log.last_with_item(tool="onedrive_delete", outcome="ok", item_id="X") is None

    clock.now += 91 * DAY
    assert log.last_with_item(tool="onedrive_delete", outcome="ok", item_id="X1") is None
