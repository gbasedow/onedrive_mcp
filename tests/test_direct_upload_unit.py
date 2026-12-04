"""Direkt-Upload (M8, D46, D48) ohne Home Assistant: Einmal-Tokens, Dateityp, Dateiname, Basisordner, Graph-Adressen."""

from __future__ import annotations

from http import HTTPStatus

import pytest

from custom_components.onedrive_mcp.client.graph import (
    child_content_url,
    child_upload_session_url,
    describe_request,
)
from custom_components.onedrive_mcp.const import CONF_UPLOAD_TOKEN_TTL_MIN, MAX_PENDING_UPLOAD_TOKENS
from custom_components.onedrive_mcp.direct_upload import UploadTokens, detect_type, extension_type
from custom_components.onedrive_mcp.mcp.tools.direct_upload import upload_token_ttl_minutes
from custom_components.onedrive_mcp.upload_http import UploadError, parse_filename

JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00" + b"\x00" * 20
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 20
GIF = b"GIF89a" + b"\x00" * 20
WEBP = b"RIFF\x10\x00\x00\x00WEBPVP8 " + b"\x00" * 20
HEIC = b"\x00\x00\x00\x18ftypheic\x00\x00\x00\x00" + b"\x00" * 20
PDF = b"%PDF-1.7\n" + b"\x00" * 20


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


# --------------------------------------------------------------------------- Einmal-Tokens


def test_token_is_single_use_and_not_stored_in_plain() -> None:
    tokens = UploadTokens()
    token = tokens.issue(destination="/Obsidian", folder_id="F!1", user="u1", ttl_s=60)
    assert len(token) >= 43  # 256 Bit, URL-sicher
    assert tokens.active()
    assert token not in tokens._pending
    pending = tokens.peek(token)
    assert pending is not None
    assert (pending.destination, pending.folder_id, pending.user) == ("/Obsidian", "F!1", "u1")
    assert tokens.peek(token) is not None  # peek verbraucht nicht
    assert tokens.consume(token) == pending
    assert tokens.consume(token) is None
    assert tokens.peek(token) is None
    assert not tokens.active()


def test_token_expires() -> None:
    clock = _Clock()
    tokens = UploadTokens(clock=clock)
    token = tokens.issue(destination="/A", folder_id="F!1", user=None, ttl_s=120)
    clock.now += 119.9
    assert tokens.active()
    assert tokens.peek(token) is not None
    clock.now += 0.1
    assert tokens.peek(token) is None
    assert tokens.consume(token) is None
    assert not tokens.active()


@pytest.mark.parametrize("bad", [None, "", 5, b"bytes", "x" * 101])
def test_unusable_tokens(bad: object) -> None:
    tokens = UploadTokens()
    tokens.issue(destination="/A", folder_id="F!1", user=None, ttl_s=60)
    assert tokens.peek(bad) is None


def test_wrong_token_does_not_match() -> None:
    tokens = UploadTokens()
    token = tokens.issue(destination="/A", folder_id="F!1", user=None, ttl_s=60)
    assert tokens.peek(token[:-1] + ("A" if token[-1] != "A" else "B")) is None
    assert tokens.consume(token + "x") is None
    assert tokens.peek(token) is not None


def test_clear_and_limit_of_pending_tokens() -> None:
    tokens = UploadTokens()
    issued = [tokens.issue(destination=f"/A{i}", folder_id="F!1", user=None, ttl_s=60) for i in range(MAX_PENDING_UPLOAD_TOKENS + 1)]
    assert tokens.peek(issued[0]) is None  # das älteste fällt weg
    assert all(tokens.peek(token) is not None for token in issued[1:])
    tokens.clear()
    assert not tokens.active()
    assert all(tokens.peek(token) is None for token in issued)


def test_listeners_and_remaining() -> None:
    clock = _Clock()
    tokens = UploadTokens(clock=clock)
    calls: list[int] = []
    remove = tokens.add_listener(lambda: calls.append(1))
    assert tokens.remaining() == []
    tokens.clear()  # nichts offen: keine Meldung
    assert calls == []
    first = tokens.issue(destination="/A", folder_id="F!1", user=None, ttl_s=60)
    tokens.issue(destination="/B", folder_id="F!2", user=None, ttl_s=120)
    assert len(calls) == 2
    clock.now += 10
    assert sorted(tokens.remaining()) == [50, 110]
    assert tokens.consume("falsch") is None  # ungültig: keine Meldung
    assert len(calls) == 2
    assert tokens.consume(first) is not None
    assert len(calls) == 3
    clock.now += 200  # Ablauf meldet niemand; remaining() ist danach leer
    assert tokens.remaining() == []
    assert len(calls) == 3
    tokens.issue(destination="/C", folder_id="F!3", user=None, ttl_s=60)
    tokens.clear()
    assert len(calls) == 5
    remove()
    remove()  # doppelt abmelden schadet nicht
    tokens.issue(destination="/D", folder_id="F!4", user=None, ttl_s=60)
    assert len(calls) == 5


def test_tokens_differ() -> None:
    tokens = UploadTokens()
    assert len({tokens.issue(destination="/A", folder_id="F!1", user=None, ttl_s=60) for _ in range(5)}) == 5


# --------------------------------------------------------------------------- Dateityp


@pytest.mark.parametrize(("data", "kind"), [(JPEG, "jpeg"), (PNG, "png"), (GIF, "gif"), (WEBP, "webp"), (HEIC, "heic"), (PDF, "pdf")])
def test_detect_type(data: bytes, kind: str) -> None:
    assert detect_type(data) == kind


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"MZ\x90\x00" + b"\x00" * 20,  # Windows-Programm
        b"PK\x03\x04" + b"\x00" * 20,  # ZIP
        b"\x00\x00\x00\x18ftypavif\x00\x00\x00\x00" + b"\x00" * 20,  # AVIF ist kein HEIC
        b"RIFF\x10\x00\x00\x00WAVEfmt " + b"\x00" * 20,  # WAV, nicht WebP
        b"GIF88a" + b"\x00" * 20,
        b"%PDF",
        b"<html>",
    ],
)
def test_detect_type_rejects(data: bytes) -> None:
    assert detect_type(data) is None


EXTENSIONS = [("a.jpg", "jpeg"), ("a.JPEG", "jpeg"), ("b.png", "png"), ("c.gif", "gif"), ("d.webp", "webp")]
EXTENSIONS += [("e.heic", "heic"), ("e.HEIF", "heic"), ("f.pdf", "pdf"), ("x.y.pdf", "pdf")]


@pytest.mark.parametrize(("name", "kind"), EXTENSIONS)
def test_extension_type(name: str, kind: str) -> None:
    assert extension_type(name) == kind


@pytest.mark.parametrize("name", ["a.exe", "a", ".jpg", "a.jpg.exe", "a.svg", "a.html", "a."])
def test_extension_type_rejects(name: str) -> None:
    assert extension_type(name) is None


# --------------------------------------------------------------------------- Dateiname aus dem Header


def test_parse_filename_percent_encoded_utf8() -> None:
    assert parse_filename("Beleg%20M%C3%BCller.jpg") == ("Beleg Müller.jpg", "jpeg")
    assert parse_filename("  scan.pdf ") == ("scan.pdf", "pdf")


@pytest.mark.parametrize(
    ("raw", "status", "code"),
    [
        (None, HTTPStatus.BAD_REQUEST, "filename_missing"),
        ("   ", HTTPStatus.BAD_REQUEST, "filename_missing"),
        ("a%2Fb.jpg", HTTPStatus.BAD_REQUEST, "invalid_filename"),  # kodierter Schrägstrich
        ("../a.jpg", HTTPStatus.BAD_REQUEST, "invalid_filename"),
        ("..", HTTPStatus.BAD_REQUEST, "invalid_filename"),
        ("%2E%2E", HTTPStatus.BAD_REQUEST, "invalid_filename"),
        ("a%3A.jpg", HTTPStatus.BAD_REQUEST, "invalid_filename"),  # ':' in OneDrive verboten
        ("a%0A.jpg", HTTPStatus.BAD_REQUEST, "invalid_filename"),  # Steuerzeichen
        ("%FF.jpg", HTTPStatus.BAD_REQUEST, "invalid_filename"),  # kein UTF-8
        ("x" * 252 + ".jpg", HTTPStatus.BAD_REQUEST, "invalid_filename"),  # 256 Zeichen
        ("x" * 5000, HTTPStatus.BAD_REQUEST, "invalid_filename"),
        ("a.exe", HTTPStatus.UNSUPPORTED_MEDIA_TYPE, "type_not_allowed"),
        ("notiz", HTTPStatus.UNSUPPORTED_MEDIA_TYPE, "type_not_allowed"),
    ],
)
def test_parse_filename_rejects(raw: str | None, status: HTTPStatus, code: str) -> None:
    with pytest.raises(UploadError) as err:
        parse_filename(raw)
    assert (err.value.status, err.value.code) == (status, code)


def test_parse_filename_longest_allowed() -> None:
    name = "x" * 251 + ".jpg"  # 255 Zeichen
    assert parse_filename(name) == (name, "jpeg")


# --------------------------------------------------------------------------- Gültigkeit


@pytest.mark.parametrize(
    ("value", "minutes"), [(None, 2), (5, 5), (5.0, 5), (1, 1), (30, 30), (0, 2), (31, 2), (2.5, 2), (True, 2), ("7", 2)]
)
def test_upload_token_ttl_minutes(value: object, minutes: int) -> None:
    options = {} if value is None else {CONF_UPLOAD_TOKEN_TTL_MIN: value}
    assert upload_token_ttl_minutes(options) == minutes


# --------------------------------------------------------------------------- Graph-Adressen


def test_child_urls_and_log_description() -> None:
    url = child_content_url("ABC!101", "Beleg Müller.jpg")
    assert url is not None
    assert str(url) == "https://graph.microsoft.com/v1.0/me/drive/items/ABC!101:/Beleg%20M%C3%BCller.jpg:/content"
    session = child_upload_session_url("ABC!101", "a.pdf")
    assert session is not None
    assert str(session).endswith("/me/drive/items/ABC!101:/a.pdf:/createUploadSession")
    # Logs nennen weder ID noch Dateinamen.
    assert describe_request(url) == "/me/drive/items/<id>:<path>:/content"
    assert describe_request(session) == "/me/drive/items/<id>:<path>:/createUploadSession"


@pytest.mark.parametrize(("folder_id", "name"), [("../x", "a.jpg"), ("A B", "a.jpg"), ("ABC!1", ""), ("ABC!1", "a/b.jpg")])
def test_child_urls_reject(folder_id: str, name: str) -> None:
    assert child_content_url(folder_id, name) is None
    assert child_upload_session_url(folder_id, name) is None
