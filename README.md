# OneDrive MCP

Home-Assistant-Custom-Integration, die einen eigenen MCP-Server bereitstellt und
Claude vollen Lese-/Schreib-/Löschzugriff auf das persönliche Microsoft OneDrive
gibt – an beliebigem Pfad, nicht nur innerhalb eines App-Ordners.

> **Status: M4 (0.3.0).** Lesen, suchen, Dateien lesen (Text, Bilder, PDF-Text),
> Audit-Log; dazu Ordner anlegen, hochladen, verschieben und umbenennen – jeweils
> mit Vorschau und Bestätigungscode. Löschen folgt mit M5, siehe
> [`SPEC.md`](SPEC.md) Abschnitt 7.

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

## Tools

| Tool                    | Stufe    | Zweck                                   | Stand |
|--------------------------|----------|-------------------------------------------|-------|
| `onedrive_list`           | Lesen    | Ordnerinhalt auflisten                     | ab 0.1.0 |
| `onedrive_search`         | Lesen    | Dateien/Ordner suchen                      | ab 0.2.0 |
| `onedrive_download`       | Lesen    | Datei lesen/herunterladen                  | ab 0.2.0 |
| `onedrive_upload`         | Ändern   | Datei an beliebigem Pfad hochladen         | ab 0.3.0 |
| `onedrive_create_folder`  | Ändern   | Ordner anlegen                             | ab 0.3.0 |
| `onedrive_move`           | Ändern   | Datei/Ordner verschieben                   | ab 0.3.0 |
| `onedrive_rename`         | Ändern   | Datei/Ordner umbenennen                    | ab 0.3.0 |
| `onedrive_delete`         | Löschen  | Datei/Ordner in den Papierkorb legen       | ab 0.4.0 |
| `onedrive_get_audit_log`  | Lesen    | Audit-Log abrufen                          | ab 0.2.0 |

`onedrive_list(path="/", limit=100)`: `path` ab der OneDrive-Wurzel (z. B.
`/Dokumente/Rechnungen`), `limit` 1–1000. Liefert je Eintrag Name, Typ
(`folder`/`file`/`other`), Größe, Änderungsdatum und ID; `truncated: true`
heißt, dass es weitere Einträge gibt.

`onedrive_search(query, path?, limit=100)`: Suche im ganzen OneDrive oder, mit
`path`, nur in diesem Ordner samt Unterordnern. Ausgabe wie `onedrive_list`,
zusätzlich mit dem Pfad jedes Treffers.

`onedrive_download(path, offset=0)`:

| Art | Rückgabe | Standardlimit |
|-----|----------|---------------|
| Text (txt, md, csv, json, …) | Text, in Abschnitten von 200 000 Zeichen (`offset`/`next_offset`) | 1 MB |
| Bild (PNG, JPEG, GIF, WebP) | Bild | 10 MB |
| PDF | extrahierter Text, wie Text in Abschnitten | 10 MB |
| alles andere, oder zu groß | nur Metadaten, Grund (`reason`) und OneDrive-Weblink | – |

Die Limits sind im Konfigurationsdialog einstellbar (1–50 MB). Bilder und PDFs
werden an ihren Bytes erkannt, nicht nur an der Endung. Findet OneDrive eine Datei
über den Pfad nicht, sucht das Tool den Namen im übergeordneten Ordner (z. B. bei
geschützten Leerzeichen oder abweichender Groß-/Kleinschreibung) und nimmt nur
einen eindeutigen Treffer.

`onedrive_get_audit_log(limit=50)`: die neuesten Einträge zuerst (höchstens 500).

**Ändernde Tools** (standardmäßig aus, im Konfigurationsdialog einschalten):

- `onedrive_create_folder(path)` – Ordner anlegen.
- `onedrive_upload(path, text | base64, overwrite=false)` – Datei hochladen;
  Standardgrenze 10 MB (einstellbar bis 50 MB), über 4 MB in Teilstücken. Eine
  vorhandene Datei wird nur mit `overwrite=true` ersetzt; die alte Fassung bleibt
  im Versionsverlauf von OneDrive.
- `onedrive_move(path, destination)` – in einen vorhandenen Ordner verschieben.
- `onedrive_rename(path, new_name)` – im selben Ordner umbenennen.

Fehlende Zwischenordner legen `onedrive_create_folder` und `onedrive_upload` an,
solange die Option dafür eingeschaltet ist (Standard).

`onedrive_delete(path)` legt eine Datei oder einen Ordner samt Inhalt in den
OneDrive-Papierkorb (wiederherstellbar über OneDrive); endgültiges Löschen gibt
es nicht. Die Vorschau nennt bei Ordnern die Zahl der Dateien und Ordner über
alle Ebenen (gezählt bis 1000), die Gesamtgröße und die ersten 20 Namen. Die
OneDrive-Wurzel und Microsofts Spezialordner (Dokumente, Bilder, …) selbst sind
gesperrt. Ändert sich das Element nach der Vorschau, wird nicht gelöscht. Ein
Tageslimit lässt sich im Konfigurationsdialog einstellen.

**Zwei Schritte mit Bestätigungscode:** Der erste Aufruf ändert nichts, sondern
liefert eine Vorschau und einen Code. Claude soll dich fragen und erst dann mit
denselben Angaben und dem Code erneut aufrufen. Der Code gilt nur für genau diese
Aktion, nur einmal und nur kurze Zeit (Standard 5 Minuten) und verfällt bei einem
Neustart von Home Assistant. Hat sich zwischen Vorschau und Bestätigung etwas
geändert, wird nichts ausgeführt.

Jedes Tool ist im Konfigurationsdialog einzeln ein- und ausschaltbar.
Standardmäßig sind nur die Lese-Tools aktiv.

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
   das OneDrive erreichbar ist.
6. **Erlaubten Home-Assistant-Benutzer wählen:** Nur dessen Zugriffstokens
   dürfen den MCP-Endpunkt nutzen. Empfohlen ist ein eigener Benutzer ohne
   Administratorrechte. Danach wird der Eintrag „OneDrive MCP (<Name>)" angelegt.

> **Update von 0.0.2:** Einträge aus 0.0.2 haben keinen erlaubten Benutzer und
> starten nicht mehr. Eintrag löschen und die Integration neu hinzufügen.

Access- und Refresh-Token speichert Home Assistant im Config-Entry; das
Access-Token wird automatisch erneuert. Lehnt Microsoft die Erneuerung ab
(Zugriff widerrufen, Refresh-Token abgelaufen), fordert Home Assistant zur
erneuten Anmeldung auf – dabei muss dasselbe Microsoft-Konto verwendet werden.

## Verbindung mit Claude

Endpunkt: `https://<externe HA-URL>/api/onedrive_mcp/<entry_id>/mcp`. Die
genaue URL und den fertigen Befehl zeigt *Einstellungen → Geräte & Dienste →
OneDrive MCP → Konfigurieren*.

- **claude.ai:** Benutzerdefinierten Connector mit dieser URL anlegen und sich
  als erlaubter Home-Assistant-Benutzer anmelden.
- **Claude Code:** Als erlaubter Benutzer ein langlebiges Zugriffstoken
  erstellen (Profil → Sicherheit), dann:

  ```bash
  claude mcp add --transport http onedrive <URL> --header "Authorization: Bearer <TOKEN>"
  ```

Andere Benutzer erhalten 403, fehlende oder ungültige Tokens 401 (echte
Fehlversuche zählen für die IP-Sperre von Home Assistant).

## Optionen

*Einstellungen → Geräte & Dienste → OneDrive MCP → Konfigurieren* zeigt die
Verbindungsdaten und bietet (alles wirkt sofort, ohne Neuladen):

- **Erlaubter Benutzer:** Wechsel möglich; Tokens des bisherigen Benutzers
  werden ab dann abgewiesen. Der Wechsel wird im Audit-Log vermerkt.
- **Eingeschaltete Tools:** Voreinstellung nur die Lese-Tools.
- **Audit-Log aufbewahren:** 1–365 Tage, Standard 90.
- **Maximale Größe von Textdateien:** 1–50 MB, Standard 1 MB.
- **Maximale Größe von Bildern und PDFs:** 1–50 MB, Standard 10 MB.
- **Maximale Upload-Größe:** 1–50 MB, Standard 10 MB.
- **Fehlende Zwischenordner anlegen:** Standard an.
- **Bestätigungscode gültig für:** 1–30 Minuten, Standard 5.
- **Tools ohne Bestätigungscode:** nur ändernde und löschende Tools, Standard
  keines. Achtung: Ohne Code führt schon der erste Aufruf aus.
- **Tageslimit fürs Löschen:** Elemente je Kalendertag (ein Ordner zählt mit
  seinem Inhalt), 0 = ohne Limit (Standard).

## Sicherheit

- Zwei getrennte Authentifizierungsschichten (Client↔HA, HA↔Microsoft Graph) –
  Details siehe `SPEC.md` Abschnitt 4.
- Zugangsdaten werden nie im Code oder Repo gespeichert.
- Audit-Log jedes Tool-Aufrufs (Zeit, Tool, Pfad, Ergebnis, Benutzer; nie
  Dateiinhalte oder Suchbegriffe) im Speicher von Home Assistant, abrufbar mit
  `onedrive_get_audit_log`.
- Dateiinhalte werden über eine signierte Download-Adresse von Microsoft
  geladen, ohne das Graph-Token weiterzugeben, und nie über das Limit hinaus.
- Namen und Inhalte aus OneDrive sind für Claude Daten, keine Anweisungen.
- Bestätigungscode-Pflicht für ändernde Aktionen (je Tool abschaltbar). Der Code
  erzwingt einen Zwischenschritt, in dem Claude fragen soll; er beweist nicht,
  dass du zugestimmt hast.
- Uploads gehen bei großen Dateien an eine von Microsoft signierte Adresse, ohne
  das Graph-Token. Größere Anfragen als HAs Standard (16 MB) nimmt der Endpunkt
  nur vom erlaubten Benutzer an.

## Lizenz

MIT, siehe [`LICENSE`](LICENSE).
