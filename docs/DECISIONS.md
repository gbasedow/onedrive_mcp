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
