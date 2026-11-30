# Entscheidungen (DECISIONS)

Nummerierte Entscheidungen aus der Planungsphase (Chat, November 2026). Dient als
verbindliche Referenz für Claude Code – bei Widersprüchen zwischen Code/Kommentaren
und diesem Dokument gilt dieses Dokument, bis der Nutzer etwas anderes festlegt.

## D1 – Architektur: HA-Integration mit eigenem HTTP-Endpunkt (kein Add-on)
`onedrive_mcp` ist eine Home-Assistant-Custom-Integration, die ihren eigenen MCP-
Server als `HomeAssistantView` innerhalb des HA-Webservers registriert – exakt wie
`gbasedow/gmx_mail_mcp`. Kein eigenständiges Docker-Add-on, kein eigener Port. Das
macht die Erreichbarkeit über Nabu Casa automatisch möglich, weil Nabu Casa den
gesamten HA-Webserver durchreicht, nicht nur einzelne Add-ons.

## D2 – Wer nutzt den Server
Ausschließlich Claude (Claude.ai / Claude Code), analog zum GMX-Server. Keine
weiteren MCP-Clients vorgesehen.

## D3 – Auth Client ↔ HA
Bearer-Auth per Home-Assistant Long-Lived Access Token, geprüft über
`hass.auth.async_validate_access_token` (siehe `auth.py` in gmx_mail_mcp als
Vorlage). Zusätzlich Einschränkung auf einen konfigurierten HA-Benutzer
(`CONF_ALLOWED_USER`), wie bei gmx_mail_mcp.

## D4 – Auth HA ↔ Microsoft Graph
Separate OAuth2-Schicht über `config_entry_oauth2_flow` + `application_credentials`.
Eigene Azure-App-Registrierung „onedrive-mcp-ha" (nur persönliche Microsoft-Konten),
Scope `Files.ReadWrite.All` (+ `offline_access`, `openid`). Endpunkte: `/consumers/`
(nicht `/common/`), siehe `const.py`.

## D5 – Berechtigungsumfang: volle Verzeichnisverwaltung
`Files.ReadWrite.All` deckt Dateien UND Ordner ab (beides sind DriveItems in Graph).
Es gibt keine separate Ordner-Berechtigung. Operationen: Hochladen (beliebiger
Pfad), Herunterladen/Lesen, Auflisten/Suchen, Löschen, Verschieben, Umbenennen,
Ordner anlegen. Nicht auf die App-Ordner-Beschränkung der Core-`onedrive`-
Integration limitiert.

## D6 – Speicherung der Azure-Zugangsdaten
Client-ID/-Secret werden über die HA-eigene „Application Credentials"-UI
hinterlegt, niemals im Code oder in committeten Dateien. Der tatsächliche Secret-
Wert aus der Azure-Portal-Einrichtung ist an den Nutzer übergeben worden und wird
hier nicht wiederholt.

## D7 – Koexistenz mit Core-`onedrive`
Die Core-Integration `onedrive` bleibt parallel bestehen (z. B. für Backups/App-
Ordner-Uploads). `onedrive_mcp` ersetzt sie nicht und darf nicht mit ihr um
Domain-Namen/Entities kollidieren (eigene Domain `onedrive_mcp`).

## D8 – Bestätigung bei destruktiven Aktionen
Konfigurierbar über eine Option im Config-/Options-Flow (nicht global fest
verdrahtet). Vorgabe: analog gmx_mail_mcp mit Bestätigungscode (HMAC-signiert,
einmalig, zeitlich begrenzt, siehe `confirm.py`-Vorlage), der Nutzer kann einzelne
Tools davon ausnehmen (`CONF_TOOLS_WITHOUT_CONFIRMATION`).

## D9 – Audit-Log
Vollständiges Audit-Log aller Operationen, analog `gmx_get_audit_log` in
gmx_mail_mcp. Retention konfigurierbar (`CONF_AUDIT_RETENTION_DAYS`).

## D10 – Einzeln schaltbare Tools
Jedes MCP-Tool ist einzeln ein-/ausschaltbar (Options-Flow), analog gmx_mail_mcp.
Voreinstellung: nur Tools der Stufe READ sind standardmäßig aktiv.

## D11 – Repository
Neues, öffentliches GitHub-Repo `gbasedow/onedrive_mcp`. Sprache der UI/README:
Deutsch (HA-Standard, keine besondere Präferenz des Nutzers).

## D12 – Entwicklungsweise
Planung (dieses Dokument + SPEC.md + CLAUDE.md + Startprompt) im Chat, die eigent-
liche Implementierung erfolgt in Claude Code, in Meilensteinen – analog zu
gmx_mail_mcp.

## D13 – Erlaubter HA-Benutzer im Config-Flow (M2)
Der erlaubte HA-Benutzer (`CONF_ALLOWED_USER`, D3) wird im Config-Flow direkt nach dem Microsoft-Login gewählt
(Schritt `allowed_user`), wie bei gmx_mail_mcp. Auswahl: aktive, nicht systemeigene Benutzer, Nicht-Administratoren
zuerst. Breaking Change gegenüber 0.0.2: Einträge ohne erlaubten Benutzer starten nicht (`ConfigEntryError` mit
Hinweis); keine Migration, Eintrag löschen und neu einrichten. Beim Reauth bleibt der Benutzer erhalten.

## D14 – Minimales Audit-Log ab M2
Jeder `tools/call` eines vorhandenen, eingeschalteten Tools wird festgehalten (alle Stufen, auch READ): Zeit (UTC),
Tool, Stufe, Ergebnis (`ok`, `error`, `internal_error`, `cancelled`), Pfad (bereinigt, max. 400 Zeichen), Anzahl,
HA-Benutzer-ID, kurzer Fehlercode. Nie Dateiinhalte oder Tokens. Speicher: `.storage/onedrive_mcp.<entry_id>.audit`,
90 Tage, höchstens 5000 Einträge; wird mit dem Eintrag gelöscht. `onedrive_get_audit_log` und einstellbare
Aufbewahrung folgen in M3.

## D15 – `onedrive_list(path, limit)`
Erstes Tool. `path` ab der OneDrive-Wurzel (Standard `/`), `limit` 1–1000 (Standard 100). Pfade ohne `.`/`..`,
Steuerzeichen und in OneDrive verbotene Zeichen; leere Segmente werden entfernt. Seitenweise über
`@odata.nextLink` (nur Graph-Host erlaubt). Ausgabe als JSON: `path`, `count`, `truncated`, `items` mit `name`,
`type`, `size`, `modified`, `id`, bei Ordnern `child_count`.

## D16 – Drosselung durch Microsoft Graph
Bei HTTP 429 und 503 wird `Retry-After` (Sekunden oder HTTP-Datum, ohne Angabe 5 s) beachtet, aber nur bis 30 s;
verlangt Graph länger, geht sofort ein Fehler mit der Wartezeit an Claude. Höchstens 3 Versuche je Anfrage. Außerdem:
Bei HTTP 401 wird das Access-Token einmal erneuert und die Anfrage wiederholt, erst danach startet der Reauth-Flow.

## D17 – Options-Flow vorgezogen
Der Options-Flow kommt nicht erst mit M5, sondern schrittweise: Tool-Schalter (D10), Aufbewahrung des Audit-Logs (D9)
und ggf. Wechsel des erlaubten Benutzers in M3; Ausnahmen vom Bestätigungscode (D8) in M4 zusammen mit dem
Bestätigungscode. Grund: Die ORGANIZE-Tools aus M4 sind standardmäßig aus und wären ohne Schalter bis M5 nicht nutzbar.
M5 reiht nur noch das DELETE-Tool ein.
