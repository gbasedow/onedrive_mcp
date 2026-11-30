"""Inhaltsaufbereitung (D18): Art, Bilderkennung an Bytes, Textdekodierung, Bereinigung, PDF-Text."""

from __future__ import annotations

import pytest

from custom_components.onedrive_mcp.extract import (
    ExtractionError,
    classify,
    clean_content,
    decode_text,
    detect_image,
    is_pdf,
    pdf_text,
)

from .pdfs import pdf_with_text, pdf_without_text

RLO = chr(0x202E)  # Bidi-Steuerzeichen; bewusst nicht als Literal im Quelltext
LRI = chr(0x2066)
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16


@pytest.mark.parametrize(
    ("name", "mime", "kind"),
    [
        ("foto.JPG", None, "image"),
        ("bild", "image/png", "image"),
        ("x.webp", "application/octet-stream", "image"),
        ("rechnung.pdf", None, "pdf"),
        ("ohne-endung", "application/pdf", "pdf"),
        ("notizen.md", None, "text"),
        ("daten.csv", "text/csv", "text"),
        ("config", "application/json; charset=utf-8", "text"),
        ("x.unbekannt", "text/plain", "text"),
        ("brief.docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document", "other"),
        ("archiv.zip", "application/zip", "other"),
        ("bild.svg", "image/svg+xml", "other"),
        ("", None, "other"),
    ],
)
def test_classify(name: str, mime: str | None, kind: str) -> None:
    assert classify(name, mime) == kind


@pytest.mark.parametrize(
    ("data", "mime"),
    [
        (PNG, "image/png"),
        (b"\xff\xd8\xff\xe0" + b"x" * 10, "image/jpeg"),
        (b"GIF89a" + b"x" * 10, "image/gif"),
        (b"GIF87a", "image/gif"),
        (b"RIFF\x10\x00\x00\x00WEBPVP8 ", "image/webp"),
        (b"RIFF\x10\x00\x00\x00WAVEfmt ", None),
        (b"<svg xmlns='http://www.w3.org/2000/svg'/>", None),
        (b"%PDF-1.4", None),
        (b"", None),
    ],
)
def test_detect_image(data: bytes, mime: str | None) -> None:
    assert detect_image(data) == mime


def test_is_pdf() -> None:
    assert is_pdf(b"%PDF-1.7\n")
    assert is_pdf(b"\n\n%PDF-1.4")  # Leseprogramme erlauben Vorspann
    assert not is_pdf(b"x" * 1100 + b"%PDF-1.4")
    assert not is_pdf(PNG)


def test_decode_text() -> None:
    assert decode_text("Grüße\r\nZeile 2\rZeile 3".encode()) == "Grüße\nZeile 2\nZeile 3"
    assert decode_text("Grüße".encode("cp1252")) == "Grüße"
    assert decode_text(b"\xef\xbb\xbf" + b"mit BOM") == "mit BOM"
    assert decode_text(b"\xff\xfe" + "UTF-16".encode("utf-16-le")) == "UTF-16"
    assert decode_text(b"\xfe\xff" + "UTF-16".encode("utf-16-be")) == "UTF-16"
    assert decode_text(b"binary\x00data") is None
    assert decode_text(b"") == ""


def test_clean_content_removes_control_and_bidi() -> None:
    text = f"a\tb\nc\x07d{RLO}e{LRI}f\x1bg"
    assert clean_content(text) == "a\tb\ncdefg"


def test_pdf_text() -> None:
    text, warnings = pdf_text(pdf_with_text("Hallo Welt", "Seite zwei"), max_pages=10, max_chars=10_000)
    assert "[page 1]" in text
    assert "Hallo Welt" in text
    assert "[page 2]" in text
    assert "Seite zwei" in text
    assert warnings == []


def test_pdf_text_limits() -> None:
    text, warnings = pdf_text(pdf_with_text("eins", "zwei", "drei"), max_pages=2, max_chars=10_000)
    assert "drei" not in text
    assert warnings == ["pdf_pages_truncated"]

    text, warnings = pdf_text(pdf_with_text("x" * 50, "y" * 50), max_pages=10, max_chars=30)
    assert len(text) == 30
    assert "text_truncated_at_source" in warnings


def test_pdf_without_text() -> None:
    _text, warnings = pdf_text(pdf_without_text(), max_pages=10, max_chars=1000)
    assert warnings == ["no_text_found"]


def test_broken_pdf() -> None:
    with pytest.raises(ExtractionError) as err:
        pdf_text(b"%PDF-1.4\nkaputt", max_pages=10, max_chars=1000)
    assert err.value.code == "extraction_failed"
