# OneDrive MCP

Home-Assistant-Custom-Integration, die einen eigenen MCP-Server bereitstellt und
Claude vollen Lese-/Schreib-/Löschzugriff auf das persönliche Microsoft OneDrive
gibt – an beliebigem Pfad, nicht nur innerhalb eines App-Ordners.

> **Status: M1 (OAuth2-Spike).** Die Anmeldung bei Microsoft und das Speichern
> des Tokens funktionieren. Es gibt aber noch **keinen MCP-Endpunkt und keine
> Tools** – für Claude ist die Integration noch nicht nutzbar. Die
> Implementierung erfolgt schrittweise in Claude Code, siehe [`SPEC.md`](SPEC.md)
> Abschnitt 7.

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
  - Plattform „Web" mit Redirect-URI (siehe [Einrichtung](#einrichtung)).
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

### 1. Azure-App-Registrierung prüfen

Im [Azure-Portal](https://portal.azure.com/#view/Microsoft_AAD_RegisteredApps/ApplicationsListBlade)
in der App „onedrive-mcp-ha":

1. **Unterstützte Kontotypen:** „Nur persönliche Microsoft-Konten".
2. **Authentifizierung → Plattform „Web"** mit genau der Redirect-URI, die
   Home Assistant verwendet:
   - `https://my.home-assistant.io/redirect/oauth`, wenn die Integration
     „My Home Assistant" geladen ist (Standard, Teil von `default_config`);
   - sonst `https://<URL, über die du HA im Browser öffnest>/auth/external/callback`.

   Home Assistant zeigt die passende URI auch im Dialog
   „Anwendungsanmeldedaten hinzufügen" an.
3. **API-Berechtigungen:** Microsoft Graph, delegiert, `Files.ReadWrite.All`
   (`offline_access` und `openid` werden beim Login automatisch angefragt).
4. **Zertifikate & Geheimnisse:** einen geheimen Clientschlüssel anlegen und
   dessen **Wert** (nicht die Geheimnis-ID) notieren. Ablaufdatum beachten –
   läuft er ab, muss ein neuer in Home Assistant hinterlegt werden.

### 2. Integration installieren und anmelden

1. Integration installieren (siehe [Installation](#installation)) und Home
   Assistant neu starten.
2. *Einstellungen → Geräte & Dienste → Integration hinzufügen → „OneDrive MCP"*.
3. Beim ersten Mal fragt Home Assistant nach den Anwendungsanmeldedaten:
   Client-ID (Anwendungs-ID) und geheimen Clientschlüssel eintragen.
   Alternativ vorab unter *Einstellungen → Geräte & Dienste → ⋮ →
   Anwendungsanmeldedaten*.
4. Weiterleitung zu Microsoft: mit dem persönlichen Konto anmelden und die
   Berechtigungen bestätigen.
5. Nach der Rückleitung prüft die Integration einmal per Microsoft Graph, ob
   das OneDrive erreichbar ist, und legt den Eintrag „OneDrive MCP (<Name>)" an.

Access- und Refresh-Token speichert Home Assistant im Config-Entry; das
Access-Token wird automatisch erneuert. Lehnt Microsoft die Erneuerung ab
(Zugriff widerrufen, Refresh-Token abgelaufen), fordert Home Assistant zur
erneuten Anmeldung auf – dabei muss dasselbe Microsoft-Konto verwendet werden.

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
