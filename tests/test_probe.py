"""Spike M8 (1.1.0b1): Probe-Endpunkt für den Direkt-Upload – nur Bytezahl und SHA-256, nichts wird gespeichert."""

from __future__ import annotations

import hashlib
import os
from collections.abc import AsyncIterator, Awaitable, Callable

from aiohttp.test_utils import TestClient, make_mocked_request
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers.http import KEY_HASS
from pytest_homeassistant_custom_component.common import MockConfigEntry, MockUser

from custom_components.onedrive_mcp.probe import PROBE_MAX_BYTES, UploadProbeView, probe_path

type AddEntry = Callable[..., Awaitable[MockConfigEntry]]


async def test_get_answers_ok_for_loaded_entry(client: TestClient, add_entry: AddEntry, mcp_user: MockUser) -> None:
    entry = await add_entry(mcp_user)
    resp = await client.get(probe_path(entry.entry_id))
    assert resp.status == 200
    assert await resp.text() == "ok"


async def test_unknown_or_unloaded_entry_is_not_found(
    hass: HomeAssistant, client: TestClient, add_entry: AddEntry, mcp_user: MockUser
) -> None:
    assert (await client.get(probe_path("unknown"))).status == 404
    assert (await client.post(probe_path("unknown"), data=b"x")).status == 404
    entry = await add_entry(mcp_user)
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert (await client.get(probe_path(entry.entry_id))).status == 404
    assert (await client.post(probe_path(entry.entry_id), data=b"x")).status == 404


async def test_post_returns_size_and_sha256(client: TestClient, add_entry: AddEntry, mcp_user: MockUser) -> None:
    entry = await add_entry(mcp_user)
    # Größer als HAs Standardgrenze von 16 MiB: gestreamt gelesen, nicht über request.read().
    data = os.urandom(20 * 1024 * 1024)
    resp = await client.post(probe_path(entry.entry_id), data=data, headers={"Content-Type": "image/jpeg"})
    assert resp.status == 200
    body = await resp.json()
    assert body == {"ok": True, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(), "max_bytes": PROBE_MAX_BYTES}


async def test_empty_body(client: TestClient, add_entry: AddEntry, mcp_user: MockUser) -> None:
    entry = await add_entry(mcp_user)
    body = await (await client.post(probe_path(entry.entry_id), data=b"")).json()
    assert body["bytes"] == 0
    assert body["sha256"] == hashlib.sha256(b"").hexdigest()


async def test_too_large_by_content_length(client: TestClient, add_entry: AddEntry, mcp_user: MockUser) -> None:
    entry = await add_entry(mcp_user)
    resp = await client.post(probe_path(entry.entry_id), data=b"x" * (PROBE_MAX_BYTES + 1))
    assert resp.status == 413


async def test_too_large_chunked_without_content_length(client: TestClient, add_entry: AddEntry, mcp_user: MockUser) -> None:
    entry = await add_entry(mcp_user)

    async def body() -> AsyncIterator[bytes]:
        chunk = b"x" * (1024 * 1024)
        for _ in range(PROBE_MAX_BYTES // len(chunk) + 1):
            yield chunk

    resp = await client.post(probe_path(entry.entry_id), data=body())
    assert resp.status == 413


async def test_exactly_at_limit_is_accepted(client: TestClient, add_entry: AddEntry, mcp_user: MockUser) -> None:
    entry = await add_entry(mcp_user)
    resp = await client.post(probe_path(entry.entry_id), data=b"y" * PROBE_MAX_BYTES)
    assert resp.status == 200
    assert (await resp.json())["bytes"] == PROBE_MAX_BYTES


async def test_content_length_over_limit_is_rejected_without_reading(hass: HomeAssistant, add_entry: AddEntry, mcp_user: MockUser) -> None:
    entry = await add_entry(mcp_user)

    class _Unreadable:
        def iter_chunked(self, _size: int) -> AsyncIterator[bytes]:
            raise AssertionError("body must not be read")

    request = make_mocked_request(
        "POST", probe_path(entry.entry_id), headers={"Content-Length": str(PROBE_MAX_BYTES + 1)}, app={KEY_HASS: hass}
    )
    request._payload = _Unreadable()  # type: ignore[assignment]
    resp = await UploadProbeView().post(request, entry.entry_id)
    assert resp.status == 413


async def test_entry_of_other_domain_is_not_found(hass: HomeAssistant, client: TestClient) -> None:
    other = MockConfigEntry(domain="other_domain")
    other.add_to_hass(hass)
    other.mock_state(hass, ConfigEntryState.LOADED)
    assert (await client.get(probe_path(other.entry_id))).status == 404
    assert (await client.post(probe_path(other.entry_id), data=b"x")).status == 404
