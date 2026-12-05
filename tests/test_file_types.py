"""Dateiarten für den Direkt-Upload (D51): Endung, Erkennung am Inhalt, Makros, Gruppen – ohne Home Assistant."""

from __future__ import annotations

import io
import zipfile

import pytest

from custom_components.onedrive_mcp.const import CONF_DIRECT_UPLOAD_TYPES
from custom_components.onedrive_mcp.file_types import (
    DEFAULT_GROUPS,
    GROUP_IMAGES,
    GROUP_MEDIA,
    GROUP_TEXT,
    GROUPS,
    MACROS_NOT_ALLOWED,
    TYPE_MISMATCH,
    allowed_extensions,
    allowed_groups,
    check_content,
    extension_kind,
    kind_group,
)

JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00" + b"\x00" * 20
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 20
GIF = b"GIF89a" + b"\x00" * 20
WEBP = b"RIFF\x10\x00\x00\x00WEBPVP8 " + b"\x00" * 20
HEIC = b"\x00\x00\x00\x18ftypheic\x00\x00\x00\x00" + b"\x00" * 20
TIFF = b"II*\x00\x08\x00\x00\x00" + b"\x00" * 20
TIFF_BE = b"MM\x00*\x00\x00\x00\x08" + b"\x00" * 20
BMP = b"BM" + (70).to_bytes(4, "little") + b"\x00" * 4 + (54).to_bytes(4, "little") + (40).to_bytes(4, "little") + b"\x00" * 20
PDF = b"%PDF-1.7\n" + b"\x00" * 20
MP3_ID3 = b"ID3\x04\x00\x00" + b"\x00" * 20
MP3_FRAME = b"\xff\xfb\x90\x64" + b"\x00" * 20
M4A = b"\x00\x00\x00\x20ftypM4A \x00\x00\x00\x00" + b"\x00" * 20
MP4 = b"\x00\x00\x00\x20ftypisom\x00\x00\x02\x00" + b"\x00" * 20
MOV = b"\x00\x00\x00\x14ftypqt  \x00\x00\x00\x00" + b"\x00" * 20
MOV_OLD = b"\x00\x00\x00\x08wide" + b"\x00" * 20

OOXML_TYPES = {
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml",
    "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml",
}
ODF_TYPES = {
    "odt": "application/vnd.oasis.opendocument.text",
    "ods": "application/vnd.oasis.opendocument.spreadsheet",
    "odp": "application/vnd.oasis.opendocument.presentation",
}


def _zip(entries: list[tuple[str, bytes]], *, stored_first: bool = False) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for index, (name, data) in enumerate(entries):
            compression = zipfile.ZIP_STORED if stored_first and index == 0 else zipfile.ZIP_DEFLATED
            archive.writestr(name, data, compress_type=compression)
    return buffer.getvalue()


def _ooxml(main_type: str, *extra: tuple[str, bytes]) -> bytes:
    types = (
        '<?xml version="1.0" encoding="UTF-8"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        f'<Override PartName="/main.xml" ContentType="{main_type}"/></Types>'
    ).encode()
    return _zip([("[Content_Types].xml", types), ("_rels/.rels", b"<Relationships/>"), ("main.xml", b"<doc/>"), *extra])


def _odf(mimetype: str, *extra: tuple[str, bytes], mimetype_first: bool = True) -> bytes:
    entries = [("mimetype", mimetype.encode()), ("content.xml", b"<office:document-content/>"), *extra]
    if not mimetype_first:
        entries.reverse()
    return _zip(entries, stored_first=True)


# --------------------------------------------------------------------------- Endung


@pytest.mark.parametrize(
    ("name", "kind"),
    [
        ("a.jpg", "jpeg"),
        ("a.JPEG", "jpeg"),
        ("b.png", "png"),
        ("e.HEIF", "heic"),
        ("scan.tif", "tiff"),
        ("scan.TIFF", "tiff"),
        ("alt.bmp", "bmp"),
        ("x.y.pdf", "pdf"),
        ("Bericht.docx", "docx"),
        ("Tabelle.XLSX", "xlsx"),
        ("Folien.pptx", "pptx"),
        ("brief.odt", "odt"),
        ("tabelle.ods", "ods"),
        ("folien.odp", "odp"),
        ("notiz.md", "text"),
        ("daten.csv", "text"),
        ("daten.tsv", "text"),
        ("a.txt", "text"),
        ("a.json", "text"),
        ("lied.mp3", "mp3"),
        ("memo.m4a", "m4a"),
        ("clip.mp4", "mp4"),
        ("clip.MOV", "mov"),
    ],
)
def test_extension_kind(name: str, kind: str) -> None:
    assert extension_kind(name) == kind


@pytest.mark.parametrize(
    "name",
    [
        *("a.exe", "a.msi", "a.bat", "a.cmd", "a.ps1", "a.sh", "a.js", "a.vbs", "a.jar", "a.apk", "a.lnk"),  # Programme
        *("a.doc", "a.xls", "a.ppt", "a.docm", "a.xlsm", "a.pptm", "a.dotx"),  # alte Office-Formate, Makros
        *("a.html", "a.htm", "a.svg", "a.xml"),  # aktive Inhalte
        *("a.zip", "a.7z", "a.rar", "a.tar", "a.gz"),  # Archive
        *("a", ".jpg", "a.", "a.jpg.exe"),
    ],
)
def test_extension_kind_rejects(name: str) -> None:
    assert extension_kind(name) is None


# --------------------------------------------------------------------------- Inhalt: einfache Signaturen


@pytest.mark.parametrize(
    ("kind", "data"),
    [
        ("jpeg", JPEG),
        ("png", PNG),
        ("gif", GIF),
        ("webp", WEBP),
        ("heic", HEIC),
        ("tiff", TIFF),
        ("tiff", TIFF_BE),
        ("bmp", BMP),
        ("pdf", PDF),
        ("mp3", MP3_ID3),
        ("mp3", MP3_FRAME),
        ("m4a", M4A),
        ("mp4", MP4),
        ("mov", MOV),
        ("mov", MOV_OLD),
    ],
)
def test_check_content_signatures(kind: str, data: bytes) -> None:
    assert check_content(kind, data) is None


@pytest.mark.parametrize(
    ("kind", "data"),
    [
        ("jpeg", PNG),
        ("png", b""),
        ("heic", b"\x00\x00\x00\x18ftypavif\x00\x00\x00\x00" + b"\x00" * 20),  # AVIF ist kein HEIC
        ("webp", b"RIFF\x10\x00\x00\x00WAVEfmt " + b"\x00" * 20),  # WAV, nicht WebP
        ("bmp", b"BM ist ein Text, kein Bild" + b"\x00" * 20),  # "BM" allein reicht nicht
        ("pdf", b"%PDF"),
        ("tiff", b"II*"),
        ("mp4", M4A),  # Audio ist kein Video
        ("mov", MP4),
        ("m4a", MP4),
        ("mp3", b"\xff\xd8\xff"),  # JPEG-Anfang ist kein MPEG-Frame
        ("pdf", b"MZ\x90\x00" + b"\x00" * 20),  # Windows-Programm
    ],
)
def test_check_content_signature_mismatch(kind: str, data: bytes) -> None:
    assert check_content(kind, data) == TYPE_MISMATCH


# --------------------------------------------------------------------------- Inhalt: Office und OpenDocument


@pytest.mark.parametrize("kind", ["docx", "xlsx", "pptx"])
def test_office_ok(kind: str) -> None:
    assert check_content(kind, _ooxml(OOXML_TYPES[kind])) is None


def test_office_wrong_main_part() -> None:
    """Eine Tabelle mit der Endung .docx passt nicht."""
    assert check_content("docx", _ooxml(OOXML_TYPES["xlsx"])) == TYPE_MISMATCH


@pytest.mark.parametrize(
    ("kind", "data"),
    [
        ("docx", _ooxml("application/vnd.ms-word.document.macroEnabled.main+xml")),  # .docm unter anderem Namen
        ("docx", _ooxml(OOXML_TYPES["docx"], ("word/vbaProject.bin", b"\xd0\xcf\x11\xe0"))),
        ("xlsx", _ooxml(OOXML_TYPES["xlsx"], ("xl/VBAPROJECT.BIN", b"\xd0\xcf\x11\xe0"))),
        ("pptx", _ooxml(OOXML_TYPES["pptx"], ("ppt/activeX/activeX1.xml", b"<ax/>"))),
    ],
)
def test_office_macros_rejected(kind: str, data: bytes) -> None:
    assert check_content(kind, data) == MACROS_NOT_ALLOWED


@pytest.mark.parametrize(
    "data",
    [
        b"PK\x03\x04" + b"\x00" * 30,  # kaputtes ZIP
        _zip([("main.xml", b"<doc/>")]),  # ZIP ohne [Content_Types].xml
        PDF,
        b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 40,  # altes Office-Format unter neuer Endung
    ],
)
def test_office_not_ooxml(data: bytes) -> None:
    assert check_content("docx", data) == TYPE_MISMATCH


def test_office_oversized_content_types() -> None:
    """[Content_Types].xml über 1 MiB wird nicht gelesen (Schutz vor gepackten Riesen)."""
    big = _zip([("[Content_Types].xml", OOXML_TYPES["docx"].encode() + b" " * (1024 * 1024 + 1))])
    assert check_content("docx", big) == TYPE_MISMATCH


@pytest.mark.parametrize("kind", ["odt", "ods", "odp"])
def test_opendocument_ok(kind: str) -> None:
    assert check_content(kind, _odf(ODF_TYPES[kind])) is None


@pytest.mark.parametrize(
    ("kind", "data", "expected"),
    [
        ("odt", _odf(ODF_TYPES["ods"]), TYPE_MISMATCH),  # falscher Typ
        ("odt", _odf(ODF_TYPES["odt"], mimetype_first=False), TYPE_MISMATCH),  # mimetype nicht zuerst
        ("odt", _zip([("content.xml", b"<x/>")]), TYPE_MISMATCH),
        ("odt", _odf(ODF_TYPES["odt"], ("Basic/Standard/Module1.xml", b"<script/>")), MACROS_NOT_ALLOWED),
        ("ods", _odf(ODF_TYPES["ods"], ("Scripts/python/a.py", b"print()")), MACROS_NOT_ALLOWED),
        ("odt", _ooxml(OOXML_TYPES["docx"]), TYPE_MISMATCH),  # Word-Datei mit .odt
    ],
)
def test_opendocument_rejects(kind: str, data: bytes, expected: str) -> None:
    assert check_content(kind, data) == expected


# --------------------------------------------------------------------------- Inhalt: Text


@pytest.mark.parametrize(
    "data",
    [
        b"# Notiz\n\nText mit Tab\tund Zeilen\r\n",
        "Prüfbericht – M8 ✓\n".encode(),
        "﻿Name;Betrag\nMüller;12,50\n".encode(),  # UTF-8 mit BOM
        "Name;Betrag\r\nMüller;12,50 €\r\n".encode("cp1252"),  # CSV aus Excel (Windows-1252)
        b'{"a": [1, 2]}',
        b"Seite 1\fSeite 2",
    ],
)
def test_text_ok(data: bytes) -> None:
    assert check_content("text", data) is None


@pytest.mark.parametrize(
    "data",
    [
        b"Text\x00mit Nullbyte",
        b"\x1b[31mFarbe\x1b[0m",  # Steuerzeichen (Escape)
        b"DEL\x7f",
        b"\x81\x8d\x8f\x90\x9d",  # weder UTF-8 noch Windows-1252
        PNG,
        _ooxml(OOXML_TYPES["docx"]),
    ],
)
def test_text_rejects(data: bytes) -> None:
    assert check_content("text", data) == TYPE_MISMATCH


# --------------------------------------------------------------------------- Gruppen und Optionen


def test_groups_and_defaults() -> None:
    assert GROUPS == ("images", "pdf", "office", "opendocument", "text", "media")
    assert tuple(group for group in GROUPS if group != GROUP_MEDIA) == DEFAULT_GROUPS  # Audio/Video standardmäßig aus
    assert kind_group("tiff") == GROUP_IMAGES
    assert kind_group("text") == GROUP_TEXT


@pytest.mark.parametrize(
    ("value", "groups"),
    [
        (None, DEFAULT_GROUPS),
        (["text", "images"], ("images", "text")),  # Dialog-Reihenfolge
        (["media", "unbekannt"], ("media",)),
        ([], ()),  # alles abgeschaltet
        ("images", DEFAULT_GROUPS),  # unbrauchbar: Standard
        ([1, 2], DEFAULT_GROUPS),
    ],
)
def test_allowed_groups(value: object, groups: tuple[str, ...]) -> None:
    options = {} if value is None else {CONF_DIRECT_UPLOAD_TYPES: value}
    assert allowed_groups(options) == groups


def test_allowed_extensions() -> None:
    assert allowed_extensions([GROUP_TEXT]) == ["txt", "md", "csv", "tsv", "json"]
    assert allowed_extensions(["pdf", GROUP_MEDIA]) == ["pdf", "mp3", "m4a", "mp4", "mov"]
    assert allowed_extensions([]) == []
    every = allowed_extensions(GROUPS)
    assert all(extension_kind(f"a.{extension}") is not None for extension in every)
