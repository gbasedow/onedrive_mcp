"""Dateiarten für den Direkt-Upload (D46, D51) – frei von Home-Assistant-Imports.

Erlaubt ist, was sich an den Bytes sicher erkennen lässt und beim Öffnen keinen Code ausführen kann. Jede Art gehört
zu einer Gruppe, die im Konfigurationsdialog einzeln abschaltbar ist (``direct_upload_types``). Die Dateiendung legt die
erwartete Art fest, der Inhalt muss dazu passen (:func:`check_content`).

Bewusst nicht erlaubt (D51): Programme und Skripte, Office-Dateien mit Makros oder ActiveX, die alten Office-Formate
(``.doc``/``.xls``/``.ppt``: Makros sind ohne vollständiges Einlesen nicht sicher zu erkennen), HTML und SVG (können
Skripte enthalten) und Archive (Inhalt nicht prüfbar).
"""

from __future__ import annotations

import io
import re
import zipfile
from collections.abc import Callable, Iterable, Mapping
from typing import Any, Final

from .const import CONF_DIRECT_UPLOAD_TYPES

# Gruppen in der Reihenfolge des Dialogs; Audio/Video ist standardmäßig aus (groß, selten gebraucht).
GROUP_IMAGES: Final = "images"
GROUP_PDF: Final = "pdf"
GROUP_OFFICE: Final = "office"
GROUP_OPENDOCUMENT: Final = "opendocument"
GROUP_TEXT: Final = "text"
GROUP_MEDIA: Final = "media"
GROUPS: Final = (GROUP_IMAGES, GROUP_PDF, GROUP_OFFICE, GROUP_OPENDOCUMENT, GROUP_TEXT, GROUP_MEDIA)
DEFAULT_GROUPS: Final = (GROUP_IMAGES, GROUP_PDF, GROUP_OFFICE, GROUP_OPENDOCUMENT, GROUP_TEXT)

# Ergebnis von check_content außer "passt" (None): Codes für Antwort und Audit-Log.
TYPE_MISMATCH: Final = "type_mismatch"
MACROS_NOT_ALLOWED: Final = "macros_not_allowed"

# Was beim Prüfen eines ZIP-Containers höchstens gelesen wird (Verzeichnis-Einträge wie [Content_Types].xml).
_MAX_ZIP_MEMBER_BYTES: Final = 1024 * 1024

# Marken (major brand) im ``ftyp``-Kasten; AVIF (``avif``) gehört nicht zu HEIC.
_HEIF_BRANDS: Final = frozenset({b"heic", b"heix", b"hevc", b"hevx", b"heim", b"heis", b"mif1", b"msf1"})
_M4A_BRANDS: Final = frozenset({b"M4A ", b"M4B "})
_MP4_BRANDS: Final = frozenset({b"isom", b"iso2", b"iso3", b"iso4", b"iso5", b"iso6", b"mp41", b"mp42", b"avc1", b"M4V ", b"dash", b"MSNV"})
_MOV_BRANDS: Final = frozenset({b"qt  "})
# Ältere QuickTime-Dateien beginnen ohne ``ftyp`` direkt mit einem dieser Kästen.
_MOV_ATOMS: Final = frozenset({b"moov", b"mdat", b"wide", b"free", b"skip", b"pnot"})
# Größen des DIB-Kopfs einer BMP-Datei (BITMAPCOREHEADER bis BITMAPV5HEADER).
_BMP_HEADER_SIZES: Final = frozenset({12, 40, 52, 56, 64, 108, 124})
# Steuerzeichen, die in Textdateien nicht vorkommen dürfen (erlaubt: Tabulator, Zeilenvorschub, Seitenvorschub,
# Wagenrücklauf). Geprüft auf den Bytes: In UTF-8 und Windows-1252 sind diese Werte immer genau dieses Zeichen.
_TEXT_FORBIDDEN: Final = re.compile(rb"[\x00-\x08\x0b\x0e-\x1f\x7f]")

_OOXML_MAIN: Final = {
    "docx": b"application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml",
    "xlsx": b"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml",
    "pptx": b"application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml",
}
_ODF_MIMETYPES: Final = {
    "odt": b"application/vnd.oasis.opendocument.text",
    "ods": b"application/vnd.oasis.opendocument.spreadsheet",
    "odp": b"application/vnd.oasis.opendocument.presentation",
}


def _ftyp(data: bytes) -> bytes | None:
    return data[8:12] if len(data) >= 12 and data[4:8] == b"ftyp" else None


def _is_jpeg(data: bytes) -> bool:
    return data.startswith(b"\xff\xd8\xff")


def _is_png(data: bytes) -> bool:
    return data.startswith(b"\x89PNG\r\n\x1a\n")


def _is_gif(data: bytes) -> bool:
    return data.startswith((b"GIF87a", b"GIF89a"))


def _is_webp(data: bytes) -> bool:
    return len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP"


def _is_heic(data: bytes) -> bool:
    return _ftyp(data) in _HEIF_BRANDS


def _is_tiff(data: bytes) -> bool:
    # Klassisches TIFF und BigTIFF, beide Byte-Reihenfolgen.
    return data.startswith((b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+"))


def _is_bmp(data: bytes) -> bool:
    # "BM" allein ist zu schwach (Text kann so beginnen); der DIB-Kopf muss eine bekannte Größe haben.
    return len(data) >= 26 and data[:2] == b"BM" and int.from_bytes(data[14:18], "little") in _BMP_HEADER_SIZES


def _is_pdf(data: bytes) -> bool:
    return data.startswith(b"%PDF-")


def _is_mp3(data: bytes) -> bool:
    # ID3-Kopf oder direkt ein MPEG-Audio-Frame (11 gesetzte Sync-Bits, Layer III).
    return data.startswith(b"ID3") or (len(data) >= 2 and data[0] == 0xFF and data[1] & 0xE6 == 0xE2)


def _is_m4a(data: bytes) -> bool:
    return _ftyp(data) in _M4A_BRANDS


def _is_mp4(data: bytes) -> bool:
    return _ftyp(data) in _MP4_BRANDS


def _is_mov(data: bytes) -> bool:
    return _ftyp(data) in _MOV_BRANDS or (len(data) >= 8 and data[4:8] in _MOV_ATOMS)


def _is_text(data: bytes) -> bool:
    """Lesbarer Text: UTF-8 (auch mit BOM) oder Windows-1252 (CSV aus Excel), ohne Nullbytes und Steuerzeichen."""
    if _TEXT_FORBIDDEN.search(data):
        return False
    for encoding in ("utf-8", "cp1252"):
        try:
            data.decode(encoding)
        except UnicodeDecodeError:
            continue
        return True
    return False


def _zip(data: bytes) -> zipfile.ZipFile | None:
    if not data.startswith(b"PK\x03\x04"):
        return None
    try:
        return zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile, NotImplementedError, ValueError, OSError, EOFError:
        return None


def _read_member(archive: zipfile.ZipFile, info: zipfile.ZipInfo) -> bytes | None:
    if info.file_size > _MAX_ZIP_MEMBER_BYTES:
        return None
    try:
        return archive.read(info)
    except zipfile.BadZipFile, NotImplementedError, RuntimeError, ValueError, OSError, EOFError:
        return None


def _ooxml_check(kind: str) -> Callable[[bytes], str | None]:
    """Office (DOCX/XLSX/PPTX): ZIP mit ``[Content_Types].xml`` des passenden Hauptteils, ohne Makros und ActiveX."""

    def check(data: bytes) -> str | None:
        archive = _zip(data)
        if archive is None:
            return TYPE_MISMATCH
        with archive:
            try:
                info = archive.getinfo("[Content_Types].xml")
            except KeyError:
                return TYPE_MISMATCH
            types = _read_member(archive, info)
            if types is None:
                return TYPE_MISMATCH
            names = [name.lower() for name in archive.namelist()]
        lowered = types.lower()
        if b"macroenabled" in lowered or any("vbaproject" in name or "activex/" in name for name in names):
            return MACROS_NOT_ALLOWED
        # Bytevergleich statt XML-Parser: unbekannte XML-Dateien werden hier nie geparst.
        return None if _OOXML_MAIN[kind] in types else TYPE_MISMATCH

    return check


def _odf_check(kind: str) -> Callable[[bytes], str | None]:
    """OpenDocument (ODT/ODS/ODP): ZIP mit ``mimetype`` als erstem Eintrag, ohne Basic-Makros und Skripte."""

    def check(data: bytes) -> str | None:
        archive = _zip(data)
        if archive is None:
            return TYPE_MISMATCH
        with archive:
            entries = archive.infolist()
            if not entries or entries[0].filename != "mimetype":
                return TYPE_MISMATCH
            mimetype = _read_member(archive, entries[0])
            names = [entry.filename.lower() for entry in entries]
        if any(name.startswith(("basic/", "scripts/")) for name in names):
            return MACROS_NOT_ALLOWED
        return None if mimetype is not None and mimetype.strip() == _ODF_MIMETYPES[kind] else TYPE_MISMATCH

    return check


def _simple(test: Callable[[bytes], bool]) -> Callable[[bytes], str | None]:
    return lambda data: None if test(data) else TYPE_MISMATCH


# Art -> (Gruppe, Endungen, Prüfung). Die Art ist zugleich der Name in Meldungen.
_KINDS: Final[dict[str, tuple[str, tuple[str, ...], Callable[[bytes], str | None]]]] = {
    "jpeg": (GROUP_IMAGES, ("jpg", "jpeg"), _simple(_is_jpeg)),
    "png": (GROUP_IMAGES, ("png",), _simple(_is_png)),
    "gif": (GROUP_IMAGES, ("gif",), _simple(_is_gif)),
    "webp": (GROUP_IMAGES, ("webp",), _simple(_is_webp)),
    "heic": (GROUP_IMAGES, ("heic", "heif"), _simple(_is_heic)),
    "tiff": (GROUP_IMAGES, ("tif", "tiff"), _simple(_is_tiff)),
    "bmp": (GROUP_IMAGES, ("bmp",), _simple(_is_bmp)),
    "pdf": (GROUP_PDF, ("pdf",), _simple(_is_pdf)),
    "docx": (GROUP_OFFICE, ("docx",), _ooxml_check("docx")),
    "xlsx": (GROUP_OFFICE, ("xlsx",), _ooxml_check("xlsx")),
    "pptx": (GROUP_OFFICE, ("pptx",), _ooxml_check("pptx")),
    "odt": (GROUP_OPENDOCUMENT, ("odt",), _odf_check("odt")),
    "ods": (GROUP_OPENDOCUMENT, ("ods",), _odf_check("ods")),
    "odp": (GROUP_OPENDOCUMENT, ("odp",), _odf_check("odp")),
    "text": (GROUP_TEXT, ("txt", "md", "csv", "tsv", "json"), _simple(_is_text)),
    "mp3": (GROUP_MEDIA, ("mp3",), _simple(_is_mp3)),
    "m4a": (GROUP_MEDIA, ("m4a",), _simple(_is_m4a)),
    "mp4": (GROUP_MEDIA, ("mp4",), _simple(_is_mp4)),
    "mov": (GROUP_MEDIA, ("mov",), _simple(_is_mov)),
}
_EXTENSIONS: Final[dict[str, str]] = {extension: kind for kind, (_, extensions, _) in _KINDS.items() for extension in extensions}


def extension_kind(name: str) -> str | None:
    """Art, die die Dateiendung von ``name`` verlangt; None ohne Endung oder bei einer unbekannten Endung."""
    stem, dot, extension = name.rpartition(".")
    if not dot or not stem:
        return None
    return _EXTENSIONS.get(extension.lower())


def kind_group(kind: str) -> str:
    """Gruppe einer Art."""
    return _KINDS[kind][0]


def check_content(kind: str, data: bytes) -> str | None:
    """None, wenn ``data`` eine Datei der Art ``kind`` ist; sonst ``type_mismatch`` oder ``macros_not_allowed``."""
    return _KINDS[kind][2](data)


def allowed_groups(options: Mapping[str, Any]) -> tuple[str, ...]:
    """Eingeschaltete Gruppen aus den Optionen (Dialog-Reihenfolge); fehlt die Option oder ist sie unbrauchbar: Standard."""
    chosen = options.get(CONF_DIRECT_UPLOAD_TYPES)
    if not isinstance(chosen, list | tuple) or not all(isinstance(group, str) for group in chosen):
        return DEFAULT_GROUPS
    return tuple(group for group in GROUPS if group in chosen)


def allowed_extensions(groups: Iterable[str]) -> list[str]:
    """Dateiendungen der Gruppen ``groups`` in Katalogreihenfolge."""
    wanted = set(groups)
    return [extension for _, (group, extensions, _) in _KINDS.items() if group in wanted for extension in extensions]
