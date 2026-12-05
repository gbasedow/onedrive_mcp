# Offene Punkte

Fragen, die vor bzw. während der Implementierung in Claude Code zu klären sind.
Format: Frage, Vorschlag, Status.

## 1. Genauer OAuth2-Implementierungsweg
**Frage:** `config_entry_oauth2_flow` + `application_credentials` korrekt verdrahten
(ConfigFlow-Basisklasse, Token-Refresh, Speicherung) – das ist der funktionalste,
aber auch komplexeste Teil.
**Vorschlag:** Erster Meilenstein (M1) ist ein Spike: minimaler Config-Flow, der
nur den OAuth2-Handshake durchführt und das Token speichert, ohne weitere Tools.
Danach erst M2 (HTTP-Endpunkt + erstes read-only Tool).
**Status:** umgesetzt in M1 (0.0.2): `AbstractOAuth2FlowHandler` + `application_credentials`, Token-Refresh über
`OAuth2Session`, Reauth-Flow. Offen bleibt nur der Praxistest mit dem echten Microsoft-Konto.

## 2. Exakte Tool-Namen und -Liste
**Frage:** Wie heißen die einzelnen MCP-Tools (z. B. `onedrive_list`,
`onedrive_upload`, `onedrive_download`, `onedrive_delete`, `onedrive_move`,
`onedrive_rename`, `onedrive_create_folder`, `onedrive_search`,
`onedrive_get_audit_log`)? Welche Parameter genau?
**Vorschlag:** Namensschema `onedrive_<verb>`, analog `gmx_<verb>` bei
gmx_mail_mcp. Feinschliff in Claude Code beim Bau der Tool-Registry.
**Status:** Schema `onedrive_<verb>` bestätigt; `onedrive_list(path, limit)` festgelegt (D15). Parameter der
übrigen Tools werden je Meilenstein abgestimmt.

## 3. Vorgabe für „ohne Bestätigung"-Tools
**Frage:** Welche Tools sollen standardmäßig OHNE Bestätigungscode laufen dürfen?
**Vorschlag:** Analog gmx_mail_mcp: alle Tools verlangen per Default einen
Bestätigungscode bei destruktiven Aktionen (Löschen, Überschreiben); Ausnahmen legt
der Nutzer selbst über die Option fest.
**Status:** umgesetzt in M4 (D27): Voreinstellung leer – alle ändernden Tools verlangen den Code; Ausnahmen je Tool
im Konfigurationsdialog.

## 4. Umgang mit sehr großen Dateien
**Frage:** Microsoft Graph verlangt für Uploads > 4 MB ein Upload-Session-
Verfahren (resumable upload) statt einfachem PUT. Ab welcher Größe wechseln, und
wie werden sehr große Downloads (Streaming vs. komplett laden) behandelt?
**Vorschlag:** Einfacher PUT bis 4 MB, darüber Upload-Session. Downloads: Default-
Limit `DEFAULT_MAX_FILE_MB` (siehe `const.py`) für Inline-Rückgabe an das LLM,
größere Dateien nur als Referenz/Link, kein Laden in den Kontext.
**Status:** Downloads entschieden und umgesetzt (D18): Text 1 MB, Bilder/PDF 10 MB, einstellbar bis 50 MB; darüber
nur Metadaten und Weblink. Uploads entschieden und umgesetzt in M4 (D23): einfacher Upload bis 4 MB, darüber
Upload-Session in Teilstücken; Grenze 10 MB, einstellbar bis 50 MB.

## 5. Mehrere OneDrive-Konten?
**Frage:** Soll die Integration mehrere Microsoft-Konten/Config-Entries
unterstützen (wie gmx_mail_mcp mehrere GMX-Konten)?
**Vorschlag:** Erstmal nein (YAGNI) – ein Konto pro Installation. Architektur so
halten, dass es später nachrüstbar bleibt (Config-Entry-basiert statt Singleton).
**Status:** entschieden (D36, M6): v1 ist für ein Konto gebaut und getestet. Weitere Einträge mit anderen Konten
verhindert der Config-Flow nicht (je Eintrag eigener Endpunkt), sie sind aber nicht getestet.

## 6. Sensoren/Events?
**Frage:** Soll die Integration HA-Entities liefern (z. B. Sensor für Speicher-
platz, letzten Sync) oder rein als Service/MCP-Server ohne Entities laufen?
**Vorschlag:** Keine Entities in v1 – reiner MCP-Server-Dienst, `integration_type:
"service"` passt dazu (siehe `manifest.json`).
**Status:** entschieden (D36, M6): keine Entities in v1. Seit 1.2.0 (D49) gibt es eine einzige Entity, den
Binärsensor „Upload-Endpunkt aktiv“ (Diagnose); weitere Sensoren sind nicht geplant.

## 7. Suchverhalten (`onedrive_search`)
**Frage:** Graph-Suche (`/me/drive/root/search(q='...')`) ist global über das ganze
Laufwerk. Soll es zusätzlich eine pfad-beschränkte Suche geben?
**Vorschlag:** Beides anbieten – `path` optional als Parameter, Default = gesamtes
Laufwerk.
**Status:** entschieden und umgesetzt (D19).

## 8. Rate Limits / Retry
**Frage:** Microsoft Graph wirft bei Throttling HTTP 429 mit `Retry-After`. Wie
behandelt der Graph-Client das?
**Vorschlag:** Einfache Retry-Logik mit `Retry-After`-Respektierung, max. 2–3
Versuche, danach Fehler an den Client durchreichen.
**Status:** entschieden (D16), umgesetzt in M2.

## 9. Verhalten von Graph beim Wiederherstellen (M7)
**Frage:** Was die Microsoft-Doku zu `POST …/restore` und `GET …?includeDeletedItems=true` offenlässt (D38):
(Q1) Namenskonflikt am Ziel, (Q2) ursprünglicher Ordner selbst im Papierkorb, (Q3) welche Felder Graph für ein Element
im Papierkorb liefert (`parentReference`, `deleted.state`, `eTag`), (Q4) Ordner samt Inhalt, (Q5) gleiche ID nach dem
Wiederherstellen, (Q6) Fehlercodes.
**Vorschlag:** Im Live-Test mit Testobjekten klären. Die Integration prüft Konflikt und Zielordner vorher selbst und
gibt den Zielordner immer ausdrücklich an; Q1/Q2 betreffen nur Wettläufe zwischen Vorschau und Ausführung.
**Status:** geklärt (Live-Tests 0.6.0–0.6.3, 2026-12-02); umgesetzt in 0.6.1–0.6.3 (D43–D45):
- (Q1) Namenskonflikt: Graph benennt das **vorhandene** Element um (`M6-Test` → `M6-Test(1)`, `k.txt` → `k(1).txt`),
  ohne Fehler. Der Body (`name`, `parentReference`) wird ignoriert: immer ursprünglicher Ordner, ursprünglicher Name.
  Korrekturen in 0.6.2 (D44) und 0.6.3 (D45).
- (Q2) Wie Graph sich verhält, wenn der ursprüngliche Ordner selbst im Papierkorb liegt oder verschoben wurde, ist nicht
  geprüft. Die Integration lehnt beides vorher ab (D45); im Live-Test mit 0.6.3 bestätigt (`original_folder_missing`,
  auch mit `destination`).
- (Q3) Graph liefert Elemente im Papierkorb über die ID gar nicht – `404 itemNotFound` ohne und mit
  `includeDeletedItems=true` (IDs `…!s…`, auch direkt nach dem Löschen); damit keine Felder. Korrektur in 0.6.1 (D43).
- (Q4) Ordner kommen samt Inhalt zurück; ein vorher einzeln gelöschtes Kind bleibt im Papierkorb.
- (Q5) Die ID bleibt gleich (Datei und Ordner).
- (Q6) Beim Lesen `itemNotFound`. `POST …/restore` lieferte in keinem Test einen Fehler, auch nicht bei Namenskonflikt.

## 10. `ignore: brands` in der CI
**Frage:** Erkennt die HACS-Action das lokale Icon (`custom_components/onedrive_mcp/brand/icon.png`) an, sodass
`ignore: brands` in `validate.yml` entfallen kann?
**Vorschlag:** Nach 0.6.0 in einem eigenen kleinen PR ohne `ignore` probieren; bei roter CI zurück.
**Status:** geklärt (PR #15, 2026-12-02): Die HACS-Action prüft die Brands mit dem lokalen Icon erfolgreich
(„<Validation brands> completed“, alle 10 Prüfungen bestanden). `ignore: brands` ist aus `validate.yml` entfernt (D42).

## 11. Direkt-Upload aus der Arbeitsumgebung über Nabu Casa (M8)
**Frage:** Erreicht die Arbeitsumgebung von claude.ai (eigener Proxy mit Domain-Freigabe) einen eigenen Pfad dieser
Integration über Nabu Casa? Gibt es eine Größengrenze (Nabu Casa oder Proxy)? Kommen Binärdaten unversehrt an?
**Vorschlag:** Spike (D47): erst `curl` gegen den bestehenden MCP-Endpunkt ohne Token (401), dann Probe-Endpunkt aus
1.1.0b1 mit Testdateien verschiedener Größe (z. B. 100 KB, 2 MB, 10 MB, 20 MB) und SHA-256-Vergleich.
**Status:** geklärt (2026-12-04, D47): Stufe 1 ergab 401, Stufe 2 übertrug 100 KB, 2 MB, 10 MB und 20 MB mit
identischem SHA-256. Die Domain-Freigabe wirkte erst in einem neuen Chat. Größen über 20 MB sind nicht getestet.
Live-Test 1.2.0 (2026-12-05, Nachtrag zu D48/D49): Upload bis nach OneDrive mit 3,2 MB und 7 MB (Upload-Session)
unversehrt; in Claude Code im Web muss der Host in die erlaubten Hosts der Umgebung (sonst `CONNECT 403` vom Proxy).
