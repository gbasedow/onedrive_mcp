# OneDrive MCP

Home-Assistant-Custom-Integration, die einen eigenen MCP-Server bereitstellt und
Claude vollen Lese-/Schreib-/Löschzugriff auf das persönliche Microsoft OneDrive
gibt – an beliebigem Pfad, nicht nur innerhalb eines App-Ordners.

> **Status: Gerüst (M0).** Diese Integration ist aktuell **nicht funktionsfähig**.
> Es existiert noch kein OAuth2-Flow, kein HTTP-Endpunkt und keine Tools. Die
> Implementierung erfolgt schrittweise in Claude Code, siehe
> [`docs/START-PROMPT.md`](docs/START-PROMPT.md) und [`SPEC.md`](SPEC.md).

## Inhalt

- [Voraussetzungen](#voraussetzungen)
- [Architektur](#architektur)
- [Geplante Tools](#geplante-tools)
- [Installation](#installation)
- [Einrichtung](#einrichtung)
- [Verbindung mit Claude](#verbindung-mit-claude)
- [Optionen](#optionen)
- [Sicherheit](#sicherheit)

## Voraussetzungen

- Home Assistant mit Nabu-Casa-Fernzugriff (für die externe Erreichbarkeit des
  MCP-Endpunkts) oder ein anderer HTTPS-Zugang zu deiner HA-Instanz.
- Eine eigene Azure-App-Registrierung (Entra ID) für den Zugriff auf Microsoft
  Graph:
  - Kontotyp: nur persönliche Microsoft-Konten.
  - Delegierte Berechtigung: `Files.ReadWrite.All`.
  - Redirect-URI: `https://<deine-nabu-casa-domain>/auth/external/callback`
    (wird im Rahmen des Config-Flows in Home Assistant eingerichtet, sobald
    dieser existiert).
  - Client-ID und Client-Secret werden **nicht** in diesem Repo gespeichert,
    sondern über Home Assistants „Application Credentials" hinterlegt.
- Ein langlebiges Zugriffstoken (Long-Lived Access Token) deines Home-Assistant-
  Benutzers, um den MCP-Endpunkt selbst zu authentifizieren.

## Architektur

Siehe [`SPEC.md`](SPEC.md) für das vollständige Architekturdiagramm. Kurzfassung:
Claude spricht über Nabu Casa den HA-Webserver an, dort nimmt diese Integration
MCP-Anfragen per Bearer-Token entgegen und übersetzt sie – nach erneuter,
getrennter OAuth2-Authentifizierung – in Microsoft-Graph-Aufrufe gegen OneDrive.

## Geplante Tools

| Tool                    | Stufe    | Zweck                                   |
|--------------------------|----------|-------------------------------------------|
| `onedrive_list`           | Lesen    | Ordnerinhalt auflisten                     |
| `onedrive_search`         | Lesen    | Dateien/Ordner suchen                      |
| `onedrive_download`       | Lesen    | Datei lesen/herunterladen                  |
| `onedrive_upload`         | Ändern   | Datei an beliebigem Pfad hochladen         |
| `onedrive_create_folder`  | Ändern   | Ordner anlegen                             |
| `onedrive_move`           | Ändern   | Datei/Ordner verschieben                   |
| `onedrive_rename`         | Ändern   | Datei/Ordner umbenennen                    |
| `onedrive_delete`         | Löschen  | Datei/Ordner löschen                       |
| `onedrive_get_audit_log`  | Lesen    | Audit-Log abrufen                          |

Jedes Tool kann einzeln aktiviert/deaktiviert werden. Standardmäßig sind nur die
Lese-Tools aktiv.

## Installation

Sobald die Integration funktionsfähig ist: Installation über
[HACS](https://hacs.xyz/) als benutzerdefiniertes Repository
(`gbasedow/onedrive_mcp`), danach Home Assistant neu starten.

## Einrichtung

Folgt mit dem ersten funktionsfähigen Release (ab M1/M2, siehe `SPEC.md`
Abschnitt 7).

## Verbindung mit Claude

Der MCP-Server ist über deine externe HA-URL (Nabu Casa) unter einem noch
festzulegenden Pfad erreichbar, abgesichert durch ein Long-Lived Access Token als
Bearer-Token – analog zur bestehenden Einbindung von
[`gmx_mail_mcp`](https://github.com/gbasedow/gmx_mail_mcp).

## Optionen

- Welche Tools aktiv sind.
- Welcher HA-Benutzer den Server nutzen darf.
- Ob und für welche Tools ein Bestätigungscode bei ändernden/löschenden Aktionen
  nötig ist.
- Aufbewahrungsdauer des Audit-Logs.

## Sicherheit

- Zwei getrennte Authentifizierungsschichten (Client↔HA, HA↔Microsoft Graph) –
  Details siehe `SPEC.md` Abschnitt 4.
- Zugangsdaten werden nie im Code oder Repo gespeichert.
- Vollständiges Audit-Log aller Operationen.
- Bestätigungscode-Pflicht für destruktive Aktionen (konfigurierbar).

## Lizenz

MIT, siehe [`LICENSE`](LICENSE).
