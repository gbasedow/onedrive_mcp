# SPEC – OneDrive MCP

## 1. Rahmen

Home-Assistant-Custom-Integration, die einen eigenen MCP-Server (JSON-RPC 2.0,
Streamable-HTTP-Transport, zustandslos, POST-only) als HTTP-Endpunkt innerhalb
des HA-Webservers bereitstellt. Zweck: Claude (claude.ai / Claude Code) erhält
vollen Lese-/Schreib-/Löschzugriff auf das persönliche OneDrive des Nutzers –
beliebiger Pfad, nicht auf einen App-Ordner beschränkt. Architektur- und
Entscheidungs-Vorlage: `gbasedow/gmx_mail_mcp` (siehe `docs/DECISIONS.md`).

## 2. Architektur

```
Claude (claude.ai / Claude Code)
        │  HTTPS, Bearer <HA Long-Lived Access Token>
        ▼
Nabu Casa Remote UI  (reicht den gesamten HA-Webserver durch)
        │
        ▼
Home Assistant http-Komponente
        │
        ▼
custom_components/onedrive_mcp/http.py :: McpView (HomeAssistantView)
        │  1) Bearer-Token prüfen (hass.auth.async_validate_access_token)
        │  2) erlaubten Benutzer prüfen (CONF_ALLOWED_USER)
        │  3) Transport-Checks (Origin/Content-Type/Accept, POST-only)
        ▼
custom_components/onedrive_mcp/mcp/server.py  (JSON-RPC Dispatch)
        │
        ▼
custom_components/onedrive_mcp/mcp/registry.py
        │  - welche Tools sind aktiv (CONF_ENABLED_TOOLS)
        │  - Bestätigungscode nötig? (confirm.py, CONF_TOOLS_WITHOUT_CONFIRMATION)
        │  - Audit-Log-Wrapper (audit.py)
        ▼
custom_components/onedrive_mcp/mcp/tools/*.py  (list, upload, download, delete, move, …)
        │
        ▼
custom_components/onedrive_mcp/client/graph.py
        │  OAuth2 via config_entry_oauth2_flow + application_credentials
        │  (eigene Auth-Schicht, getrennt von der HA-Bearer-Auth oben!)
        ▼
Microsoft Graph API  (https://graph.microsoft.com/v1.0/me/drive/...)
        │
        ▼
OneDrive (persönliches Microsoft-Konto)
```

Direkt-Upload (M8, D46, D48, D49) als zweiter Weg in HA, ohne HA-Token:

```
Arbeitsumgebung von claude.ai ──HTTPS POST, X-Upload-Token (einmalig)──▶ Nabu Casa ──▶
custom_components/onedrive_mcp/upload_http.py :: DirectUploadView (/api/onedrive_mcp/<entry_id>/upload)
        │  Token (direct_upload.py, nur im Speicher), Name, Typ, Größe prüfen
        ▼
client/graph.py ──▶ Microsoft Graph (Upload in den Ordner per ID, conflictBehavior=rename)
```
Das Token stellt `onedrive_upload_local_file` aus (über den MCP-Weg oben); ohne offenes Token antwortet der
Endpunkt 404.

Zwei getrennte Auth-Schichten – nicht verwechseln:
1. **Client ↔ HA**: HA Long-Lived Access Token, Bearer-Auth, von HA selbst
   validiert (D3).
2. **HA ↔ Microsoft Graph**: OAuth2 Authorization Code Flow gegen die eigene
   Azure-App-Registrierung „onedrive-mcp-ha" (D4).

## 3. Tools (Entwurf – exakte Namen siehe `docs/OFFENE-PUNKTE.md` Punkt 2)

| Tool (Arbeitsname)        | Stufe | Zweck                                      |
|----------------------------|-------|---------------------------------------------|
| onedrive_list               | READ  | Ordnerinhalt auflisten                      |
| onedrive_search             | READ  | Dateien/Ordner suchen (ganzes Laufwerk/Pfad) |
| onedrive_download           | READ  | Datei lesen/herunterladen                   |
| onedrive_write_file             | ORGANIZE | Textdatei (selbst verfasst) an beliebigem Pfad schreiben; Base64 nur für andere Formate oder zum Ersetzen (D51; Name seit 1.3.0, D52) |
| onedrive_create_folder      | ORGANIZE | Ordner anlegen                           |
| onedrive_move               | ORGANIZE | Datei/Ordner verschieben                  |
| onedrive_rename             | ORGANIZE | Datei/Ordner umbenennen                   |
| onedrive_delete             | DELETE | Datei/Ordner löschen                        |
| onedrive_restore            | ORGANIZE | Datei/Ordner aus dem Papierkorb wiederherstellen (M7) |
| onedrive_get_audit_log      | READ  | Audit-Log abrufen                           |
| onedrive_upload_local_file | ORGANIZE | Einmal-Token für den Direkt-Upload vorhandener Dateien aus der Arbeitsumgebung (M8; Dateiarten D51, Name D52) |

Stufen R/O/D wie in `const.py::Permission`. Default aktiv: nur READ-Tools (D10).
ORGANIZE/DELETE-Tools verlangen per Default einen Bestätigungscode (D8), außer
der Nutzer nimmt sie über `CONF_TOOLS_WITHOUT_CONFIRMATION` aus.

## 4. Sicherheit

- Bearer-Token-Pflicht + Benutzer-Einschränkung (D3).
- OAuth2-Token für Graph werden über `application_credentials` verwaltet, nie im
  Code oder in committeten Dateien (D6).
- Jedes Tool einzeln schaltbar (D10).
- Bestätigungscode für destruktive/ändernde Aktionen, konfigurierbar (D8),
  HMAC-signiert, einmalig, zeitlich begrenzt (Vorlage: `confirm.py` in
  gmx_mail_mcp).
- Vollständiges Audit-Log aller Operationen, Retention konfigurierbar (D9).
- Upload-Endpunkt des Direkt-Uploads ohne HA-Token, geschützt durch Einmal-Token (256 Bit, kurz gültig, an einen
  Ordner gebunden), Typ- und Größenprüfung; Fehlversuche zählen für HAs IP-Sperre (D46, D48). Ordner frei wählbar,
  Freigabe per Bestätigungscode (D49); Binärsensor „Upload-Endpunkt aktiv“ zeigt, ob ein Token offen ist.
- `Files.ReadWrite.All` ist das einzige benötigte Graph-Scope; keine weitergehenden
  Berechtigungen anfordern.

## 5. Konfiguration

Config-Flow (seit M1, `config_flow.py`):
- OAuth2-Setup (Login via Microsoft, Redirect, Token-Speicherung), erlaubter Benutzer (seit M2, D13).
- Options-Flow (D17): `CONF_ENABLED_TOOLS`, `CONF_AUDIT_RETENTION_DAYS` und Wechsel des erlaubten Benutzers ab M3;
  `CONF_TOOLS_WITHOUT_CONFIRMATION` ab M4; Token-Gültigkeit und Größe des Direkt-Uploads ab M8 (Basisordner nur in 1.1.0, D49).

## 6. Tests

Analog gmx_mail_mcp: pytest mit `pytest-homeassistant-custom-component`,
Graph-Client über `aioresponses` oder ähnliches gemockt. CI-Workflow siehe
`.github/workflows/validate.yml` (hassfest, HACS-Validation, Versions-Check).

## 7. Meilensteine

| ID | Inhalt                                                        | Status  |
|----|----------------------------------------------------------------|---------|
| M0 | Gerüst: manifest.json, const.py, __init__.py, Planungsdokumente | erledigt |
| M1 | OAuth2-Spike: config_flow.py mit Microsoft-Login, Token-Speicherung, noch ohne Tools | erledigt (0.0.2) |
| M2 | HTTP-Endpunkt (http.py, McpView) + erstes READ-Tool (onedrive_list) + minimales Audit-Log (D14) + 429-Retry (D16) | erledigt (0.1.0) |
| M3 | Weitere READ-Tools (download, search) + `onedrive_get_audit_log` + Options-Flow (Tool-Schalter, Aufbewahrung, Größenlimits, erlaubter Benutzer) (D17–D21) | erledigt (0.2.0) |
| M4 | ORGANIZE-Tools (upload, create_folder, move, rename) + Bestätigungscode + Bestätigungs-Ausnahmen im Options-Flow (D23–D27) | erledigt (0.3.0) |
| M5 | DELETE-Tool (in vorhandene Schalter und Bestätigungs-Ausnahmen eingereiht), nur Papierkorb, Tageslimit (D30–D33) | erledigt (0.4.0) |
| M6 | Veröffentlichung vorbereitet (Marketplace/HACS, `hacs.json`, Kategorie, CI-Abgleich, nächtliche Prüfung), README, Zwei-Schritt-Modul, Audit-Ergänzungen (D34–D37) | erledigt (0.5.0) |
| M7 | `onedrive_restore` (Wiederherstellen aus dem Papierkorb über die `item_id` aus dem Audit-Log, D38–D41), Icon (D42) | erledigt (0.6.0, Korrekturen 0.6.1–0.6.3 nach den Live-Tests, D43–D45); live getestet, 1.0.0 als erstes Release (D35, D42) |
| M8 | Direkt-Upload aus der Arbeitsumgebung: `onedrive_upload_local_file`, Upload-Endpunkt mit Einmal-Token (D46); Spike Probe-Endpunkt (D47), Umsetzung (D48); jeder Ordner und Sensor (D49) | erledigt (1.1.0, 1.2.0) |

## 8. Risiken

- OAuth2-Flow in HA ist nicht trivial (Redirect-Handling, Token-Refresh) – deshalb
  als eigener Spike (M1) isoliert.
- Microsoft Graph Throttling (HTTP 429) – siehe `docs/OFFENE-PUNKTE.md` Punkt 8.
- Große Dateien (Upload-Session-Verfahren) – siehe `docs/OFFENE-PUNKTE.md` Punkt 4.
- Verwechslungsgefahr mit der Core-`onedrive`-Integration (eigene Domain beachten,
  D7).
