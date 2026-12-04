"""Spike für M8 (Direkt-Upload, 1.1.0b1): Probe-Endpunkt ``/api/onedrive_mcp/<entry_id>/upload_probe``.

Zweck: aus der Arbeitsumgebung von claude.ai heraus prüfen, ob Nabu Casa eine Datei-Anfrage an einen eigenen Pfad dieser
Integration durchreicht, bis zu welcher Größe und ob die Bytes unversehrt ankommen (SHA-256 vergleichen). Der Endpunkt
schreibt nichts, lädt nichts zu OneDrive und gibt nur Bytezahl und SHA-256 des Bodys zurück.

Ohne Anmeldung erreichbar (die Arbeitsumgebung hat kein HA-Token), aber nur für einen geladenen Entry (sonst 404) und mit
fester Obergrenze; gelesen wird gestreamt, nie mehr als die Grenze. Wird mit dem eigentlichen Upload-Endpunkt (1.1.0)
wieder entfernt.
"""

from __future__ import annotations

import hashlib
import logging
from http import HTTPStatus
from typing import Final

from aiohttp import web
from homeassistant.config_entries import ConfigEntryState
from homeassistant.helpers.http import KEY_HASS, HomeAssistantView

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

PROBE_URL: Final = "/api/onedrive_mcp/{entry_id}/upload_probe"
PROBE_MAX_BYTES: Final = 25 * 1024 * 1024
READ_CHUNK_BYTES: Final = 64 * 1024


def probe_path(entry_id: str) -> str:
    """Path of the probe endpoint of one config entry."""
    return PROBE_URL.format(entry_id=entry_id)


class UploadProbeView(HomeAssistantView):
    """Antwortet auf GET mit ``ok`` und auf POST mit Bytezahl und SHA-256 des Bodys."""

    url = PROBE_URL
    name = "api:onedrive_mcp:upload_probe"
    requires_auth = False

    async def get(self, request: web.Request, entry_id: str) -> web.Response:
        """Erreichbarkeit."""
        if not _entry_loaded(request, entry_id):
            return web.Response(status=HTTPStatus.NOT_FOUND, text="Not found")
        return web.Response(text="ok")

    async def post(self, request: web.Request, entry_id: str) -> web.Response:
        """Body gestreamt lesen (höchstens ``PROBE_MAX_BYTES``), nur zählen und hashen."""
        if not _entry_loaded(request, entry_id):
            return web.Response(status=HTTPStatus.NOT_FOUND, text="Not found")
        if request.content_length is not None and request.content_length > PROBE_MAX_BYTES:
            return _too_large()
        digest = hashlib.sha256()
        total = 0
        async for chunk in request.content.iter_chunked(READ_CHUNK_BYTES):
            total += len(chunk)
            if total > PROBE_MAX_BYTES:
                return _too_large()
            digest.update(chunk)
        _LOGGER.info("Upload-Probe: %s Bytes empfangen", total)
        return self.json({"ok": True, "bytes": total, "sha256": digest.hexdigest(), "max_bytes": PROBE_MAX_BYTES})


def _entry_loaded(request: web.Request, entry_id: str) -> bool:
    entry = request.app[KEY_HASS].config_entries.async_get_entry(entry_id)
    return entry is not None and entry.domain == DOMAIN and entry.state is ConfigEntryState.LOADED


def _too_large() -> web.Response:
    return web.Response(status=HTTPStatus.REQUEST_ENTITY_TOO_LARGE, text=f"Larger than {PROBE_MAX_BYTES} bytes")
