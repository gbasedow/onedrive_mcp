# OneDrive MCP

Home-Assistant-Custom-Integration mit eigenem MCP-Server: Claude (claude.ai, Claude Code) liest und verwaltet dein
persönliches Microsoft OneDrive – an beliebigem Pfad, nicht nur in einem App-Ordner. Lesen, suchen, Dateien lesen
(Text, Bilder, PDF-Text), Ordner anlegen, hochladen, verschieben, umbenennen, in den Papierkorb legen und daraus
wiederherstellen, Fotos, PDFs, Office- und Textdateien direkt aus Claudes Arbeitsumgebung hochladen; jede Änderung mit Vorschau und
Bestätigungscode, jeder Aufruf im Audit-Log.

> **Stand: 1.3.1** (1.3.0 live getestet). Die zehn Tools aus 1.0.0 sind mit einem echten OneDrive getestet, der
> [Direkt-Upload](#direkt-upload-fotos-scans-dokumente) (`onedrive_upload_local_file`) mit Bildern und PDFs (1.2.0)
> sowie seit 1.3.0 mit Office-, OpenDocument- und Textdateien (DOCX, XLSX, ODT, MD, CSV).
> In 1.3.0 umbenannt: `onedrive_upload` → `onedrive_write_file`, `onedrive_request_upload_token` →
> `onedrive_upload_local_file` (gespeicherte Schalter gelten weiter, siehe [`CHANGELOG.md`](CHANGELOG.md)).
> Updates kommen über Releases (siehe [`CHANGELOG.md`](CHANGELOG.md)).

## Inhalt

- [Voraussetzungen](#voraussetzungen)
- [Installation](#installation)
- [Einrichtung](#einrichtung)
- [Verbindung mit Claude](#verbindung-mit-claude)
- [Tools](#tools)
- [Optionen](#optionen)
- [Sicherheit und Risiken](#sicherheit-und-risiken)
- [Grenzen](#grenzen)
- [Architektur und Entwicklung](#architektur-und-entwicklung)

## Voraussetzungen

- Home Assistant **2026.10.4 oder neuer** (getestet mit 2026.10.4, im Betrieb mit 2026.11.3).
- Ein HTTPS-Zugang zu Home Assistant von außen, z. B. Nabu-Casa-Fernzugriff – Claude ruft den MCP-Endpunkt über das
  Internet auf.
- Ein persönliches Microsoft-Konto mit OneDrive (keine Geschäfts- oder Schulkonten).
- Eine eigene Azure-App-Registrierung (Microsoft Entra ID), siehe [Einrichtung](#einrichtung).
- Ein Home-Assistant-Benutzer für Claude, am besten ohne Administratorrechte.

<!-- ha-marketplace:exclude-start -->
## Installation

[![Repository in Home Assistant öffnen](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=gbasedow&repository=onedrive_mcp&category=integration)

Der Link öffnet das Repository in deinem Home Assistant: ab **2026.11** im eingebauten **Marketplace**
(*Einstellungen → Marketplace*), bei **2026.10** in **HACS**. Kennt Home Assistant das Repository noch nicht, bietet
es an, es als benutzerdefiniertes Repository (Typ „Integration") hinzuzufügen.

Ohne den Link: das Repository `https://github.com/gbasedow/onedrive_mcp` als benutzerdefiniertes Repository vom Typ
„Integration" hinzufügen (in HACS: *⋮ → Benutzerdefinierte Repositories*) und „OneDrive MCP" installieren.

Beim ersten Installieren über den Marketplace ist kein Neustart nötig; nach einem Update (und bei HACS auch nach dem
ersten Installieren) Home Assistant neu starten.
<!-- ha-marketplace:exclude-end -->

## Einrichtung

### 1. Azure-App registrieren

Im [Azure-Portal unter App-Registrierungen](https://portal.azure.com/#view/Microsoft_AAD_RegisteredApps/ApplicationsListBlade)
eine neue App anlegen (Name beliebig, z. B. „onedrive-mcp-ha"):

1. **Unterstützte Kontotypen:** „Nur persönliche Microsoft-Konten".
2. **Authentifizierung → Plattform „Web"** mit genau der Umleitungs-URI, die Home Assistant verwendet:
   - `https://my.home-assistant.io/redirect/oauth`, wenn die Integration „My Home Assistant" geladen ist (Standard,
     Teil von `default_config`);
   - sonst `https://<URL, über die du HA im Browser öffnest>/auth/external/callback`.

   Home Assistant zeigt die passende URI auch im Dialog „Anwendungsanmeldedaten hinzufügen" an.
3. **API-Berechtigungen:** Microsoft Graph, delegiert, `Files.ReadWrite.All`. (`offline_access` und `openid` werden
   beim Anmelden automatisch angefragt.)
4. **Zertifikate & Geheimnisse:** einen geheimen Clientschlüssel anlegen und dessen **Wert** (nicht die Geheimnis-ID)
   notieren. Ablaufdatum beachten – läuft er ab, muss ein neuer in Home Assistant hinterlegt werden.

Client-ID und Geheimnis gehören nur in Home Assistants „Anwendungsanmeldedaten", nie in Dateien oder Chats.

### 2. Integration hinzufügen und anmelden

[![Integration in Home Assistant einrichten](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=onedrive_mcp)

1. *Einstellungen → Geräte & Dienste → Integration hinzufügen → „OneDrive MCP"* (oder der Link oben).
2. Beim ersten Mal fragt Home Assistant nach den Anwendungsanmeldedaten: Client-ID (Anwendungs-ID) und geheimen
   Clientschlüssel eintragen. Alternativ vorab unter *Einstellungen → Geräte & Dienste → ⋮ → Anwendungsanmeldedaten*.
3. Weiterleitung zu Microsoft: mit dem persönlichen Konto anmelden und die Berechtigungen bestätigen.
4. Nach der Rückleitung prüft die Integration einmal per Microsoft Graph, ob das OneDrive erreichbar ist.
5. **Erlaubten Home-Assistant-Benutzer wählen:** Nur dessen Zugriffstokens dürfen den MCP-Endpunkt nutzen.
   Danach wird der Eintrag „OneDrive MCP (<Name>)" angelegt.
6. Unter *Konfigurieren* die gewünschten Tools einschalten – standardmäßig sind nur die Lese-Tools aktiv (siehe
   [Optionen](#optionen)).

Access- und Refresh-Token speichert Home Assistant im Eintrag; das Access-Token wird automatisch erneuert. Lehnt
Microsoft die Erneuerung ab (Zugriff widerrufen, Refresh-Token abgelaufen), fordert Home Assistant zur erneuten
Anmeldung auf – mit demselben Microsoft-Konto.

> **Update von 0.0.2:** Einträge aus 0.0.2 haben keinen erlaubten Benutzer und starten nicht mehr. Eintrag löschen
> und die Integration neu hinzufügen.

## Verbindung mit Claude

Endpunkt: `https://<externe HA-URL>/api/onedrive_mcp/<entry_id>/mcp`. Die genaue URL und den fertigen Befehl zeigt
*Einstellungen → Geräte & Dienste → OneDrive MCP → Konfigurieren*.

- **claude.ai:** Benutzerdefinierten Connector mit dieser URL anlegen und sich als erlaubter Home-Assistant-Benutzer
  anmelden.
- **Claude Code:** Als erlaubter Benutzer ein langlebiges Zugriffstoken erstellen (Profil → Sicherheit), dann:

  ```bash
  claude mcp add --transport http onedrive <URL> --header "Authorization: Bearer <TOKEN>"
  ```

Andere Benutzer erhalten 403, fehlende oder ungültige Tokens 401 (echte Fehlversuche zählen für die IP-Sperre von
Home Assistant). Neu eingeschaltete Tools sieht Claude erst nach neuem Verbinden des Connectors in einer neuen
Unterhaltung.

## Tools

| Tool                     | Stufe   | Zweck                                    | Standard |
|--------------------------|---------|------------------------------------------|----------|
| `onedrive_list`          | Lesen   | Ordnerinhalt auflisten                   | an       |
| `onedrive_search`        | Lesen   | Dateien und Ordner suchen                | an       |
| `onedrive_download`      | Lesen   | Datei lesen (Text, Bild, PDF-Text)       | an       |
| `onedrive_get_audit_log` | Lesen   | Audit-Log abrufen                        | an       |
| `onedrive_create_folder` | Ändern  | Ordner anlegen                           | aus      |
| `onedrive_write_file`    | Ändern  | Textdatei schreiben (selbst verfasst)    | aus      |
| `onedrive_move`          | Ändern  | Datei/Ordner verschieben                 | aus      |
| `onedrive_rename`        | Ändern  | Datei/Ordner umbenennen                  | aus      |
| `onedrive_delete`        | Löschen | Datei/Ordner in den Papierkorb legen     | aus      |
| `onedrive_restore`       | Ändern  | Datei/Ordner aus dem Papierkorb zurück   | aus      |
| `onedrive_upload_local_file` | Ändern | Vorhandene Datei hochladen (Direkt-Upload) | aus |

Pfade beginnen immer an der OneDrive-Wurzel (`/`), z. B. `/Dokumente/Rechnungen/2026`. Groß-/Kleinschreibung spielt
für OneDrive keine Rolle.

### Lesen

- `onedrive_list(path="/", limit=100)` – Name, Typ (`folder`/`file`/`other`), Größe, Änderungsdatum, ID; bei Ordnern
  die Zahl der Einträge. `truncated: true` heißt, es gibt mehr (bis 1000 mit `limit`).
  *Beispiel:* „Was liegt in /Dokumente/Rechnungen?" → `{"path": "/Dokumente/Rechnungen"}`
- `onedrive_search(query, path?, limit=100)` – Suche im ganzen OneDrive oder, mit `path`, in diesem Ordner samt
  Unterordnern; findet Namen und bei vielen Dateitypen auch Inhalte.
  *Beispiel:* „Such Rechnungen von 2026 unter /Dokumente" → `{"query": "Rechnung 2026", "path": "/Dokumente"}`
- `onedrive_download(path, offset=0)`:

  | Art | Rückgabe | Standardlimit |
  |-----|----------|---------------|
  | Text (txt, md, csv, json, …) | Text, in Abschnitten von 200 000 Zeichen (`offset`/`next_offset`) | 1 MB |
  | Bild (PNG, JPEG, GIF, WebP) | Bild | 10 MB |
  | PDF | extrahierter Text, wie Text in Abschnitten | 10 MB |
  | alles andere (z. B. Word, Excel) oder zu groß | nur Metadaten, Grund (`reason`) und OneDrive-Weblink | – |

  *Beispiel:* „Lies /Notizen/Einkauf.txt" → `{"path": "/Notizen/Einkauf.txt"}`
- `onedrive_get_audit_log(limit=50)` – die neuesten Einträge zuerst (bis 500), dazu `deleted_today` (heute in den
  Papierkorb gelegte Elemente) und `max_delete_per_day` (Tageslimit, `null` = ohne).

### Ändern und Löschen – zwei Schritte mit Bestätigungscode

Der erste Aufruf ändert nichts, sondern liefert eine **Vorschau** und einen `confirm_token`. Claude soll dir die
Vorschau zeigen und fragen; erst dann ruft es mit denselben Angaben und dem Code erneut auf. Der Code gilt nur für
genau diese Aktion, nur einmal und nur kurze Zeit (Standard 5 Minuten) und verfällt bei einem Neustart von Home
Assistant. Hat sich zwischen Vorschau und Bestätigung etwas geändert, wird nichts ausgeführt.

```text
Du:      Leg den Ordner /Projekte/2027 an.
Claude:  onedrive_create_folder {"path": "/Projekte/2027"}
         → Vorschau: legt /Projekte/2027 an (fehlende Zwischenordner werden aufgezählt), confirm_token "eyJ…"
Claude:  Soll ich den Ordner /Projekte/2027 anlegen?
Du:      Ja.
Claude:  onedrive_create_folder {"path": "/Projekte/2027", "confirm_token": "eyJ…"}
         → angelegt
```

- `onedrive_create_folder(path)` – Ordner anlegen, fehlende Zwischenordner ebenfalls (abschaltbar).
- `onedrive_write_file(path, text | base64, overwrite=false)` – Datei schreiben, vor allem Text, den Claude selbst
  verfasst (Notizen, Markdown, CSV); bis 10 MB (einstellbar bis 50 MB), über 4 MB in Teilstücken. Eine vorhandene
  Datei wird nur mit `overwrite=true` ersetzt; die alte Fassung bleibt im Versionsverlauf von OneDrive. Dateien, die
  der [Direkt-Upload](#direkt-upload-fotos-scans-dokumente) annimmt, lehnt es als Base64 ab (`use_direct_upload`),
  solange dieser eingeschaltet ist – außer zum Ersetzen (`overwrite=true`), das kann nur dieses Tool. Base64 bleibt für
  andere Formate (z. B. ZIP).
  *Beispiel:* `{"path": "/Notizen/Idee.md", "text": "# Idee\n…"}`
- `onedrive_move(path, destination)` – in einen vorhandenen Ordner verschieben, der Name bleibt.
  *Beispiel:* `{"path": "/Downloads/Rechnung.pdf", "destination": "/Dokumente/Rechnungen"}`
- `onedrive_rename(path, new_name)` – im selben Ordner umbenennen.
  *Beispiel:* `{"path": "/Scan.pdf", "new_name": "Rechnung 2026-11.pdf"}`
- `onedrive_delete(path)` – Datei oder Ordner samt Inhalt **in den Papierkorb** legen; endgültiges Löschen gibt es
  nicht. Die Vorschau nennt bei Ordnern die Zahl der Dateien und Ordner über alle Ebenen, die Gesamtgröße und die
  ersten 20 Namen. Die OneDrive-Wurzel und Microsofts Spezialordner (Dokumente, Bilder, Eigene Aufnahmen, …) selbst
  sind gesperrt; Dateien darin lassen sich löschen.
- `onedrive_restore(item_id, destination?, new_name?)` – Datei oder Ordner **aus dem Papierkorb wiederherstellen**.
  Elemente im Papierkorb haben keinen Pfad; die `item_id` steht im Audit-Log beim Eintrag von `onedrive_delete`.
  Microsoft stellt immer **im ursprünglichen Ordner unter dem ursprünglichen Namen** wieder her; mit `destination`
  bzw. `new_name` verschiebt bzw. benennt die Integration das Element danach um. Ersetzt oder umbenannt wird nie
  etwas anderes: Ist der ursprüngliche Name im ursprünglichen Ordner (oder das Endziel) vergeben, gibt es den
  ursprünglichen Ordner nicht mehr (z. B. weil er selbst im Papierkorb liegt) oder wurde er seitdem verschoben, kommt
  vorab ein Fehler mit Hinweis. Wiederherstellen lassen sich nur Elemente, die mit `onedrive_delete` ab Version 0.6.3
  gelöscht wurden (das Audit-Log merkt sich dafür den ursprünglichen Ordner); alles andere im OneDrive-Web. Die
  Vorschau nennt ursprünglichen Pfad, Löschzeit, Anzahl, wo OneDrive wiederherstellt (`restored_at`) und das Endziel
  (`to`). Der Tageszähler fürs Löschen bleibt unverändert. Laut Microsoft gibt es das nur bei OneDrive Personal.
  *Beispiel:* „Stell den gestern gelöschten Ordner /Projekte/Alt wieder her" → Claude sucht im Audit-Log die
  `item_id` → `{"item_id": "ED94…!s96f4…"}`

### Direkt-Upload (Fotos, Scans, Dokumente)

In der Arbeitsumgebung von claude.ai (dort, wo Claude Dateien wie Fotos bearbeitet) werden größere Base64-Inhalte
unbemerkt abgeschnitten; `onedrive_write_file` taugt dort nur für kleine Dateien. Der Direkt-Upload schickt die Datei
stattdessen per HTTPS aus der Arbeitsumgebung an Home Assistant und von dort sofort zu OneDrive – nie als Text durch
den Chat.

1. `onedrive_upload_local_file(destination)` – Zielordner angeben; nach Vorschau und Bestätigung (wie oben) liefert
   das Tool eine Upload-Adresse und ein **Einmal-Token** (Standard 2 Minuten gültig).
2. Claude schickt die Datei aus der Arbeitsumgebung an diese Adresse:

   ```bash
   curl -sS -X POST --data-binary @foto.jpg -H 'X-Upload-Token: <Token>' -H 'X-Upload-Filename: Beleg.jpg' \
     'https://<externe HA-URL>/api/onedrive_mcp/<entry_id>/upload'
   ```

   Die Antwort nennt den Pfad, unter dem die Datei liegt (`path`). Den Dateinamen mit Umlauten prozentkodiert
   schicken (`Beleg%20M%C3%BCller.jpg`).

Regeln:
- Erlaubte Dateiarten (seit 1.3.0, im Konfigurationsdialog je Gruppe abschaltbar), an den Bytes geprüft; die Endung
  muss zum Inhalt passen:
  - **Bilder:** JPEG, PNG, GIF, WebP, HEIC, TIFF, BMP
  - **PDF**
  - **Office ohne Makros:** DOCX, XLSX, PPTX
  - **OpenDocument ohne Makros:** ODT, ODS, ODP
  - **Textdateien:** TXT, MD, CSV, TSV, JSON (UTF-8 oder Windows-1252, z. B. CSV aus Excel)
  - **Audio und Video:** MP3, M4A, MP4, MOV – standardmäßig **aus**
- **Nie angenommen:** Programme und Skripte, Office-Dateien mit Makros oder ActiveX (Fehler `macros_not_allowed`), die
  alten Formate DOC, XLS und PPT, HTML, SVG und Archive.
- Bis 20 MB (einstellbar bis 50 MB).
- In **jeden vorhandenen Ordner** (seit 1.2.0); welcher, zeigt die Vorschau, freigegeben wird er mit dem
  Bestätigungscode.
- Gibt es den Namen schon, vergibt OneDrive einen freien (z. B. `Beleg 1.jpg`); **überschrieben wird nie**.
- Die Datei bleibt nur im Arbeitsspeicher von Home Assistant, nichts landet auf der Platte.
- Das Token gilt einmal. Solange keins offen ist, ist der Endpunkt aus: Die Adresse antwortet wie ein nicht
  vorhandener Pfad. Ist eins offen, zählen Anfragen mit falschem oder fehlendem Token für die IP-Sperre von Home
  Assistant.
- Der Binärsensor **„Upload-Endpunkt aktiv“** (Diagnose) zeigt den Zustand: an, solange ein Token offen ist, mit „Aktiv
  bis“; aus, sobald es benutzt wird, abläuft oder das Tool ausgeschaltet wird.

Voraussetzung: Home Assistant ist von außen erreichbar (externe URL oder Nabu Casa), und die Arbeitsumgebung darf
diese Adresse aufrufen (in claude.ai unter *Einstellungen → Capabilities* die Domain freigeben; in Claude Code im Web
den Host in die erlaubten Hosts der Umgebung aufnehmen).

## Optionen

*Einstellungen → Geräte & Dienste → OneDrive MCP → Konfigurieren* zeigt die Verbindungsdaten und bietet (alles wirkt
sofort, ohne Neuladen):

| Option | Bereich | Standard |
|--------|---------|----------|
| Erlaubter Benutzer | ein HA-Benutzer; Tokens des bisherigen werden ab dann abgewiesen, der Wechsel steht im Audit-Log | bei der Einrichtung gewählt |
| Eingeschaltete Tools | jedes Tool einzeln | nur die Lese-Tools |
| Audit-Log aufbewahren (Tage) | 1–365 | 90 |
| Maximale Größe von Textdateien | 1–50 MB | 1 MB |
| Maximale Größe von Bildern und PDFs | 1–50 MB | 10 MB |
| Maximale Upload-Größe | 1–50 MB | 10 MB |
| Fehlende Zwischenordner anlegen | an/aus | an |
| Bestätigungscode gültig für | 1–30 Minuten | 5 |
| Tools ohne Bestätigungscode | nur ändernde und löschende Tools | keines |
| Tageslimit fürs Löschen (Elemente) | 0–100 000 je Kalendertag; ein Ordner zählt mit seinem Inhalt; 0 = ohne Limit | 0 |
| Direkt-Upload: Token gültig für | 1–30 Minuten | 2 |
| Direkt-Upload: maximale Dateigröße | 1–50 MB | 20 MB |
| Direkt-Upload: erlaubte Dateiarten | Bilder, PDF, Office, OpenDocument, Text, Audio/Video | alle außer Audio/Video |

## Sicherheit und Risiken

**Was die Integration schützt:**

- Zwei getrennte Anmeldungen: Claude ↔ Home Assistant (Zugriffstoken eines einzigen erlaubten Benutzers) und
  Home Assistant ↔ Microsoft (OAuth2 mit deiner eigenen Azure-App). Details: [`SPEC.md`](SPEC.md) Abschnitt 4.
- Zugangsdaten liegen nur in Home Assistant, nie im Code oder Repository.
- Jedes Tool ist einzeln schaltbar; ändernde und löschende Tools sind standardmäßig aus.
- Ändern, Löschen und Wiederherstellen nur mit Vorschau und Bestätigungscode (je Tool abschaltbar); Löschen nur in
  den Papierkorb.
- Audit-Log jedes Aufrufs (Zeit, Tool, Pfad, Ergebnis, Benutzer, Fehlercode; bei Löschen und Wiederherstellen die Element-ID) – nie
  Dateiinhalte oder Suchbegriffe.
- Dateiinhalte werden über eine von Microsoft signierte Adresse geladen bzw. hochgeladen, ohne das Graph-Token
  weiterzugeben, und nie über das eingestellte Limit hinaus. Größere Anfragen als Home Assistants Standard (16 MB)
  nimmt der Endpunkt nur vom erlaubten Benutzer an.
- Der Upload-Endpunkt des Direkt-Uploads braucht kein Home-Assistant-Token (die Arbeitsumgebung hat keins); ihn
  schützen das Einmal-Token (256 Bit, kurz gültig, nur für einen per Code freigegebenen Zielordner), Typ- und
  Größenprüfung.

**Was du wissen solltest:**

- **Voller Zugriff:** Microsoft erlaubt hier nur „alles oder nichts" (`Files.ReadWrite.All`). Mit eingeschalteten
  Tools kann Claude jede Datei in deinem OneDrive lesen, ändern und in den Papierkorb legen.
- **Der Bestätigungscode ist kein Beweis deiner Zustimmung.** Er erzwingt einen Zwischenschritt, in dem Claude fragen
  soll. Ein fehlgeleitetes Modell könnte die Vorschau trotzdem selbst bestätigen.
- **Fremde Inhalte:** Dateien und Namen in deinem OneDrive können Text enthalten, der wie eine Anweisung aussieht
  (z. B. in einem geteilten Dokument). Die Tools kennzeichnen Inhalte als Daten, eine Garantie ist das nicht.
- **Ohne Tageslimit** kann ein fehlgeleitetes Modell über viele Aufrufe große Teile des OneDrive in den Papierkorb
  legen – umkehrbar, solange der Papierkorb sie behält.
- **Tools ohne Bestätigungscode** führen schon den ersten Aufruf aus.
- **IP-Sperre beim Direkt-Upload:** Die Arbeitsumgebung von claude.ai teilt sich ihre Ausgangsadressen mit anderen.
  Schicken Dritte in der kurzen Zeit, in der ein Token offen ist, Anfragen mit falschem Token an deinen Endpunkt,
  kann Home Assistant genau diese Adresse sperren; dann scheitern auch deine Uploads (Sperre in
  `ip_bans.yaml` aufheben).

**Empfehlungen:** einen eigenen HA-Benutzer ohne Administratorrechte verwenden; nur die Tools einschalten, die du
brauchst; ein Tageslimit fürs Löschen setzen; den Bestätigungscode eingeschaltet lassen; ab und zu ins Audit-Log
schauen; das Zugriffstoken für Claude Code nicht weitergeben.

## Grenzen

- **Suche:** Microsofts Suchindex ist bei persönlichen Konten verzögert und schwankend; neue oder gerade geänderte
  Dateien fehlen manchmal noch. Im Audit-Log zeigt `raw_count`, wie viele Treffer Microsoft geliefert hat – ist er 0,
  liegt es am Index, nicht am Filter der Integration.
- **Papierkorb:** Microsoft leert den Papierkorb nach eigenen Regeln automatisch; danach ist auch
  `onedrive_restore` nicht mehr möglich. Das Audit-Log nennt die Element-ID jedes gelöschten Elements – nach Ablauf
  der Aufbewahrung des Audit-Logs musst du die ID selbst kennen oder im Web wiederherstellen.
- **Wiederherstellen:** Microsoft stellt unabhängig von den Angaben im ursprünglichen Ordner wieder her und benennt bei
  gleichem Namen das **vorhandene** Element um, statt einen Fehler zu melden; die Integration prüft den Namen dort
  deshalb vorher. Wird der
  Name genau zwischen Prüfung und Wiederherstellen belegt, lässt sich das nicht verhindern. Anders als
  dokumentiert meldet Microsoft Elemente im Papierkorb über ihre ID nicht; die Integration stützt sich dann auf den
  Löscheintrag im Audit-Log. Was außerhalb dieser Integration (z. B. im Web) gelöscht wurde oder nicht mehr im
  Audit-Log steht, lässt sich deshalb nur im OneDrive-Web wiederherstellen.
- **Löschvorschau:** Der Inhalt eines Ordners wird bis 1000 Elemente bzw. 200 aufgelistete Unterordner gezählt;
  darüber steht `count_complete: false`, und mit gesetztem Tageslimit wird ein solcher Ordner abgelehnt.
- **Große Uploads** über 4 MB laufen in Teilstücken über eine Upload-Session; mit einem echten OneDrive ist das über
  den Direkt-Upload getestet (7 MB, unverändert angekommen), bei `onedrive_write_file` nur mit nachgestellten Antworten.
- **Direkt-Upload:** Live getestet (1.2.0) über Nabu Casa aus Claude Code im Web: Dateien bis 7 MB kamen Byte für Byte
  unverändert in OneDrive an, der Weg bis Home Assistant ist bis 20 MB getestet (Spike 1.1.0b1); über 20 MB ist nichts
  getestet. Automatisches Umbenennen, Typprüfung, Größenlimit, Einmal-Token und Ablauf verhalten sich wie beschrieben.
  Arbeitsumgebungen mit eingeschränktem Netz brauchen die HA-Adresse auf ihrer Freigabeliste (sonst meldet der Proxy
  `CONNECT tunnel failed, response 403`, Home Assistant wird gar nicht erreicht). Aus 1.3.0 live getestet (kleine
  Dateien): DOCX, XLSX, ODT, Markdown (UTF-8) und CSV (Windows-1252), dazu die Abweisung von Makros, Archiven und
  falschem Inhalt. PPTX, ODS, ODP, TXT, TSV, JSON, TIFF, BMP und Audio/Video sind nur mit nachgestellten Antworten
  getestet.
- **Erkennung der Dateiarten:** Geprüft wird der Aufbau der Datei (Signatur, bei Office/OpenDocument das Verzeichnis im
  ZIP), nicht ihr vollständiger Inhalt; eine beschädigte Datei mit richtigem Aufbau wird angenommen. Makros erkennt die
  Integration an den bekannten Stellen (`vbaProject.bin`, ActiveX, „macroEnabled“, `Basic/`, `Scripts/`).
- **Dateiformate:** Word, Excel und andere Formate liefert `onedrive_download` nur als Metadaten mit Weblink.
- **Ältere Elemente:** Manche ältere OneDrive-Elemente findet Microsoft über den Pfad nicht; die Tools suchen sie
  dann im übergeordneten Ordner und nehmen nur einen eindeutigen Treffer.
- **Drosselung:** Verlangt Microsoft eine Pause (HTTP 429/503), wartet die Integration bis 30 Sekunden und meldet
  sonst einen Fehler mit der Wartezeit.
- **Konten und Entities:** gebaut und getestet für ein Microsoft-Konto; einzige Entity ist der Binärsensor
  „Upload-Endpunkt aktiv“ (seit 1.2.0).

## Architektur und Entwicklung

Architektur, Entscheidungen und Meilensteine: [`SPEC.md`](SPEC.md), [`docs/DECISIONS.md`](docs/DECISIONS.md),
[`CHANGELOG.md`](CHANGELOG.md). Releases: [`docs/RELEASE.md`](docs/RELEASE.md).

Tests (Python 3.14):

```bash
pip install -r requirements_dev.txt
```

```bash
ruff check . && ruff format --check . && mypy custom_components/onedrive_mcp && pytest -q
```

## Lizenz

MIT, siehe [`LICENSE`](LICENSE).
