"""Laufzeitdaten eines geladenen Config-Entries."""

from __future__ import annotations

from dataclasses import dataclass

from homeassistant.config_entries import ConfigEntry
from homeassistant.helpers.config_entry_oauth2_flow import OAuth2Session

from .client.graph import GraphClient
from .direct_upload import UploadTokens
from .mcp.protocol import McpServer
from .storage import AuditStorage


@dataclass(slots=True)
class RuntimeData:
    """Objekte, die so lange leben wie der geladene Entry."""

    session: OAuth2Session
    graph: GraphClient
    server: McpServer
    audit: AuditStorage
    # Offene Upload-Tokens (M8); geteilt von onedrive_request_upload_token und dem Upload-Endpunkt.
    uploads: UploadTokens


type OneDriveMcpConfigEntry = ConfigEntry[RuntimeData]
