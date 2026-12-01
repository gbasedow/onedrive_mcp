"""Bestätigungscodes für ändernde Aktionen (D8, D27), übernommen aus gmx_mail_mcp (dort D48).

Ein Code ist ``<payload>.<signature>``: Der Payload (Aktion, Hash der genauen Parameter, Ablaufzeit, Zufalls-ID) wird mit
HMAC-SHA256 unter einem Schlüssel signiert, der nur im Speicher existiert, solange der Config-Entry geladen ist. Ein Code

* gilt für ein Konto, eine Aktion und genau die Parameter aus der Vorschau;
* läuft nach der eingestellten Zeit ab (Standard 5 Minuten, Options-Flow 1–30) und ist nur einmal verwendbar;
* verfällt bei einem Neustart von Home Assistant oder Neuladen des Entries (der Schlüssel ist weg).

Ein Code erzwingt einen zusätzlichen Schritt, in dem der Assistent die Person fragen soll; er **beweist nicht**, dass
sie zugestimmt hat.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from collections.abc import Callable, Mapping
from typing import Any

from .const import CONF_CONFIRM_TTL_MIN, CONFIRM_TTL_MAX_MIN, CONFIRM_TTL_MIN_MIN, DEFAULT_CONFIRM_TTL_MIN

TOKEN_TTL_S = 300  # Standard, falls keine Zeit eingestellt ist


def confirm_ttl_minutes(options: Mapping[str, Any]) -> int:
    """Gültigkeit aus den Optionen (1–30 Minuten); unbrauchbar: Standard 5 Minuten."""
    try:
        minutes = int(options.get(CONF_CONFIRM_TTL_MIN, DEFAULT_CONFIRM_TTL_MIN))
    except TypeError, ValueError:
        return DEFAULT_CONFIRM_TTL_MIN
    return minutes if CONFIRM_TTL_MIN_MIN <= minutes <= CONFIRM_TTL_MAX_MIN else DEFAULT_CONFIRM_TTL_MIN


class InvalidTokenError(Exception):
    """The confirmation code is malformed, forged, expired, already used or for other parameters."""


class StateChangedError(InvalidTokenError):
    """The code is valid, but the state it was issued for (``state`` in the preview) has changed (D31)."""


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def params_hash(params: Any) -> str:
    """Stable hash of the call parameters the code is bound to."""
    canonical = json.dumps(params, sort_keys=True, separators=(",", ":"), default=str, ensure_ascii=False)
    return hashlib.sha256(canonical.encode()).hexdigest()


class ConfirmTokens:
    """Issues and checks single-use confirmation codes for one config entry."""

    def __init__(self, *, ttl: Callable[[], float] = lambda: TOKEN_TTL_S, clock: Callable[[], float] = time.time) -> None:
        """Neuer Schlüssel im Speicher; ``ttl`` wird je ausgestelltem Code gelesen (Options-Flow wirkt sofort)."""
        self._key = secrets.token_bytes(32)
        self._ttl = ttl
        self._clock = clock
        self._used: dict[str, float] = {}  # token id -> expiry

    @property
    def ttl(self) -> int:
        """Return the validity in seconds."""
        return int(self._ttl())

    def _sign(self, payload: str) -> str:
        return _b64(hmac.new(self._key, payload.encode("ascii"), hashlib.sha256).digest())

    def issue(self, action: str, params: Any, state: Any = None) -> str:
        """Return a code for ``action`` with exactly ``params``.

        ``state`` (optional, D31): was die Vorschau gezeigt hat (z. B. Element-ID, eTag, Anzahl). Der Code gilt dann nur,
        solange der Plan bei der Bestätigung denselben Stand ergibt; geprüft erst in :meth:`consume` nach dem Plan.
        """
        body: dict[str, Any] = {"a": action, "h": params_hash(params), "e": int(self._clock() + self._ttl()), "n": secrets.token_hex(8)}
        if state is not None:
            body["s"] = params_hash(state)
        payload = _b64(json.dumps(body, separators=(",", ":")).encode())
        return f"{payload}.{self._sign(payload)}"

    def check(self, token: str, action: str, params: Any) -> None:
        """Prüfen wie :meth:`consume`, ohne den Code zu verbrauchen (D27a: vor dem Plan); wirft :class:`InvalidTokenError`."""
        self._validate(token, action, params)

    def consume(self, token: str, action: str, params: Any, state: Any = None) -> None:
        """Accept the code once; raises :class:`InvalidTokenError` otherwise (:class:`StateChangedError` if ``state``
        differs from the one at issue time – the code is then not used up)."""
        nonce, expiry, body = self._validate(token, action, params)
        issued_state = body.get("s")
        expected = params_hash(state) if state is not None else None
        if (issued_state is None) != (expected is None) or (expected is not None and not hmac.compare_digest(str(issued_state), expected)):
            raise StateChangedError("state changed since the preview")
        self._used[nonce] = expiry

    def _validate(self, token: str, action: str, params: Any) -> tuple[str, float, dict[str, Any]]:
        now = self._clock()
        self._used = {k: v for k, v in self._used.items() if v >= now}
        payload, _, signature = token.partition(".")
        if not payload or not signature or not hmac.compare_digest(signature, self._sign(payload)):
            raise InvalidTokenError("bad signature")
        try:
            body = json.loads(_unb64(payload))
            expiry, nonce = float(body["e"]), str(body["n"])
            if not isinstance(body, dict):
                raise TypeError("payload")
        except (ValueError, KeyError, TypeError) as err:
            raise InvalidTokenError("malformed") from err
        if body.get("a") != action or not hmac.compare_digest(str(body.get("h")), params_hash(params)):
            raise InvalidTokenError("other action or parameters")
        if expiry < now:
            raise InvalidTokenError("expired")
        if nonce in self._used:
            raise InvalidTokenError("already used")
        return nonce, expiry, body
