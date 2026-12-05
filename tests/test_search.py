"""``onedrive_search`` (D19) über den MCP-Server eines geladenen Entries."""

from __future__ import annotations

import json
from http import HTTPStatus
from typing import Any

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.onedrive_mcp.client.graph import search_url
from custom_components.onedrive_mcp.const import GRAPH_BASE_URL
from custom_components.onedrive_mcp.mcp.protocol import REQUEST_USER

from .conftest import rpc


def _hit(name: str, parent: str | None, **extra: Any) -> dict[str, Any]:
    raw: dict[str, Any] = {"id": name, "name": name, "size": 1, "lastModifiedDateTime": "2026-11-01T10:00:00Z", "file": {}, **extra}
    if parent is not None:
        raw["parentReference"] = {"path": parent}
    return raw


async def _call(entry: MockConfigEntry, arguments: dict[str, Any]) -> dict[str, Any]:
    token = REQUEST_USER.set("user-id")
    try:
        outcome = await entry.runtime_data.server.handle_message(rpc("tools/call", {"name": "onedrive_search", "arguments": arguments}))
    finally:
        REQUEST_USER.reset(token)
    assert outcome.body is not None
    result: dict[str, Any] = outcome.body["result"]
    return result


def _payload(result: dict[str, Any]) -> dict[str, Any]:
    assert result["isError"] is False, result
    payload: dict[str, Any] = json.loads(result["content"][0]["text"])
    return payload


def test_search_url_escaping() -> None:
    """Einfache Anführungszeichen werden für OData verdoppelt, alles andere prozentkodiert."""
    assert search_url("/", "Rechnung").raw_path == "/v1.0/me/drive/root/search(q='Rechnung')"
    assert search_url("/", "O'Brien & Co/2026").raw_path == "/v1.0/me/drive/root/search(q='O%27%27Brien%20%26%20Co%2F2026')"
    assert search_url("/Dokumente/Steuer 2026", "x").raw_path == "/v1.0/me/drive/root:/Dokumente/Steuer%202026:/search(q='x')"


async def test_search_whole_drive(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    aioclient_mock.get(
        str(search_url("/", "rechnung")),
        json={
            "value": [
                _hit("rechnung.pdf", "/drive/root:/Dokumente/Rechnungen"),
                _hit("oben.txt", "/drive/root:"),
                _hit("ohne-pfad.txt", None),
                {"id": "Ordner", "name": "Rechnungen", "folder": {"childCount": 2}, "parentReference": {"path": "/drive/root:/Dokumente"}},
            ]
        },
    )

    payload = _payload(await _call(loaded_entry, {"query": "  rechnung "}))

    assert payload["query"] == "rechnung"
    assert payload["path"] == "/"
    assert [(item["name"], item["path"], item["type"]) for item in payload["items"]] == [
        ("rechnung.pdf", "/Dokumente/Rechnungen/rechnung.pdf", "file"),
        ("oben.txt", "/oben.txt", "file"),
        ("ohne-pfad.txt", None, "file"),
        ("Rechnungen", "/Dokumente/Rechnungen", "folder"),
    ]
    url = aioclient_mock.mock_calls[0][1]
    assert url.query["$select"] == "id,name,size,lastModifiedDateTime,folder,file,parentReference"
    entry = loaded_entry.runtime_data.audit.audit.latest(1)[0]
    assert (entry["tool"], entry["outcome"], entry["count"], entry["path"]) == ("onedrive_search", "ok", 4, "/")
    assert "rechnung" not in json.dumps(entry)  # der Suchbegriff landet nicht im Audit-Log


async def test_search_in_folder_filters_outside_hits(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    aioclient_mock.get(
        str(search_url("/Dokumente", "x")),
        json={
            "value": [
                _hit("a.txt", "/drive/root:/Dokumente"),
                _hit("b.txt", "/drive/root:/Dokumente/Sub"),
                _hit("c.txt", "/drive/root:/Dokumente-alt"),  # gleicher Anfang, aber anderer Ordner
                _hit("d.txt", "/drive/root:/Fotos"),
                _hit("e.txt", None),  # Pfad unbekannt: Graph hat bereits im Ordner gesucht
            ]
        },
    )

    payload = _payload(await _call(loaded_entry, {"query": "x", "path": "Dokumente/"}))

    assert payload["path"] == "/Dokumente"
    assert [item["name"] for item in payload["items"]] == ["a.txt", "b.txt", "e.txt"]


async def test_search_paging_and_limit(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    page2 = f"{GRAPH_BASE_URL}/me/drive/root/search(q='x')?$skiptoken=2"
    aioclient_mock.get(page2, json={"value": [_hit("c", "/drive/root:")]})
    aioclient_mock.get(
        str(search_url("/", "x")), json={"value": [_hit("a", "/drive/root:"), _hit("b", "/drive/root:")], "@odata.nextLink": page2}
    )

    payload = _payload(await _call(loaded_entry, {"query": "x", "limit": 2}))

    assert [item["name"] for item in payload["items"]] == ["a", "b"]
    assert payload["truncated"] is True
    assert aioclient_mock.call_count == 1


async def test_search_folder_not_found(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    aioclient_mock.get(str(search_url("/gibts-nicht", "x")), status=HTTPStatus.NOT_FOUND)

    result = await _call(loaded_entry, {"query": "x", "path": "/gibts-nicht"})

    assert result["isError"] is True
    assert result["content"][0]["text"] == "Folder not found: /gibts-nicht (code: not_found)"


@pytest.mark.parametrize(
    ("arguments", "fragment"),
    [
        ({}, "query must be a string"),
        ({"query": 5}, "query must be a string"),
        ({"query": "   "}, "query must have"),
        ({"query": "x" * 201}, "query must have"),
        ({"query": "a\nb"}, "control characters"),
        ({"query": "x", "path": "/a:b"}, "Invalid path"),
        ({"query": "x", "limit": 0}, "limit must be"),
        ({"query": "x", "sort": "name"}, "Unknown argument"),
    ],
)
async def test_invalid_arguments(
    loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker, arguments: dict[str, Any], fragment: str
) -> None:
    result = await _call(loaded_entry, arguments)

    assert result["isError"] is True
    assert fragment in result["content"][0]["text"]
    assert aioclient_mock.call_count == 0


async def test_paths_are_decoded_and_scope_filter_works(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    """Graph liefert parentReference.path prozentkodiert (beim Test mit echtem OneDrive gesehen, D19a)."""
    aioclient_mock.get(
        str(search_url("/Test MCP", "Rechnung")),
        json={
            "value": [
                _hit("Rechnung Test.pdf", "/drive/root:/Test%20MCP/Unterordner%20%C3%84"),
                _hit("100%.txt", "/drive/root:/Test%20MCP/Prozent%2525"),  # literales % im Ordnernamen
                _hit("fremd.pdf", "/drive/root:/Test%20MCP%20alt"),
            ]
        },
    )

    payload = _payload(await _call(loaded_entry, {"query": "Rechnung", "path": "/Test MCP"}))

    assert [item["path"] for item in payload["items"]] == [
        "/Test MCP/Unterordner Ä/Rechnung Test.pdf",
        "/Test MCP/Prozent%25/100%.txt",
    ]


async def test_search_audit_counts_raw_hits(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    """D28: ``raw_count`` zählt, was Graph geliefert hat, vor dem Ordnerfilter; ohne Suchbegriff."""
    aioclient_mock.get(
        str(search_url("/Dokumente", "geheim")),
        json={"value": [_hit("a.txt", "/drive/root:/Dokumente"), _hit("d.txt", "/drive/root:/Fotos"), _hit("x.txt", "/drive/root:/X")]},
    )

    payload = _payload(await _call(loaded_entry, {"query": "geheim", "path": "/Dokumente"}))

    assert payload["count"] == 1
    entry = loaded_entry.runtime_data.audit.audit.latest(1)[0]
    assert (entry["count"], entry["raw_count"]) == (1, 3)
    assert "geheim" not in json.dumps(entry)


async def test_search_audit_raw_count_zero(loaded_entry: MockConfigEntry, aioclient_mock: AiohttpClientMocker) -> None:
    aioclient_mock.get(str(search_url("/", "nichts")), json={"value": []})

    _payload(await _call(loaded_entry, {"query": "nichts"}))

    entry = loaded_entry.runtime_data.audit.audit.latest(1)[0]
    assert (entry["count"], entry["raw_count"]) == (0, 0)
