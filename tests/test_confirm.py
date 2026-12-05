"""Bestätigungscodes (D27): Bindung an Aktion und Parameter, einmalig, Ablauf, Fälschungsschutz, einstellbare Dauer."""

from __future__ import annotations

from typing import Any

import pytest

from custom_components.onedrive_mcp.confirm import ConfirmTokens, InvalidTokenError, confirm_ttl_minutes


class Clock:
    def __init__(self) -> None:
        self.now = 1_800_000_000.0

    def __call__(self) -> float:
        return self.now


PARAMS = {"path": "/a.txt", "overwrite": False, "sha256": "ab", "size": 2}


def test_valid_once() -> None:
    tokens = ConfirmTokens()
    code = tokens.issue("onedrive_write_file", PARAMS)
    tokens.consume(code, "onedrive_write_file", dict(PARAMS))  # gleiche Werte, andere Reihenfolge egal
    with pytest.raises(InvalidTokenError, match="already used"):
        tokens.consume(code, "onedrive_write_file", PARAMS)


@pytest.mark.parametrize(
    ("action", "params"),
    [
        ("onedrive_move", PARAMS),
        ("onedrive_write_file", {**PARAMS, "overwrite": True}),
        ("onedrive_write_file", {**PARAMS, "sha256": "cd"}),
        ("onedrive_write_file", {**PARAMS, "path": "/b.txt"}),
    ],
)
def test_bound_to_action_and_parameters(action: str, params: dict[str, Any]) -> None:
    tokens = ConfirmTokens()
    code = tokens.issue("onedrive_write_file", PARAMS)
    with pytest.raises(InvalidTokenError, match="other action or parameters"):
        tokens.consume(code, action, params)


def test_expires_after_configured_time() -> None:
    clock = Clock()
    minutes = [5]
    tokens = ConfirmTokens(ttl=lambda: minutes[0] * 60, clock=clock)
    code = tokens.issue("onedrive_rename", PARAMS)
    assert tokens.ttl == 300
    clock.now += 301
    with pytest.raises(InvalidTokenError, match="expired"):
        tokens.consume(code, "onedrive_rename", PARAMS)

    minutes[0] = 15  # geänderte Option gilt für neue Codes
    code = tokens.issue("onedrive_rename", PARAMS)
    clock.now += 14 * 60
    tokens.consume(code, "onedrive_rename", PARAMS)


@pytest.mark.parametrize("bad", ["", "x", "abc.def", "a.b.c"])
def test_malformed_or_forged(bad: str) -> None:
    tokens = ConfirmTokens()
    with pytest.raises(InvalidTokenError):
        tokens.consume(bad, "onedrive_write_file", PARAMS)


def test_code_of_other_entry_or_after_restart_is_invalid() -> None:
    """Jeder Entry (und jeder Neustart) hat einen eigenen Schlüssel."""
    code = ConfirmTokens().issue("onedrive_write_file", PARAMS)
    with pytest.raises(InvalidTokenError, match="bad signature"):
        ConfirmTokens().consume(code, "onedrive_write_file", PARAMS)


def test_tampered_payload() -> None:
    tokens = ConfirmTokens()
    payload, _, signature = tokens.issue("onedrive_write_file", PARAMS).partition(".")
    other_payload = tokens.issue("onedrive_move", PARAMS).partition(".")[0]
    with pytest.raises(InvalidTokenError, match="bad signature"):
        tokens.consume(f"{other_payload}.{signature}", "onedrive_move", PARAMS)
    assert payload != other_payload


@pytest.mark.parametrize(
    ("options", "minutes"),
    [
        ({}, 5),
        ({"confirm_ttl_minutes": 1}, 1),
        ({"confirm_ttl_minutes": 30}, 30),
        ({"confirm_ttl_minutes": 0}, 5),
        ({"confirm_ttl_minutes": 31}, 5),
        ({"confirm_ttl_minutes": "x"}, 5),
    ],
)
def test_ttl_from_options(options: dict[str, Any], minutes: int) -> None:
    assert confirm_ttl_minutes(options) == minutes


def test_check_does_not_consume() -> None:
    """D27a: ``check`` prüft vor dem Plan, verbraucht aber nicht; erst ``consume`` macht den Code ungültig."""
    tokens = ConfirmTokens()
    code = tokens.issue("onedrive_move", PARAMS)
    tokens.check(code, "onedrive_move", PARAMS)
    tokens.check(code, "onedrive_move", PARAMS)
    with pytest.raises(InvalidTokenError, match="other action or parameters"):
        tokens.check(code, "onedrive_move", {**PARAMS, "path": "/b.txt"})
    tokens.consume(code, "onedrive_move", PARAMS)
    with pytest.raises(InvalidTokenError, match="already used"):
        tokens.check(code, "onedrive_move", PARAMS)


def test_check_rejects_forged_and_expired() -> None:
    clock = Clock()
    tokens = ConfirmTokens(clock=clock)
    code = tokens.issue("onedrive_move", PARAMS)
    with pytest.raises(InvalidTokenError, match="bad signature"):
        tokens.check(code[:-2] + "xx", "onedrive_move", PARAMS)
    clock.now += 301
    with pytest.raises(InvalidTokenError, match="expired"):
        tokens.check(code, "onedrive_move", PARAMS)
