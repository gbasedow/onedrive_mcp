"""Laufzeitdaten eines geladenen Config-Entries."""

from __future__ import annotations

from dataclasses import dataclass

from homeassistant.config_entries import ConfigEntry
from homeassistant.helpers.config_entry_oauth2_flow import OAuth2Session

from .client.graph import GraphClient
from .mcp.protocol import McpServer
from .storage import AuditStorage


@dataclass(slots=True)
class RuntimeData:
    """Objekte, die so lange leben wie der geladene Entry."""

    session: OAuth2Session
    graph: GraphClient
    server: McpServer
    allowed_user_id: str  # der einzige HA-Benutzer, den der Endpunkt zulässt (D3, D13)
    audit: AuditStorage


type OneDriveMcpConfigEntry = ConfigEntry[RuntimeData]
