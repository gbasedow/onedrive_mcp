"""Direkt-Upload (M8, D46, D48): Einmal-Tokens und Prüfung des Dateityps – frei von Home-Assistant-Imports.

Ein Upload-Token ist ein Zufallswert mit 256 Bit (``secrets.token_urlsafe(32)``). Gespeichert wird nur sein SHA-256,
zusammen mit Zielordner (Pfad und Element-ID), dem HA-Benutzer, der es angefordert hat, und der Ablaufzeit – nur im
Speicher dieses Entries: Ein Neustart oder Neuladen macht alle Tokens ungültig. Ein Token gilt genau einmal; es wird
verbraucht, bevor der Body gelesen wird (:meth:`UploadTokens.consume`).

Solange kein Token offen ist, gilt der Upload-Endpunkt als aus (:meth:`UploadTokens.active`, D46). Wer den Zustand
anzeigt (Binärsensor, D49), meldet sich mit :meth:`UploadTokens.add_listener` an; benachrichtigt wird beim Ausstellen,
Einlösen und Verwerfen. Den Ablauf eines Tokens meldet niemand – dafür gibt es :meth:`UploadTokens.remaining`.
"""

from __future__ import annotations

import hashlib
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Final

from .const import MAX_PENDING_UPLOAD_TOKENS

# Länger ist kein von hier ausgestelltes Token (token_urlsafe(32) = 43 Zeichen); Längeres wird gar nicht gehasht.
MAX_TOKEN_CHARS: Final = 100

# Erlaubte Typen (D46): Dateiendung -> Typ. Der Typ wird an den Bytes erkannt und muss zur Endung passen.
EXTENSION_TYPES: Final[dict[str, str]] = {
    "jpg": "jpeg",
    "jpeg": "jpeg",
    "png": "png",
    "gif": "gif",
    "webp": "webp",
    "heic": "heic",
    "heif": "heic",
    "pdf": "pdf",
}
ALLOWED_TYPES: Final = ("jpeg", "png", "gif", "webp", "heic", "pdf")
# Marken (major brand) von HEIC/HEIF-Dateien im ``ftyp``-Kasten; AVIF (``avif``) gehört nicht dazu.
_HEIF_BRANDS: Final = frozenset({b"heic", b"heix", b"hevc", b"hevx", b"heim", b"heis", b"mif1", b"msf1"})


@dataclass(frozen=True, slots=True)
class PendingUpload:
    """Was ein offenes Token erlaubt: genau einen Upload in diesen Ordner, bis ``expires``."""

    destination: str
    folder_id: str
    user: str | None
    expires: float


def _key(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class UploadTokens:
    """Offene Upload-Tokens eines Entries (nur im Speicher)."""

    def __init__(self, *, clock: Callable[[], float] = time.monotonic) -> None:
        """``clock`` ist für Tests austauschbar."""
        self._clock = clock
        self._pending: dict[str, PendingUpload] = {}  # SHA-256 des Tokens -> Upload; älteste zuerst
        self._listeners: list[Callable[[], None]] = []

    def add_listener(self, listener: Callable[[], None]) -> Callable[[], None]:
        """``listener`` bei jeder Änderung aufrufen (nicht beim bloßen Ablauf); gibt die Abmeldung zurück."""
        self._listeners.append(listener)

        def remove() -> None:
            if listener in self._listeners:
                self._listeners.remove(listener)

        return remove

    def _notify(self) -> None:
        for listener in list(self._listeners):
            listener()

    def _prune(self) -> None:
        now = self._clock()
        self._pending = {key: upload for key, upload in self._pending.items() if upload.expires > now}

    def issue(self, *, destination: str, folder_id: str, user: str | None, ttl_s: float) -> str:
        """Neues Token für einen Upload nach ``destination``; das Token selbst wird nicht gespeichert."""
        self._prune()
        while len(self._pending) >= MAX_PENDING_UPLOAD_TOKENS:
            del self._pending[next(iter(self._pending))]
        token = secrets.token_urlsafe(32)
        self._pending[_key(token)] = PendingUpload(destination, folder_id, user, self._clock() + ttl_s)
        self._notify()
        return token

    def active(self) -> bool:
        """Ob ein gültiges, unbenutztes Token offen ist (sonst ist der Endpunkt aus)."""
        self._prune()
        return bool(self._pending)

    def remaining(self) -> list[float]:
        """Restlaufzeit in Sekunden je offenem Token (leer: Endpunkt aus)."""
        self._prune()
        now = self._clock()
        return [upload.expires - now for upload in self._pending.values()]

    def peek(self, token: object) -> PendingUpload | None:
        """Upload zu einem gültigen Token, ohne es zu verbrauchen; sonst None."""
        self._prune()
        if not isinstance(token, str) or not token or len(token) > MAX_TOKEN_CHARS:
            return None
        return self._pending.get(_key(token))

    def consume(self, token: str) -> PendingUpload | None:
        """Token einlösen (danach ungültig); None, wenn es nicht (mehr) gilt."""
        if self.peek(token) is None:
            return None
        upload = self._pending.pop(_key(token), None)
        self._notify()
        return upload

    def clear(self) -> None:
        """Alle offenen Tokens verwerfen (Tool ausgeschaltet)."""
        if self._pending:
            self._pending.clear()
            self._notify()


def detect_type(data: bytes) -> str | None:
    """Dateityp an den ersten Bytes: ``jpeg``, ``png``, ``gif``, ``webp``, ``heic``, ``pdf``; sonst None."""
    checks = (
        ("jpeg", data.startswith(b"\xff\xd8\xff")),
        ("png", data.startswith(b"\x89PNG\r\n\x1a\n")),
        ("gif", data.startswith((b"GIF87a", b"GIF89a"))),
        ("webp", len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP"),
        ("heic", len(data) >= 12 and data[4:8] == b"ftyp" and data[8:12] in _HEIF_BRANDS),
        ("pdf", data.startswith(b"%PDF-")),
    )
    return next((kind for kind, matches in checks if matches), None)


def extension_type(name: str) -> str | None:
    """Typ, den die Dateiendung von ``name`` verlangt; None, wenn die Endung nicht erlaubt ist oder fehlt."""
    stem, dot, extension = name.rpartition(".")
    if not dot or not stem:
        return None
    return EXTENSION_TYPES.get(extension.lower())
