"""``onedrive_download`` (D18) über den MCP-Server eines geladenen Entries."""

from __future__ import annotations

import base64
import json
from http import HTTPStatus
from typing import Any

import pytest
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.onedrive_mcp.client.graph import content_url, item_url
from custom_components.onedrive_mcp.const import CONF_MAX_FILE_MB, CONF_MAX_TEXT_MB, GRAPH_BASE_URL, TEXT_CHUNK_CHARS
from custom_components.onedrive_mcp.mcp.protocol import REQUEST_USER

from .conftest import rpc
from .pdfs import pdf_with_text

MB = 1024 * 1024
ROOT_CHILDREN = f"{GRAPH_BASE_URL}/me/drive/root/children"
DOCS_CHILDREN = f"{GRAPH_BASE_URL}/me/drive/root:/Docs:/children"
NBSP = chr(0xA0)  # geschütztes Leerzeichen; bewusst nicht als Literal im Quelltext
ITEM = f"{GRAPH_BASE_URL}/me/drive/root:/Docs/notiz.txt"
# Inhalt kommt über die Element-ID aus den Metadaten (D18a); alle Test-Metadaten tragen die ID "F1".
CONTENT = f"{GRAPH_BASE_URL}/me/drive/items/F1/content"
DOWNLOAD = "https://public.dm.files.1drv.com/y4mabc/notiz.txt"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32


def _meta(name: str = "notiz.txt", size: int | None = 10, mime: str | None = "text/plain", **extra: Any) -> dict[str, Any]:
    raw: dict[str, Any] = {
        "id": "F1",
        "name": name,
        "lastModifiedDateTime": "2026-11-01T10:00:00Z",
        "webUrl": "https://onedrive.live.com/?id=F1",
        "file": {"mimeType": mime} if mime else {},
        **extra,
    }
    if size is not None:
        raw["size"] = size
    return raw


def _urls(path: str) -> tuple[str, str]:
    """(Metadaten-URL des Pfads, Inhalts-URL über die ID)."""
    return str(item_url(path)), CONTENT


async def _call(entry: MockConfigEntry, arguments: dict[str, Any]) -> dict[str, Any]:
    token = REQUEST_USER.set("user-id")
    try:
        outcome = await entry.runtime_data.server.handle_message(rpc("tools/call", {"name": "onedrive_download", "arguments": arguments}))
    finally:
        REQUEST_USER.reset(token)
    assert outcome.body is not None
    result: dict[str, Any] = outcome.body["result"]
    return result


def _parts(result: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    assert result["isError"] is False, result
    meta: dict[str, Any] = json.loads(result["content"][0]["text"])
    return meta, result["content"][1:]


def _audit(entry: MockConfigEntry) -> dict[str, Any]:
    entries = entry.runtime_data.audit.audit.latest(1)
    return entries[0]


async def test_text_file_via_redirect_without_token(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    """Graph leitet auf eine signierte URL weiter; die wird ohne Authorization-Header abgerufen."""
    aioclient_mock.get(ITEM, json=_meta())
    aioclient_mock.get(CONTENT, status=HTTPStatus.FOUND, headers={"Location": DOWNLOAD})
    aioclient_mock.get(DOWNLOAD, content="Grüße aus OneDrive\r\nZeile 2".encode())

    meta, blocks = _parts(await _call(loaded_entry, {"path": "/Docs/notiz.txt"}))

    assert meta == {
        "path": "/Docs/notiz.txt",
        "name": "notiz.txt",
        "size": 10,
        "modified": "2026-11-01T10:00:00Z",
        "mime_type": "text/plain",
        "web_url": "https://onedrive.live.com/?id=F1",
        "kind": "text",
        "content": "included",
        "chars_total": 26,
        "offset": 0,
        "next_offset": None,
    }
    assert blocks == [{"type": "text", "text": "Grüße aus OneDrive\nZeile 2"}]
    calls = {str(call[1]).split("?")[0]: call for call in aioclient_mock.mock_calls}
    assert calls[ITEM][3]["Authorization"] == "Bearer mock-access-token"
    assert calls[CONTENT][3]["Authorization"] == "Bearer mock-access-token"
    assert not (calls[DOWNLOAD][3] or {}).get("Authorization")  # Token verlässt Graph nie
    audit = _audit(loaded_entry)
    assert (audit["tool"], audit["outcome"], audit["path"], audit["count"]) == ("onedrive_download", "ok", "/Docs/notiz.txt", 1)
    assert "Grüße" not in json.dumps(audit)  # nie Inhalte im Audit-Log


async def test_text_paging(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    text = "a" * TEXT_CHUNK_CHARS + "b" * 10
    aioclient_mock.get(ITEM, json=_meta(size=len(text)))
    aioclient_mock.get(CONTENT, content=text.encode())  # Graph darf den Inhalt auch direkt liefern

    meta, blocks = _parts(await _call(loaded_entry, {"path": "/Docs/notiz.txt"}))
    assert (meta["chars_total"], meta["offset"], meta["next_offset"]) == (len(text), 0, TEXT_CHUNK_CHARS)
    assert blocks[0]["text"] == "a" * TEXT_CHUNK_CHARS

    meta, blocks = _parts(await _call(loaded_entry, {"path": "/Docs/notiz.txt", "offset": TEXT_CHUNK_CHARS}))
    assert (meta["offset"], meta["next_offset"]) == (TEXT_CHUNK_CHARS, None)
    assert blocks[0]["text"] == "b" * 10

    result = await _call(loaded_entry, {"path": "/Docs/notiz.txt", "offset": len(text) + 1})
    assert result["isError"] is True
    assert "beyond the end" in result["content"][0]["text"]


async def test_image(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    item, content = _urls("/Fotos/bild.jpg")
    aioclient_mock.get(item, json=_meta(name="bild.jpg", size=len(PNG), mime="image/jpeg"))
    aioclient_mock.get(content, content=PNG)

    meta, blocks = _parts(await _call(loaded_entry, {"path": "/Fotos/bild.jpg"}))

    assert meta["kind"] == "image"
    assert meta["mime_type"] == "image/png"  # an den Bytes erkannt, nicht an Endung/MIME
    assert blocks == [{"type": "image", "data": base64.b64encode(PNG).decode(), "mimeType": "image/png"}]


async def test_image_with_wrong_bytes(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    item, content = _urls("/Fotos/fake.png")
    aioclient_mock.get(item, json=_meta(name="fake.png", size=20, mime="image/png"))
    aioclient_mock.get(content, content=b"<svg onload=alert(1)>")

    meta, blocks = _parts(await _call(loaded_entry, {"path": "/Fotos/fake.png"}))

    assert (meta["content"], meta["reason"]) == ("not_included", "not_an_image")
    assert blocks == []


async def test_pdf(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    data = pdf_with_text("Rechnung Nr. 42", "Summe 100 EUR")
    item, content = _urls("/Rechnungen/r.pdf")
    aioclient_mock.get(item, json=_meta(name="r.pdf", size=len(data), mime="application/pdf"))
    aioclient_mock.get(content, content=data)

    meta, blocks = _parts(await _call(loaded_entry, {"path": "/Rechnungen/r.pdf"}))

    assert meta["kind"] == "pdf"
    assert meta["content"] == "included"
    assert "Rechnung Nr. 42" in blocks[0]["text"]
    assert "Summe 100 EUR" in blocks[0]["text"]


@pytest.mark.parametrize(
    ("data", "reason"),
    [(b"kein pdf", "not_a_pdf"), (b"%PDF-1.4\nkaputt", "extraction_failed")],
)
async def test_pdf_unreadable(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker, data: bytes, reason: str) -> None:
    item, content = _urls("/r.pdf")
    aioclient_mock.get(item, json=_meta(name="r.pdf", size=len(data), mime="application/pdf"))
    aioclient_mock.get(content, content=data)

    meta, _blocks = _parts(await _call(loaded_entry, {"path": "/r.pdf"}))

    assert (meta["content"], meta["reason"]) == ("not_included", reason)


async def test_binary_text_file(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    aioclient_mock.get(ITEM, json=_meta())
    aioclient_mock.get(CONTENT, content=b"MZ\x00\x00binary")

    meta, _blocks = _parts(await _call(loaded_entry, {"path": "/Docs/notiz.txt"}))

    assert meta["reason"] == "not_text"


async def test_unsupported_type_is_not_downloaded(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    item, _content = _urls("/brief.docx")
    aioclient_mock.get(
        item, json=_meta(name="brief.docx", size=5000, mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document")
    )

    meta, _blocks = _parts(await _call(loaded_entry, {"path": "/brief.docx"}))

    assert (meta["kind"], meta["content"], meta["reason"]) == ("other", "not_included", "unsupported_type")
    assert meta["web_url"] == "https://onedrive.live.com/?id=F1"
    assert aioclient_mock.call_count == 1  # nur Metadaten


@pytest.mark.parametrize(
    ("name", "mime", "size", "limit"),
    [
        ("gross.txt", "text/plain", MB + 1, 1),
        ("gross.png", "image/png", 10 * MB + 1, 10),
        ("gross.pdf", "application/pdf", 10 * MB + 1, 10),
    ],
)
async def test_too_large_by_metadata(
    loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker, name: str, mime: str, size: int, limit: int
) -> None:
    """Standardlimits (Text 1 MB, Bild/PDF 10 MB): zu große Dateien werden gar nicht erst geladen."""
    item, _content = _urls(f"/{name}")
    aioclient_mock.get(item, json=_meta(name=name, size=size, mime=mime))

    meta, _blocks = _parts(await _call(loaded_entry, {"path": f"/{name}"}))

    assert (meta["content"], meta["reason"], meta["limit_mb"]) == ("not_included", "too_large", limit)
    assert aioclient_mock.call_count == 1


async def test_size_unknown_or_wrong_is_still_bounded(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    """Auch wenn die Metadaten keine (oder eine falsche) Größe nennen, wird nie mehr als das Limit gelesen."""
    aioclient_mock.get(ITEM, json=_meta(size=None))
    aioclient_mock.get(CONTENT, status=HTTPStatus.FOUND, headers={"Location": DOWNLOAD})
    aioclient_mock.get(DOWNLOAD, content=b"x" * (MB + 1))

    meta, _blocks = _parts(await _call(loaded_entry, {"path": "/Docs/notiz.txt"}))

    assert (meta["reason"], meta["limit_mb"]) == ("too_large", 1)


async def test_configured_limits(hass: HomeAssistant, loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    """Limits aus dem Options-Flow wirken sofort."""
    hass.config_entries.async_update_entry(loaded_entry, options={CONF_MAX_TEXT_MB: 3, CONF_MAX_FILE_MB: 1})
    aioclient_mock.get(ITEM, json=_meta(size=2 * MB))
    aioclient_mock.get(CONTENT, content=b"a" * (2 * MB))
    item, _content = _urls("/b.png")
    aioclient_mock.get(item, json=_meta(name="b.png", size=MB + 1, mime="image/png"))

    meta, _blocks = _parts(await _call(loaded_entry, {"path": "/Docs/notiz.txt"}))
    assert meta["content"] == "included"
    meta, _blocks = _parts(await _call(loaded_entry, {"path": "/b.png"}))
    assert (meta["reason"], meta["limit_mb"]) == ("too_large", 1)


@pytest.mark.parametrize(
    "location",
    [
        "http://public.dm.files.1drv.com/x",
        "https://127.0.0.1/x",
        "https://[::1]/x",
        "https://localhost/x",
        "https://intern/x",
        "https://user:pw@files.1drv.com/x",
        "nicht-mal-eine-url",
    ],
)
async def test_unsafe_download_link_refused(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker, location: str) -> None:
    aioclient_mock.get(ITEM, json=_meta())
    aioclient_mock.get(CONTENT, status=HTTPStatus.FOUND, headers={"Location": location})

    result = await _call(loaded_entry, {"path": "/Docs/notiz.txt"})

    assert result["isError"] is True
    assert aioclient_mock.call_count == 2  # Metadaten + content; der Link selbst wird nicht abgerufen
    assert _audit(loaded_entry)["error"] == "invalid_response"


@pytest.mark.parametrize(
    ("path", "item_mock", "code"),
    [
        ("/", None, "is_folder"),
        ("/Docs", {"json": {"id": "D", "name": "Docs", "folder": {"childCount": 1}}}, "is_folder"),
        ("/fehlt.txt", {"status": HTTPStatus.NOT_FOUND}, "not_found"),
    ],
)
async def test_errors(
    loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker, path: str, item_mock: dict[str, Any] | None, code: str
) -> None:
    if item_mock is not None:
        aioclient_mock.get(_urls(path)[0], **item_mock)
    # Rückfall (D22): der übergeordnete Ordner kennt die Datei auch nicht.
    aioclient_mock.get(ROOT_CHILDREN, json={"value": [{"id": "X", "name": "andere.txt"}]})

    result = await _call(loaded_entry, {"path": path})

    assert result["isError"] is True
    assert _audit(loaded_entry)["error"] == code


async def test_download_host_not_found(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    aioclient_mock.get(ITEM, json=_meta())
    aioclient_mock.get(CONTENT, status=HTTPStatus.FOUND, headers={"Location": DOWNLOAD})
    aioclient_mock.get(DOWNLOAD, status=HTTPStatus.NOT_FOUND)

    result = await _call(loaded_entry, {"path": "/Docs/notiz.txt"})

    assert result["isError"] is True
    assert result["content"][0]["text"] == "File not found: /Docs/notiz.txt (code: not_found)"


@pytest.mark.parametrize(
    ("arguments", "fragment"),
    [
        ({}, "path is required"),
        ({"path": "/a/../b"}, "Invalid path"),
        ({"path": "/x.txt", "offset": -1}, "offset must be"),
        ({"path": "/x.txt", "offset": "5"}, "offset must be"),
        ({"path": "/x.txt", "extra": 1}, "Unknown argument"),
    ],
)
async def test_invalid_arguments(
    loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker, arguments: dict[str, Any], fragment: str
) -> None:
    result = await _call(loaded_entry, arguments)

    assert result["isError"] is True
    assert fragment in result["content"][0]["text"]
    assert aioclient_mock.call_count == 0


async def test_content_by_id_not_by_path(
    loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker, caplog: pytest.LogCaptureFixture
) -> None:
    """Der Inhalt wird über die Element-ID geladen, nicht ein zweites Mal über den Pfad (0.2.1)."""
    item = str(item_url("/Erste Schritte mit OneDrive.pdf"))
    by_id = f"{GRAPH_BASE_URL}/me/drive/items/ED948E2F00891E58!102/content"
    data = pdf_with_text("Willkommen")
    aioclient_mock.get(
        item, json=_meta(name="Erste Schritte mit OneDrive.pdf", size=len(data), mime="application/pdf", id="ED948E2F00891E58!102")
    )
    aioclient_mock.get(by_id, content=data)

    meta, blocks = _parts(await _call(loaded_entry, {"path": "/Erste Schritte mit OneDrive.pdf"}))

    assert meta["content"] == "included"
    assert "Willkommen" in blocks[0]["text"]
    requested = [str(call[1]).split("?")[0] for call in aioclient_mock.mock_calls]
    assert requested == [item, by_id]
    assert str(content_url("/Erste Schritte mit OneDrive.pdf")) not in requested


@pytest.mark.parametrize("item_id", [None, "../evil", "a/b", ""])
async def test_content_falls_back_to_path_without_usable_id(
    loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker, item_id: str | None
) -> None:
    """Fehlt die ID oder hat sie ein unerwartetes Format, wird der Inhalt über den Pfad geladen."""
    raw = _meta()
    if item_id is None:
        del raw["id"]
    else:
        raw["id"] = item_id
    aioclient_mock.get(ITEM, json=raw)
    aioclient_mock.get(str(content_url("/Docs/notiz.txt")), content=b"hallo")

    _meta_out, blocks = _parts(await _call(loaded_entry, {"path": "/Docs/notiz.txt"}))

    assert blocks == [{"type": "text", "text": "hallo"}]


@pytest.mark.parametrize(
    ("failing", "kind"),
    [("item", "/me/drive/root:<path> "), ("content", "/me/drive/items/<id>/content ")],
)
async def test_log_names_the_failing_request_without_path(
    loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker, caplog: pytest.LogCaptureFixture, failing: str, kind: str
) -> None:
    """Das Log zeigt, welche Anfrage scheitert (Metadaten oder Inhalt), aber weder Pfad noch ID."""
    if failing == "item":
        aioclient_mock.get(ITEM, status=HTTPStatus.NOT_FOUND, json={"error": {"code": "itemNotFound"}})
        aioclient_mock.get(DOCS_CHILDREN, json={"value": []})
    else:
        aioclient_mock.get(ITEM, json=_meta())
        aioclient_mock.get(CONTENT, status=HTTPStatus.NOT_FOUND, json={"error": {"code": "itemNotFound"}})

    result = await _call(loaded_entry, {"path": "/Docs/notiz.txt"})

    assert result["isError"] is True
    assert f"antwortete auf {kind}mit HTTP 404 (itemNotFound)" in caplog.text
    assert "notiz" not in caplog.text
    assert "Docs" not in caplog.text
    assert "F1" not in caplog.text


# --------------------------------------------------------------------------- Rückfall über den übergeordneten Ordner (D22)

WELCOME = "/Erste Schritte mit OneDrive.pdf"
WELCOME_ID = "ED948E2F00891E58!102"
WELCOME_BY_ID = f"{GRAPH_BASE_URL}/me/drive/items/{WELCOME_ID}"


def _welcome(real_name: str) -> dict[str, Any]:
    return _meta(name=real_name, size=None, mime="application/pdf", id=WELCOME_ID)


async def test_fallback_finds_name_with_special_spaces(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    """Pfad liefert 404, weil der echte Name geschützte Leerzeichen enthält: Treffer über den übergeordneten Ordner."""
    real_name = f"Erste{NBSP}Schritte{NBSP}mit{NBSP}OneDrive.pdf"
    data = pdf_with_text("Willkommen")
    aioclient_mock.get(str(item_url(WELCOME)), status=HTTPStatus.NOT_FOUND, json={"error": {"code": "itemNotFound"}})
    aioclient_mock.get(ROOT_CHILDREN, json={"value": [{"id": "A", "name": "Anlagen"}, {"id": WELCOME_ID, "name": real_name}]})
    aioclient_mock.get(WELCOME_BY_ID, json=_welcome(real_name))
    aioclient_mock.get(f"{WELCOME_BY_ID}/content", content=data)

    meta, blocks = _parts(await _call(loaded_entry, {"path": WELCOME}))

    assert meta["content"] == "included"
    assert meta["lookup"] == "matched_in_parent_folder"
    assert "Willkommen" in blocks[0]["text"]
    children_call = next(call for call in aioclient_mock.mock_calls if str(call[1]).startswith(ROOT_CHILDREN))
    assert children_call[1].query["$select"] == "id,name"
    audit = _audit(loaded_entry)
    assert (audit["outcome"], audit["detail"], audit["path"]) == ("ok", "path_fallback", WELCOME)


async def test_fallback_prefers_exact_name_and_ignores_case_only_as_second_choice(
    loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker
) -> None:
    """Exakter Name schlägt den nachsichtigen Vergleich (hier: anderer Fall der Großschreibung)."""
    aioclient_mock.get(str(item_url(WELCOME)), status=HTTPStatus.NOT_FOUND)
    aioclient_mock.get(
        ROOT_CHILDREN,
        json={
            "value": [
                {"id": "OTHER", "name": "erste schritte mit onedrive.pdf"},
                {"id": WELCOME_ID, "name": "Erste Schritte mit OneDrive.pdf"},
            ]
        },
    )
    aioclient_mock.get(WELCOME_BY_ID, json=_welcome("Erste Schritte mit OneDrive.pdf"))
    aioclient_mock.get(f"{WELCOME_BY_ID}/content", content=pdf_with_text("x"))

    meta, _blocks = _parts(await _call(loaded_entry, {"path": WELCOME}))

    assert meta["content"] == "included"
    assert not any("/items/OTHER" in str(call[1]) for call in aioclient_mock.mock_calls)


async def test_fallback_case_insensitive(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    aioclient_mock.get(str(item_url("/erste schritte mit onedrive.pdf")), status=HTTPStatus.NOT_FOUND)
    aioclient_mock.get(ROOT_CHILDREN, json={"value": [{"id": WELCOME_ID, "name": "Erste Schritte mit OneDrive.pdf"}]})
    aioclient_mock.get(WELCOME_BY_ID, json=_welcome("Erste Schritte mit OneDrive.pdf"))
    aioclient_mock.get(f"{WELCOME_BY_ID}/content", content=pdf_with_text("x"))

    meta, _blocks = _parts(await _call(loaded_entry, {"path": "/erste schritte mit onedrive.pdf"}))

    assert meta["name"] == "Erste Schritte mit OneDrive.pdf"
    assert meta["lookup"] == "matched_in_parent_folder"


async def test_fallback_ambiguous_is_not_found(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    """Passen mehrere Einträge nur nachsichtig, wird keiner genommen."""
    aioclient_mock.get(str(item_url(WELCOME)), status=HTTPStatus.NOT_FOUND)
    aioclient_mock.get(
        ROOT_CHILDREN,
        json={
            "value": [
                {"id": "A1", "name": f"Erste{NBSP}Schritte mit OneDrive.pdf"},
                {"id": "A2", "name": "ERSTE SCHRITTE MIT ONEDRIVE.PDF"},
            ]
        },
    )

    result = await _call(loaded_entry, {"path": WELCOME})

    assert result["isError"] is True
    assert result["content"][0]["text"] == f"File not found: {WELCOME} (code: not_found)"
    assert not any("/items/" in str(call[1]) for call in aioclient_mock.mock_calls)


async def test_fallback_parent_missing(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    aioclient_mock.get(ITEM, status=HTTPStatus.NOT_FOUND)
    aioclient_mock.get(DOCS_CHILDREN, status=HTTPStatus.NOT_FOUND)

    result = await _call(loaded_entry, {"path": "/Docs/notiz.txt"})

    assert result["isError"] is True
    assert _audit(loaded_entry)["error"] == "not_found"


async def test_fallback_not_used_for_other_errors(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    """Nur bei 404 wird im Ordner gesucht, nicht z. B. bei verweigertem Zugriff."""
    aioclient_mock.get(ITEM, status=HTTPStatus.FORBIDDEN)
    # Der Rückfall würde hier sogar etwas finden – er darf trotzdem nicht benutzt werden.
    aioclient_mock.get(DOCS_CHILDREN, json={"value": [{"id": "F1", "name": "notiz.txt"}]})
    aioclient_mock.get(f"{GRAPH_BASE_URL}/me/drive/items/F1", json=_meta())
    aioclient_mock.get(CONTENT, content=b"darf nicht gelesen werden")

    result = await _call(loaded_entry, {"path": "/Docs/notiz.txt"})

    assert result["isError"] is True
    assert result["content"][0]["text"] == "OneDrive denied access to this item (code: forbidden)"
    assert aioclient_mock.call_count == 1


def test_normalize_name() -> None:
    from custom_components.onedrive_mcp.mcp.tools.common import normalize_name  # noqa: PLC0415

    composed, decomposed = "Notiz " + chr(0xE4), "Notiz a" + chr(0x308)  # "ä" als ein Zeichen bzw. a + Trema (macOS)
    assert normalize_name(composed) == normalize_name(decomposed)
    assert normalize_name(f"A{NBSP}B") == normalize_name("a b")
    assert normalize_name("A" + chr(0x2009) + "B") == "a b"  # schmales Leerzeichen
    assert normalize_name("A" + chr(0x200B) + "B") == "ab"  # Nullbreitenzeichen
    assert normalize_name("Straße") == normalize_name("STRASSE")  # casefold
    assert normalize_name("a b") != normalize_name("ab")
