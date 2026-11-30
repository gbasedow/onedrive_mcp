"""Dateiinhalte für Claude aufbereiten (D18) – frei von Home-Assistant-Imports, teils blockierend (PDF).

Dateien aus OneDrive sind externe Daten (CLAUDE.md §3). Ob ein Bild oder PDF vorliegt, wird an den Bytes erkannt, nicht
nur an Endung oder gemeldetem MIME-Typ. Es wird nichts ausgeführt: PDFs liefern nur Text (``pypdf``), Bilder werden
unverändert durchgereicht. Text wird von Steuerzeichen und Bidi-Steuerzeichen befreit.
"""

from __future__ import annotations

import io
import unicodedata
from typing import Final

MIME_PDF: Final = "application/pdf"
IMAGE_TYPES: Final = frozenset({"image/png", "image/jpeg", "image/gif", "image/webp"})
IMAGE_EXTENSIONS: Final = frozenset({"jpg", "jpeg", "png", "gif", "webp"})
TEXT_EXTENSIONS: Final = frozenset(
    {
        *("txt", "md", "markdown", "csv", "tsv", "json", "xml", "yaml", "yml", "toml", "ini", "cfg", "conf", "log"),
        *("html", "htm", "css", "js", "ts", "py", "sh", "ps1", "bat", "sql", "ics", "vcf", "srt", "tex", "rst"),
    }
)
TEXT_MIME_TYPES: Final = frozenset(
    {"application/json", "application/xml", "application/x-yaml", "application/yaml", "application/javascript", "application/sql"}
)
# Bidi-Steuerzeichen, mit denen sich Text optisch verfälschen lässt (Trojan Source).
_BIDI: Final = frozenset(map(chr, (0x200E, 0x200F, *range(0x202A, 0x202F), *range(0x2066, 0x206A))))


class ExtractionError(Exception):
    """Inhalt nicht als Text lesbar; ``code`` ist ein fester Grund."""

    def __init__(self, code: str) -> None:
        """Grund speichern."""
        super().__init__(code)
        self.code = code


def classify(name: str, mime_type: str | None) -> str:
    """Erwartete Art anhand von Endung und gemeldetem MIME-Typ: ``image``, ``pdf``, ``text`` oder ``other``."""
    extension = name.rsplit(".", 1)[1].lower() if "." in name else ""
    mime = (mime_type or "").split(";", 1)[0].strip().lower()
    if extension in IMAGE_EXTENSIONS or mime in IMAGE_TYPES:
        return "image"
    if extension == "pdf" or mime == MIME_PDF:
        return "pdf"
    if extension in TEXT_EXTENSIONS or mime.startswith("text/") or mime in TEXT_MIME_TYPES:
        return "text"
    return "other"


def detect_image(data: bytes) -> str | None:
    """MIME-Typ eines Bildes anhand der ersten Bytes; None, wenn es keines der unterstützten Formate ist."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def is_pdf(data: bytes) -> bool:
    """PDF-Kennung in den ersten 1024 Bytes (wie es Leseprogramme zulassen)."""
    return b"%PDF-" in data[:1024]


def clean_content(text: str) -> str:
    """Zeilenenden vereinheitlichen; Steuerzeichen (außer Tab/Zeilenumbruch) und Bidi-Steuerzeichen entfernen."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return "".join(char for char in text if char not in _BIDI and (char in "\n\t" or unicodedata.category(char) != "Cc"))


def decode_text(data: bytes) -> str | None:
    """Bytes als Text lesen (BOM, UTF-8, sonst Windows-1252); None, wenn es offensichtlich kein Text ist (NUL-Bytes)."""
    for bom, encoding in ((b"\xef\xbb\xbf", "utf-8"), (b"\xff\xfe", "utf-16-le"), (b"\xfe\xff", "utf-16-be")):
        if data.startswith(bom):
            try:
                return clean_content(data[len(bom) :].decode(encoding))
            except UnicodeDecodeError:
                return None
    if b"\x00" in data:
        return None
    try:
        return clean_content(data.decode("utf-8"))
    except UnicodeDecodeError:
        return clean_content(data.decode("cp1252", errors="replace"))


def pdf_text(data: bytes, *, max_pages: int, max_chars: int) -> tuple[str, list[str]]:
    """Text eines PDFs (blockierend, im Executor aufrufen). Gibt (Text, Hinweise) zurück.

    Hinweise: ``pdf_pages_truncated``, ``text_truncated_at_source``, ``no_text_found`` (z. B. gescanntes PDF).
    Fehler: ``ExtractionError("pdf_encrypted" | "extraction_failed")``.
    """
    # Erst hier importiert: nur nötig, wenn wirklich ein PDF gelesen wird.
    from pypdf import PdfReader  # noqa: PLC0415
    from pypdf.errors import FileNotDecryptedError, PdfReadError  # noqa: PLC0415

    warnings: list[str] = []
    try:
        reader = PdfReader(io.BytesIO(data), strict=False)
        if reader.is_encrypted and not reader.decrypt(""):
            raise ExtractionError("pdf_encrypted")
        parts: list[str] = []
        total = 0
        has_text = False
        for number, page in enumerate(reader.pages, start=1):
            if number > max_pages:
                warnings.append("pdf_pages_truncated")
                break
            page_text = page.extract_text() or ""
            parts.append(f"[page {number}]\n{page_text}")
            total += len(page_text)
            has_text = has_text or bool(page_text.strip())
            if total > max_chars:
                warnings.append("text_truncated_at_source")
                break
    except FileNotDecryptedError as err:
        raise ExtractionError("pdf_encrypted") from err
    except (PdfReadError, ValueError, KeyError, TypeError) as err:
        # pypdf meldet beschädigte Dateien nicht immer als PdfReadError.
        raise ExtractionError("extraction_failed") from err
    if not has_text:
        warnings.append("no_text_found")
    return clean_content("\n\n".join(parts))[:max_chars], warnings
