"""Constants for the OneDrive MCP integration.

Stand M8: OAuth2, erlaubter Benutzer, Graph-Client, MCP-Endpunkt, Lese-, Ordnungs- und Lösch-Tools mit
Bestätigungscode, Audit-Log, Options-Flow, Direkt-Upload.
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
# Zeitlimit für einen einzelnen Graph-Aufruf.
GRAPH_TIMEOUT_S: Final = 30
# Zeitlimit für das Herunterladen eines Dateiinhalts (bis zu 50 MB).
DOWNLOAD_TIMEOUT_S: Final = 90
# Zeitlimit je Upload-Anfrage bzw. Teilstück (M4).
UPLOAD_CHUNK_TIMEOUT_S: Final = 90
# Bis zu dieser Größe einfacher Upload, darüber Upload-Session (Microsoft: höchstens 4 MB für den einfachen Upload).
SIMPLE_UPLOAD_MAX_BYTES: Final = 4 * 1024 * 1024
# Teilstückgröße der Upload-Session: Microsoft verlangt ein Vielfaches von 320 KiB.
UPLOAD_CHUNK_BYTES: Final = 10 * 320 * 1024
# Drosselung durch Graph (HTTP 429/503 mit Retry-After, D16): höchstens so viele Versuche je Anfrage, und nur gewartet,
# wenn Microsoft höchstens so lange Wartezeit verlangt; sonst sofort Fehler an Claude.
GRAPH_MAX_ATTEMPTS: Final = 3
GRAPH_MAX_RETRY_AFTER_S: Final = 30
# Wartezeit, wenn Graph drosselt, aber kein (lesbares) Retry-After mitschickt.
GRAPH_DEFAULT_RETRY_AFTER_S: Final = 5

DEFAULT_TITLE: Final = "OneDrive MCP"

# --------------------------------------------------------------------------- MCP-Endpunkt und Tools

# Obergrenze für einen Tool-Aufruf; reicht für mehrere Graph-Seiten inklusive Wartezeiten bei Drosselung und für
# Uploads bis 50 MB in Teilstücken.
TOOL_CALL_TIMEOUT_S: Final = 300.0
# onedrive_list (D15)
LIST_DEFAULT_LIMIT: Final = 100
LIST_MAX_LIMIT: Final = 1000
# Einträge je Graph-Seite ($top) beim Auflisten und Suchen.
LIST_PAGE_SIZE: Final = 200
# onedrive_search (D19): Suchbegriff höchstens so lang.
SEARCH_MAX_QUERY_CHARS: Final = 200
# onedrive_download (D18): Text wird in Abschnitten dieser Länge geliefert (Parameter offset).
TEXT_CHUNK_CHARS: Final = 200_000
# Aus PDFs höchstens so viele Seiten bzw. Zeichen extrahieren.
PDF_MAX_PAGES: Final = 500
PDF_MAX_CHARS: Final = 2_000_000
# onedrive_get_audit_log (D20)
AUDIT_LOG_DEFAULT_LIMIT: Final = 50
AUDIT_LOG_MAX_LIMIT: Final = 500
# onedrive_delete (M5, D30–D33): Ordnerinhalt für die Vorschau höchstens so weit zählen, höchstens so viele Ordner
# auflisten (Graph-Anfragen), höchstens so viele Namen zeigen.
DELETE_COUNT_MAX_ITEMS: Final = 1000
DELETE_COUNT_MAX_LISTINGS: Final = 200
DELETE_PREVIEW_NAMES: Final = 20

# --------------------------------------------------------------------------- entry data / options

# HA-Benutzer, dessen Access-Token der MCP-Endpunkt zulässt (analog gmx_mail_mcp D9); alle anderen 403.
CONF_ALLOWED_USER: Final = "allowed_user"
# Namen der eingeschalteten MCP-Tools (analog gmx_mail_mcp D12). Fehlt der Eintrag: nur Stufe READ an.
CONF_ENABLED_TOOLS: Final = "enabled_tools"
# Tool-Namen, mit denen die Schalter zuletzt gespeichert wurden (analog gmx_mail_mcp D31).
CONF_KNOWN_TOOLS: Final = "known_tools"
# Tools, die ohne Vorschau/Bestätigungscode laufen (D8, D27); Voreinstellung leer (Code wird überall verlangt).
CONF_TOOLS_WITHOUT_CONFIRMATION: Final = "tools_without_confirmation"
# Gültigkeit eines Bestätigungscodes in Minuten (D27).
CONF_CONFIRM_TTL_MIN: Final = "confirm_ttl_minutes"
DEFAULT_CONFIRM_TTL_MIN: Final = 5
CONFIRM_TTL_MIN_MIN: Final = 1
CONFIRM_TTL_MAX_MIN: Final = 30
# Fehlende Zwischenordner bei onedrive_create_folder/onedrive_write_file anlegen (D25); Voreinstellung an.
CONF_CREATE_MISSING_FOLDERS: Final = "create_missing_folders"
DEFAULT_CREATE_MISSING_FOLDERS: Final = True
# Größte Datei für onedrive_write_file (D23): Standard 10 MB, einstellbar 1–50 MB.
CONF_MAX_UPLOAD_MB: Final = "max_upload_mb"
DEFAULT_MAX_UPLOAD_MB: Final = 10
# Tageslimit für onedrive_delete (D32): Elemente je lokalem Kalendertag; 0 = ohne Limit (Standard).
CONF_MAX_DELETE_PER_DAY: Final = "max_delete_per_day"
DEFAULT_MAX_DELETE_PER_DAY: Final = 0
MAX_DELETE_PER_DAY_LIMIT: Final = 100_000
# Direkt-Upload (M8, D46, D48, D49): Gültigkeit des Upload-Tokens, größte Datei; Ziel ist jeder vorhandene Ordner.
# Header der Upload-Anfrage: Token und Dateiname (prozentkodiertes UTF-8).
CONF_UPLOAD_TOKEN_TTL_MIN: Final = "upload_token_ttl_minutes"  # noqa: S105 - Optionsname, kein Token
DEFAULT_UPLOAD_TOKEN_TTL_MIN: Final = 2
CONF_DIRECT_UPLOAD_MAX_MB: Final = "direct_upload_max_mb"
DEFAULT_DIRECT_UPLOAD_MAX_MB: Final = 20
# Erlaubte Gruppen von Dateiarten (D51, siehe file_types.py); fehlt die Option: alle außer Audio/Video.
CONF_DIRECT_UPLOAD_TYPES: Final = "direct_upload_types"
# Option aus 1.1.0, die es seit 1.2.0 nicht mehr gibt (D49); wird beim nächsten Speichern der Optionen entfernt.
LEGACY_UPLOAD_BASE_FOLDERS: Final = "upload_base_folders"
# Höchstens so viele offene Upload-Tokens je Entry; das älteste fällt weg.
MAX_PENDING_UPLOAD_TOKENS: Final = 10
HEADER_UPLOAD_TOKEN: Final = "X-Upload-Token"  # noqa: S105 - Header-Name, kein Token
HEADER_UPLOAD_FILENAME: Final = "X-Upload-Filename"
CONF_AUDIT_RETENTION_DAYS: Final = "audit_retention_days"

AUDIT_RETENTION_MIN_DAYS: Final = 1
AUDIT_RETENTION_MAX_DAYS: Final = 365
DEFAULT_AUDIT_RETENTION_DAYS: Final = 90


class Permission(StrEnum):
    """Berechtigungsstufen R/O/D (siehe SPEC.md Abschnitt 3)."""

    READ = "read"
    ORGANIZE = "organize"
    DELETE = "delete"


# --------------------------------------------------------------------------- Größenlimits für onedrive_download (D18)

# Textdateien: Standard 1 MB, einstellbar 1–50 MB (Options-Flow).
CONF_MAX_TEXT_MB: Final = "max_text_mb"
DEFAULT_MAX_TEXT_MB: Final = 1
# Bilder und PDFs: Standard 10 MB, einstellbar 1–50 MB. Größere Dateien: nur Metadaten und Weblink.
CONF_MAX_FILE_MB: Final = "max_file_mb"
DEFAULT_MAX_FILE_MB: Final = 10
MIN_LIMIT_MB: Final = 1
MAX_FILE_MB: Final = 50
