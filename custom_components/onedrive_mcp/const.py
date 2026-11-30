"""Constants for the OneDrive MCP integration.

Stand M1: OAuth2-Konstanten werden verwendet (config_flow.py, application_credentials.py); die Options-Konstanten
sind Entwürfe für M2+ – siehe SPEC.md und docs/OFFENE-PUNKTE.md.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Final

DOMAIN: Final = "onedrive_mcp"

# --------------------------------------------------------------------------- Microsoft Graph / OAuth2

# App-Registrierung "onedrive-mcp-ha" in Azure (nur persönliche Microsoft-Konten -> /consumers/ Endpunkt,
# nicht /common/). Client-ID und -Secret werden vom Nutzer unter Einstellungen > Geräte & Dienste >
# Application Credentials für diese Domain hinterlegt (D6, siehe docs/DECISIONS.md) - niemals im Code.
OAUTH2_AUTHORIZE: Final = "https://login.microsoftonline.com/consumers/oauth2/v2.0/authorize"
OAUTH2_TOKEN: Final = "https://login.microsoftonline.com/consumers/oauth2/v2.0/token"  # noqa: S105 - URL, kein Secret
GRAPH_BASE_URL: Final = "https://graph.microsoft.com/v1.0"
OAUTH2_SCOPES: Final = ("Files.ReadWrite.All", "offline_access", "openid")
# Zeitlimit für einzelne Graph-Aufrufe (M1: nur GET /me/drive im Config-Flow).
GRAPH_TIMEOUT_S: Final = 30

DEFAULT_TITLE: Final = "OneDrive MCP"

# --------------------------------------------------------------------------- entry data / options (Entwurf)

SECTION_SERVER: Final = "server"
# HA-Benutzer, dessen Access-Token der MCP-Endpunkt zulässt (analog gmx_mail_mcp D9); alle anderen 403.
CONF_ALLOWED_USER: Final = "allowed_user"
# Namen der eingeschalteten MCP-Tools (analog gmx_mail_mcp D12). Fehlt der Eintrag: nur Stufe READ an.
CONF_ENABLED_TOOLS: Final = "enabled_tools"
# Tool-Namen, mit denen die Schalter zuletzt gespeichert wurden (analog gmx_mail_mcp D31).
CONF_KNOWN_TOOLS: Final = "known_tools"
# Tools, die ohne Vorschau/Bestätigungscode laufen (analog gmx_mail_mcp D45); Vorgabe des Nutzers:
# per Konfigurationsdialog einstellbar, Voreinstellung überall an (Code wird verlangt).
CONF_TOOLS_WITHOUT_CONFIRMATION: Final = "tools_without_confirmation"
CONF_AUDIT_RETENTION_DAYS: Final = "audit_retention_days"

AUDIT_RETENTION_MIN_DAYS: Final = 1
AUDIT_RETENTION_MAX_DAYS: Final = 365
DEFAULT_AUDIT_RETENTION_DAYS: Final = 90


class Permission(StrEnum):
    """Berechtigungsstufen R/O/D (siehe SPEC.md Abschnitt 3)."""

    READ = "read"
    ORGANIZE = "organize"
    DELETE = "delete"


# --------------------------------------------------------------------------- Limits (Entwürfe, in M1 zu bestätigen)

# Größte Datei, die eine Antwort direkt als Inhalt enthält (analog gmx_mail_mcp D14/D26); größere Dateien
# werden abgelehnt oder referenziert statt eingebettet. Siehe docs/OFFENE-PUNKTE.md Punkt 5.
DEFAULT_MAX_FILE_MB: Final = 10
MAX_FILE_MB: Final = 50
