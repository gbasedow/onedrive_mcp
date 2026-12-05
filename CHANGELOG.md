# Changelog

Alle nennenswerten Änderungen an diesem Projekt werden hier dokumentiert.
Format angelehnt an [Keep a Changelog](https://keepachangelog.com/).

## [Unreleased]

## [1.3.1] - 2026-12-05

Korrektur aus dem Live-Test von 1.3.0 (D53).

### Behoben
- Direkt-Upload: Der Audit-Eintrag zu einer nicht erlaubten Dateiart (`type_not_allowed`) und zu einer angekündigten
  zu großen Datei (`too_large`) nennt jetzt den vollen Pfad mit Dateinamen statt nur den Zielordner. Bei fehlendem
  oder ungültigem Namen (`filename_missing`, `invalid_filename`) bleibt es beim Zielordner.

## [1.3.0] - 2026-12-05

Der Direkt-Upload nimmt fast alle sinnvollen Dateien an, und Claude erkennt leichter, welches Upload-Tool passt (D51,
D52).

**Umbenannt:** `onedrive_upload` heißt jetzt `onedrive_write_file`, `onedrive_request_upload_token` heißt
`onedrive_upload_local_file` (D52). Gespeicherte Schalter („Eingeschaltete Tools“, „Tools ohne Bestätigungscode“)
gelten unter dem neuen Namen weiter. Im MCP-Client (z. B. Claude) erscheinen die neuen Namen nach dem erneuten Verbinden;
dort pro Tool gesetzte Freigaben und Skills oder Prompts, die die alten Namen nennen, müssen angepasst werden.

**Vor dem Benutzen:** Ohne gespeicherte Auswahl nimmt der Direkt-Upload nach dem Update zusätzlich Office-,
OpenDocument- und Textdateien sowie TIFF und BMP an (Audio/Video bleibt aus). Wer das nicht möchte, schaltet die Gruppen
im Konfigurationsdialog ab. `onedrive_write_file` lehnt Base64 für solche Dateien ab, solange der Direkt-Upload
eingeschaltet ist.

### Neu
- Direkt-Upload für Office ohne Makros (DOCX, XLSX, PPTX), OpenDocument ohne Makros (ODT, ODS, ODP), Textdateien (TXT,
  MD, CSV, TSV, JSON; UTF-8 oder Windows-1252), TIFF und BMP sowie – standardmäßig aus – Audio/Video (MP3, M4A, MP4,
  MOV). Geprüft an den Bytes; Office/OpenDocument mit Makros oder ActiveX werden mit `macros_not_allowed` abgelehnt.
- Konfigurationsdialog: „Direkt-Upload: erlaubte Dateiarten“ (Gruppen einzeln abschaltbar).
- Server-Anweisungen: Sind beide Upload-Tools eingeschaltet, sagen sie, wann welches gilt.

### Geändert
- Titel und Beschreibungen: `onedrive_upload_local_file` heißt „Upload a local file to OneDrive“ und ist erste Wahl
  für vorhandene Dateien; `onedrive_write_file` heißt „Write a text file to OneDrive“ und ist für selbst verfasste Texte
  und zum Ersetzen da.
- `onedrive_write_file` lehnt Base64 für Dateien ab, die der Direkt-Upload annimmt (`use_direct_upload`), außer beim
  Ersetzen (`overwrite=true`); Base64 bleibt für andere Formate.
- Vorschau und Antwort von `onedrive_upload_local_file` nennen die erlaubten Dateiendungen (`allowed_extensions`
  statt `allowed_types`).

## [1.2.1] - 2026-12-05

Korrekturen aus dem Live-Test von 1.2.0 (D50).

### Geändert
- Fehlermeldungen der Tools nennen am Ende den Fehlercode, z. B. `Not found in OneDrive (code: not_found)` – derselbe
  Code wie im Audit-Log.

### Behoben
- `onedrive_request_upload_token`: Der Audit-Eintrag zu einem nicht gefundenen Ordner (`not_found`) und zu einem
  ungültigen Bestätigungscode nennt jetzt den angefragten Ordner statt `path: null`.

## [1.2.0] - 2026-12-04

Direkt-Upload in jeden Ordner, und ein Sensor zeigt, wann der Upload-Endpunkt an ist.

**Vor dem Benutzen:** Die Option „Direkt-Upload: erlaubte Basisordner“ aus 1.1.0 gibt es nicht mehr. Eingetragene
Ordner werden nicht mehr beachtet und beim nächsten Speichern der Optionen entfernt. Das Tool bleibt standardmäßig aus.

### Geändert
- `onedrive_request_upload_token` gibt ein Token für jeden vorhandenen Ordner aus, auch für `/` (D49). Den Ordner
  zeigt wie bisher die Vorschau, freigegeben wird er mit dem Bestätigungscode.

### Neu
- Binärsensor „Upload-Endpunkt aktiv“ (Diagnose, je Eintrag), D49: an, solange ein Upload-Token offen ist, mit den
  Attributen „Offene Tokens“ und „Aktiv bis“. Er schaltet aus, sobald das Token benutzt wird, abläuft oder das Tool
  ausgeschaltet wird – auch ohne weitere Anfrage. Kein Token und kein Zielordner in den Attributen.
- Der Konfigurationsdialog erklärt beim Feld zur Token-Gültigkeit, dass der Endpunkt ohne offenes Token aus ist.

## [1.1.0] - 2026-12-04

Direkt-Upload (M8): Fotos, Scans und PDFs gehen aus Claudes Arbeitsumgebung direkt nach OneDrive, ohne als Text durch
den Chat zu laufen.

**Vor dem Benutzen:** Das neue Tool ist standardmäßig aus und gibt erst ein Token aus, wenn im Konfigurationsdialog
mindestens ein Basisordner eingetragen ist. Home Assistant muss von außen erreichbar sein (externe URL oder Nabu Casa),
und die Arbeitsumgebung von claude.ai muss die Domain aufrufen dürfen. Den Connector in Claude nach dem Einschalten neu
verbinden.

### Neu
- Tool `onedrive_request_upload_token(destination)` (ORGANIZE, D46, D48): Vorschau und Bestätigungscode, dann Upload-
  Adresse, Einmal-Token und `curl`-Beispiel. Nur für vorhandene Ordner in den Basisordnern.
- Upload-Endpunkt `/api/onedrive_mcp/<entry_id>/upload`: nimmt die rohen Bytes per `POST` mit den Headern
  `X-Upload-Token` und `X-Upload-Filename` (prozentkodiertes UTF-8) an. Nur JPEG, PNG, WebP, GIF, HEIC und PDF, an den
  Bytes geprüft, Endung passend zum Inhalt. Vorhandene Namen bekommen von OneDrive eine freie Variante, nichts wird
  überschrieben. Bis 4 MB einfacher Upload, darüber Upload-Session. Die Datei bleibt nur im Arbeitsspeicher.
- Ohne offenes Token antwortet der Endpunkt wie ein unbekannter Pfad (404). Mit offenem Token zählen falsche oder
  fehlende Tokens für die IP-Sperre von Home Assistant.
- Optionen: erlaubte Basisordner (Liste, Standard leer), Gültigkeit des Tokens (1–30 Minuten, Standard 2), maximale
  Dateigröße (1–50 MB, Standard 20).
- Audit-Log: Einträge des Endpunkts (`upload_endpoint`) mit Dateigröße, Umbenennung durch OneDrive und abgewiesenen
  Versuchen (ohne Token und Inhalt).

### Entfernt
- Probe-Endpunkt aus 1.1.0b1 (`upload_probe`).

### Dokumentation
- Spike-Ergebnis (D47, OFFENE-PUNKTE 11 geklärt), Umsetzung (D48), README-Abschnitt „Direkt-Upload“.

## [1.1.0b1] - 2026-12-04

Vorabversion für M8 (Direkt-Upload): nur ein Test-Endpunkt (Spike), noch kein neuer Upload-Weg. Kein Release nötig –
nur installieren, wenn der Spike aus der Arbeitsumgebung von claude.ai getestet werden soll.

### Neu
- Probe-Endpunkt `/api/onedrive_mcp/<entry_id>/upload_probe` (D47): `GET` antwortet `ok`, `POST` liest den Body
  (höchstens 25 MiB) und antwortet nur mit Bytezahl und SHA-256. Es wird nichts gespeichert und nichts zu OneDrive
  hochgeladen. Ohne Anmeldung erreichbar, aber nur für einen geladenen Eintrag (sonst 404). Klärt, ob Nabu Casa und die
  Arbeitsumgebung Dateien an einen eigenen Pfad der Integration durchreichen, bis zu welcher Größe und ob sie unversehrt
  ankommen (OFFENE-PUNKTE 11). Entfällt mit dem eigentlichen Upload-Endpunkt in 1.1.0.

### Dokumentation
- Entscheidungen zum Direkt-Upload aus der Abstimmung (D46); Konzept in `docs/KONZEPT-DIREKT-UPLOAD.md`.

## [1.0.0] - 2026-12-02

Erstes Release. Home-Assistant-Integration mit eigenem MCP-Server, über die Claude dein persönliches Microsoft
OneDrive liest und verwaltet.

**Vor dem Benutzen:**
- Ab Home Assistant 2026.11 über den Marketplace installieren, bei 2026.10 über HACS. Einrichten mit eigener
  Azure-App (siehe README).
- Ändernde und löschende Tools sind standardmäßig aus. Im Konfigurationsdialog einschalten und den Connector in Claude
  danach neu verbinden.
- `onedrive_restore` stellt nur Elemente wieder her, die mit `onedrive_delete` ab Version 0.6.3 gelöscht wurden. Alles
  andere stellst du im OneDrive-Web wieder her.

### Umfang
- Lesen: `onedrive_list`, `onedrive_search`, `onedrive_download` (Text, Bilder, PDF-Text) und
  `onedrive_get_audit_log`.
- Ändern: `onedrive_create_folder`, `onedrive_upload`, `onedrive_move`, `onedrive_rename` und `onedrive_restore`.
  Jedes Tool zeigt erst eine Vorschau und verlangt einen Bestätigungscode.
- Löschen: `onedrive_delete`, nur in den Papierkorb, mit optionalem Tageslimit.
- Jedes Tool lässt sich einzeln schalten. Für einzelne Tools kann der Bestätigungscode abgeschaltet werden. Jeder
  Aufruf steht ohne Dateiinhalte im Audit-Log.

### Geändert seit 0.6.3
- Nur Version und Dokumentation. Der Live-Test von `onedrive_restore` mit 0.6.3 verlief wie erwartet; die
  Beobachtungen stehen in `docs/OFFENE-PUNKTE.md` (Punkt 9).
- CI: Die HACS-Prüfung läuft ohne `ignore: brands`; das lokale Icon wird anerkannt (OFFENE-PUNKTE 10).

## [0.6.3] - 2026-12-02

Dritte Korrektur nach dem Live-Test von `onedrive_restore`. Kein Release – das erste (1.0.0) folgt nach dem Live-Test.

**Vor dem Benutzen:** Elemente, die vor dieser Version gelöscht wurden, kann `onedrive_restore` nicht mehr
wiederherstellen (Fehler `original_folder_unknown`) – dafür das OneDrive-Web benutzen.

### Behoben
- `onedrive_restore` konnte ein Element an einen anderen Ort legen als gemeldet und dabei ein **anderes** Element
  umbenennen: Microsoft Graph ignoriert beim Wiederherstellen Zielordner und Namen ganz und stellt immer im
  ursprünglichen Ordner unter dem ursprünglichen Namen wieder her; ist der Name dort vergeben, benennt Graph das
  vorhandene Element um (im Live-Test `k.txt` → `k(1).txt`). Jetzt prüft das Tool den Namen im ursprünglichen Ordner –
  gefunden über dessen ID – und stellt nur wieder her, wenn er frei ist; `destination` und `new_name` werden danach als
  Verschieben bzw. Umbenennen ausgeführt (Ziel vorher geprüft). Antwort und Audit-Log nennen den Ort, den Graph meldet
  (D45).

### Geändert
- `onedrive_delete` speichert im Audit-Log zusätzlich die ID des Elternordners (`parent_id`), die `onedrive_restore`
  dafür braucht.
- `onedrive_restore` lehnt ab, wenn der ursprüngliche Ordner unbekannt ist (`original_folder_unknown`), fehlt oder
  selbst im Papierkorb liegt (`original_folder_missing`) oder seit dem Löschen verschoben/umbenannt wurde
  (`original_folder_moved`) – `destination` hilft dann nicht, weil Graph nur dorthin wiederherstellt.
- Vorschau: neues Feld `restored_at` (wo OneDrive wiederherstellt); `to` ist das Endziel.

## [0.6.2] - 2026-12-02

Zweite Korrektur nach dem Live-Test von `onedrive_restore`. Kein Release – das erste (1.0.0) folgt nach dem Live-Test.

### Behoben
- `onedrive_restore` mit `new_name` konnte ein **anderes** Element umbenennen: Microsoft Graph ignoriert den neuen Namen
  beim Wiederherstellen, stellt unter dem ursprünglichen Namen wieder her und benennt bei gleichem Namen das schon
  vorhandene Element um (im Live-Test wurde so ein Ordner `M6-Test` zu `M6-Test(1)`). Jetzt muss der ursprüngliche
  Name am Ziel immer frei sein, sonst gibt es vorab `conflict` mit dem Hinweis auf `destination`; `new_name` wird nach
  dem Wiederherstellen als Umbenennung ausgeführt, nachdem auch dieser Name geprüft wurde. Scheitert das Umbenennen,
  nennt die Meldung den tatsächlichen Pfad (D44).
- Audit-Log: `target` von `onedrive_restore` ist der tatsächliche Pfad nach dem Wiederherstellen, nicht der geplante.

### Geändert
- Fehlertext bei vergebenem Namen: „… already exists; give destination“ (statt „give new_name or destination“).

## [0.6.1] - 2026-12-02

Korrektur nach dem Live-Test von `onedrive_restore`. Kein Release – das erste (1.0.0) folgt nach dem erneuten Live-Test.

### Behoben
- `onedrive_restore` meldete für jedes Element im Papierkorb `not_found`: Microsoft Graph liefert Elemente im
  Papierkorb über die ID nicht, auch nicht mit `includeDeletedItems=true` (beobachtet bei IDs der Form `…!s…`, auch
  direkt nach dem Löschen) – anders als in Microsofts Doku beschrieben. Jetzt stützen sich Vorschau, Ziel und
  Konfliktprüfung in diesem Fall auf den Löscheintrag im Audit-Log; ob das Element noch im Papierkorb liegt, zeigt
  erst das Wiederherstellen selbst (sonst `not_found`). Ohne Löscheintrag gibt es weiter `not_found`, jetzt mit dem
  Hinweis, solche Elemente im OneDrive-Web wiederherzustellen (D43).
- Audit-Log: Fehler von `onedrive_restore` nennen den ursprünglichen Pfad aus dem Löscheintrag auch dann, wenn Graph
  schon bei der ersten Abfrage scheitert.

### Geändert
- Vorschau von `onedrive_restore`: neues Feld `item_from` (`graph` = Microsoft hat das Element im Papierkorb gemeldet,
  `audit_log` = nur der Löscheintrag; dann sind `type` und `size` `null`). Der Bestätigungscode ist zusätzlich an die
  Zeit des Löscheintrags gebunden.

## [0.6.0] - 2026-12-01

M7: Wiederherstellen aus dem Papierkorb. Kein Release – das erste (1.0.0) folgt nach dem Live-Test von
`onedrive_restore`.

**Vor dem Benutzen:** `onedrive_restore` ist standardmäßig aus. Im Konfigurationsdialog einschalten, danach den
Connector in Claude neu verbinden (neue Tools sieht Claude erst dann, in einer neuen Unterhaltung).

### Hinzugefügt
- `onedrive_restore(item_id, destination?, new_name?)` (Stufe „Ändern", standardmäßig aus, mit Vorschau und
  Bestätigungscode): stellt eine Datei oder einen Ordner aus dem OneDrive-Papierkorb wieder her – über die Element-ID
  aus dem Audit-Log, in den ursprünglichen Ordner (aus dem Audit-Log, sonst von Microsoft), in einen anderen
  vorhandenen Ordner oder unter anderem Namen. Nie ersetzen, nie automatisch umbenennen: Bei vergebenem Namen oder
  fehlendem Ursprungsordner gibt es vorab einen Fehler mit Hinweis (D38–D41).
- Der Bestätigungscode von `onedrive_restore` gilt nur für denselben Stand (Element-ID, eTag, Zielordner, Name).
- Audit-Log: `onedrive_restore` nennt `item_id`, ursprünglichen Pfad (`path`, falls bekannt), Ziel (`target`) und
  Anzahl (`count`, aus dem Löscheintrag). Der Tageszähler fürs Löschen bleibt unverändert.
- Icon (`brand/icon.png`, `icon@2x.png`): Datei mit Wolke im Blau von OneDrive, ohne Microsoft-Logo (D42).

### Geändert
- Intern: Hilfsfunktionen für Namen und Pfade (`single_name`, `parent_path`, `join_path`, `exists_at`) liegen in
  `mcp/tools/common.py` statt privat in `organize.py`. Zusätzliche Audit-Fakten eines Zwei-Schritt-Aufrufs werden
  erst im Fehlerfall gelesen, sodass ein Tool sie während der Planung ergänzen kann. Kein geändertes Verhalten.

## [0.5.0] - 2026-12-01

M6: Vorbereitung der Veröffentlichung. Kein Release – das erste Release folgt nach M7 (`onedrive_restore`).

### Hinzugefügt
- Audit-Log: Fehler `daily_delete_limit` nennen die Zahl der Elemente (`count`), die gelöscht worden wären; Fehler von
  `onedrive_move` und `onedrive_rename` nennen das beabsichtigte Ziel (`target`) wie Vorschau und Ausführung (D37).
- `manifest.json`: Kategorie `productivity_information.documents_photos` für Marketplace und Katalog (D34).
- CI: Der Test-Job prüft, dass `hacs.json` keine höhere HA-Version verlangt als die getestete; `validate.yml` läuft
  zusätzlich nachts und prüft, dass `pyproject.toml` und `manifest.json` dieselbe Version tragen (D34).
- `docs/RELEASE.md`: Anleitung für Releases von Hand (D35).

### Geändert
- `hacs.json`: Mindestversion Home Assistant 2026.10.4 statt 2026.11.0 – die Version, mit der getestet wird (D34).
  Wirkt laut Marketplace-Doku erst, sobald es Releases gibt.
- Beschreibung von `onedrive_get_audit_log` nennt die Felder `deleted_today` und `max_delete_per_day`.
- Intern: Der Zwei-Schritt-Ablauf mit Bestätigungscode liegt in `mcp/tools/two_step.py` statt in `organize.py`;
  `delete.py` importiert keine privaten Namen mehr. Kein geändertes Verhalten (D37).
- README überarbeitet: Installation über den Marketplace (ab HA 2026.11) bzw. HACS (2026.10), Einrichtung,
  Tools mit Beispielen, Optionen, Sicherheit und Risiken, Grenzen.

## [0.4.0] - 2026-12-01

M5: Löschen in den Papierkorb.

### Hinzugefügt
- `onedrive_delete(path)` (Stufe „Löschen“, standardmäßig aus): legt eine Datei oder einen Ordner samt Inhalt in den
  OneDrive-Papierkorb, mit Vorschau und Bestätigungscode; kein endgültiges Löschen (D30).
- Vorschau bei Ordnern: Zahl der Dateien und Ordner über alle Ebenen (bis 1000 Elemente bzw. 200 aufgelistete
  Ordner), Gesamtgröße, die ersten 20 Namen (D31).
- Gesperrt: OneDrive-Wurzel und Microsofts Spezialordner selbst (Dokumente, Bilder, Eigene Aufnahmen, Apps …) (D30).
- Schutz vor Änderungen nach der Vorschau: Der Code gilt nur für denselben Stand (Element-ID, eTag, Zählung); beim
  Löschen prüft Graph den eTag (`If-Match`) (D31).
- Konfigurationsdialog: Tageslimit fürs Löschen (Elemente je Kalendertag, ein Ordner zählt mit seinem Inhalt;
  0 = ohne Limit, Standard) (D32).
- Audit-Log: Element-ID gelöschter Elemente (`item_id`); `onedrive_get_audit_log` nennt heute gelöschte Elemente und
  das Tageslimit (D33).

### Geändert
- Bestätigungscodes können zusätzlich an den Stand der Vorschau gebunden werden; weicht er bei der Bestätigung ab,
  meldet das Tool `changed_since_preview` (bisher nur von `onedrive_delete` genutzt, D31).

## [0.3.1] - 2026-12-01

Korrekturen nach dem Live-Test der ändernden Tools (Testkonto).

### Behoben
- `onedrive_move`: Die Prüfung „nicht in sich selbst“ unterschied Groß-/Kleinschreibung. Mit anders geschriebenem Ziel
  (`/Ebene 1` → `/ebene 1/Ebene Ä`) gab es eine Vorschau samt Code für einen unmöglichen Zug. Jetzt wird verglichen wie
  OneDrive vergleicht (Groß-/Kleinschreibung, Unicode-Form, Leerzeichen-Arten) und vor der Vorschau zusätzlich mit den
  echten Pfaden und IDs aus Graph; dasselbe für „ist schon im Zielordner“ (D26a).
- Ein bereits benutzter, abgelaufener oder falscher Bestätigungscode wird jetzt immer als `confirm_token_invalid`
  gemeldet. Vorher kam z. B. „Not found“, wenn die Quelle schon verschoben war, weil der Plan vor dem Code geprüft
  wurde. Der Code wird jetzt vor dem Plan geprüft und erst unmittelbar vor der Ausführung verbraucht (D27a).

### Hinzugefügt
- Audit-Log: `replaced: true`, wenn ein Upload eine vorhandene Datei ersetzt (Vorschau und Ausführung); bei
  `onedrive_search` `raw_count`, die Zahl der von Graph gelieferten Einträge vor dem Ordnerfilter – zur Diagnose des
  Suchindex, ohne Suchbegriff (D28).

### Geändert
- CI: HACS-Prüfung in `validate.yml` eingeschaltet (übersprungen, solange das Repo privat ist; `brands` ignoriert, D29).

## [0.3.0] - 2026-12-01

M4: ändernde Tools mit Bestätigungscode.

### Hinzugefügt
- `onedrive_create_folder`, `onedrive_upload`, `onedrive_move`, `onedrive_rename` (Stufe „Ändern", standardmäßig aus).
- Zwei Schritte mit Bestätigungscode (Vorschau, dann Ausführung); Code an genaue Argumente gebunden, einmalig,
  Gültigkeit einstellbar (D27).
- Upload als Text oder Base64, bis 4 MB einfach, darüber in Teilstücken; Grenze 10 MB, einstellbar bis 50 MB (D23);
  Ersetzen nur mit `overwrite=true` (D24); fehlende Zwischenordner optional (D25).
- Konfigurationsdialog: Upload-Grenze, Zwischenordner, Gültigkeit des Codes, Tools ohne Bestätigungscode.
- Audit-Log: Ziel bei Verschieben/Umbenennen (`target`), Vorschau und Bestätigungsart.

### Geändert
- Zeitlimit je Tool-Aufruf 300 s (große Uploads).
- Der Endpunkt nimmt vom erlaubten Benutzer Anfragen bis zur Base64-Größe der Upload-Grenze an.

## [0.2.2] - 2026-12-01

Korrekturen nach dem Test mit einem echten OneDrive (Testkonto).

### Behoben
- `onedrive_search`: Pfade der Treffer kamen prozentkodiert zurück (`/Test%20MCP/…`), und die Suche mit `path`
  fand dadurch nichts – der Ordnerfilter verglich den kodierten Pfad. Graph liefert `parentReference.path`
  prozentkodiert; er wird jetzt dekodiert (D19a).
- `onedrive_download`: Eine in der Liste sichtbare Datei („Erste Schritte mit OneDrive.pdf") war über ihren Pfad nicht
  auffindbar (Graph 404 schon bei den Metadaten). Neu: Bei 404 sucht das Tool den Namen im übergeordneten Ordner –
  erst exakt, dann ohne Unterschied bei Leerzeichen-Arten, Unicode-Form und Groß-/Kleinschreibung – und nimmt nur
  einen eindeutigen Treffer, über dessen ID (D22). Ausgabe `lookup: matched_in_parent_folder`, im Audit-Log
  `detail: path_fallback`.

## [0.2.1] - 2026-12-01

### Behoben
- `onedrive_download` meldete bei einer vorhandenen Datei „File not found" (Graph: 404 `itemNotFound`, gefunden beim
  ersten Test mit einem echten OneDrive). Der Inhalt wird jetzt über die Element-ID aus den Metadaten geladen
  (`/me/drive/items/{id}/content`) statt ein zweites Mal über den Pfad; nur ohne brauchbare ID über den Pfad (D18a).

### Geändert
- Warnungen des Graph-Clients nennen die Art der Anfrage (z. B. `/me/drive/root:<path>`, `/me/drive/items/<id>/content`),
  ohne Pfad, Element-ID oder Suchbegriff – damit lässt sich eingrenzen, welche Anfrage scheitert.

## [0.2.0] - 2026-12-01

M3: lesender Zugriff vollständig, Konfigurationsdialog.

### Hinzugefügt
- `onedrive_download(path, offset)`: Text, Bilder, PDF-Text; Größenlimits; Download ohne Token-Weitergabe (D18).
- `onedrive_search(query, path, limit)`: ganzes Laufwerk oder ab Ordner (D19).
- `onedrive_get_audit_log(limit)` (D20).
- Konfigurationsdialog: Tool-Schalter, Audit-Aufbewahrung, Größenlimits, Wechsel des erlaubten Benutzers (D21).
- Abhängigkeit `pypdf==7.1.1`.

### Geändert
- Der erlaubte Benutzer wird je Anfrage aus den Entry-Daten gelesen (Wechsel wirkt sofort).
- Planung: Options-Flow schrittweise ab M3 (D17).

## [0.1.0] - 2026-11-30

M2: MCP-Endpunkt und erstes Tool.

### Hinzugefügt
- MCP-Endpunkt `POST /api/onedrive_mcp/<entry_id>/mcp` (JSON-RPC 2.0, Streamable HTTP, zustandslos):
  HA-Bearer-Token, nur der erlaubte Benutzer, Transport-Prüfungen; Logik aus gmx_mail_mcp übernommen.
- Config-Flow-Schritt „Erlaubter Home-Assistant-Benutzer" (D13); Options-Dialog mit Verbindungs-URL und Befehl.
- Tool `onedrive_list(path, limit)` (D15).
- Graph-Client mit Pfadprüfung, Host-Schutz, 401-Token-Erneuerung und Drosselungs-Wiederholung (D16).
- Minimales Audit-Log jedes Tool-Aufrufs (D14).

### Geändert (Breaking)
- Einträge aus 0.0.2 haben keinen erlaubten Benutzer und starten nicht mehr: löschen und neu einrichten (D13).

## [0.0.2] - 2026-11-30

M1 (OAuth2-Spike).

### Hinzugefügt
- `config_flow.py`: Microsoft-Login per OAuth2 (`/consumers/`, Scope `Files.ReadWrite.All offline_access openid`)
  über `config_entry_oauth2_flow`; Prüfung per `GET /me/drive`, Laufwerks-ID als eindeutige Kennung; Reauth-Flow
  (nur mit demselben Konto).
- `application_credentials.py`: Autorisierungsserver und Hinweistext inkl. der zu registrierenden Redirect-URI.
- Setup prüft bzw. erneuert das gespeicherte Token; Fehler führen zu Reauth (abgelehnt) oder Neuversuch (vorübergehend).
- Übersetzungen (de, en), Tests (`pytest`), CI-Workflow `tests.yml` (Ruff, Mypy, Pytest).

### Geändert
- `manifest.json`: `config_flow: true`, Abhängigkeit `application_credentials`.

## [0.0.1] - 2026-11-30
- Repo angelegt, Architektur mit Claude geplant (siehe `docs/DECISIONS.md`)
- Projektgerüst: `manifest.json`, `const.py`, `__init__.py` (Platzhalter, noch nicht funktionsfähig)
- Planungsdokumente: `CLAUDE.md`, `SPEC.md`, `docs/DECISIONS.md`, `docs/OFFENE-PUNKTE.md`, `docs/START-PROMPT.md`
- `hacs.json`, `.gitignore`, `LICENSE` (MIT)
