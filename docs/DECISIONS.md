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

## D18 – `onedrive_download(path, offset)`
Text (Endung/MIME, z. B. txt, md, csv, json) als Text, Bilder (PNG, JPEG, GIF, WebP) als MCP-Bild, PDFs als
extrahierter Text (`pypdf` 7.1.1 wie gmx_mail_mcp, höchstens 500 Seiten / 2 Mio. Zeichen, im Executor). Bild und PDF
werden an den Bytes geprüft, nicht nur an Endung/MIME. Text und PDF-Text kommen in Abschnitten von 200 000 Zeichen
(`offset`/`next_offset`). Limits: Text 1 MB, Bild/PDF 10 MB, beide im Options-Flow 1–50 MB. Die Größe wird vor dem
Laden geprüft und beim Laden nie mehr als das Limit gelesen. Andere Formate, zu Großes oder nicht Lesbares: nur
Metadaten, `reason` und `webUrl`. Der Inhalt kommt über die von Graph gelieferte, vorab signierte Download-Adresse;
die wird ohne Authorization-Header abgerufen, nur über HTTPS und nicht an IP-Adressen oder `localhost`.

## D19 – `onedrive_search(query, path, limit)`
`query` 1–200 Zeichen, `path` optional (ohne: ganzes Laufwerk, mit: dieser Ordner samt Unterordnern), `limit` wie
bei `onedrive_list`. Ausgabe wie `onedrive_list` plus `path` je Treffer (aus `parentReference.path`, sonst `null`).
Treffer mit bekanntem Pfad außerhalb des Ordners werden verworfen. Der Suchbegriff wird nicht ins Audit-Log
geschrieben.

## D20 – `onedrive_get_audit_log(limit)` und einstellbare Aufbewahrung
`limit` 1–500, Standard 50, neueste zuerst; der Aufruf selbst wird protokolliert. Aufbewahrung im Options-Flow
1–365 Tage (Standard 90); unbrauchbare Werte führen zum Standard.

## D21 – Options-Flow in M3
Felder: erlaubter Benutzer, eingeschaltete Tools, Aufbewahrung, Größenlimit Text, Größenlimit Bild/PDF; dazu
Verbindungs-URL und Claude-Code-Befehl. Alles wirkt ohne Neuladen. Der Endpunkt liest den erlaubten Benutzer je
Anfrage aus den Entry-Daten; ein Wechsel wird im Audit-Log vermerkt (`tool="options"`, `outcome="allowed_user_changed"`,
neuer und bisheriger Benutzer). Die Tool-Auswahl wird ab dem ersten Speichern explizit gespeichert (`enabled_tools`,
`known_tools`).

## D18a – Dateiinhalt über die Element-ID (0.2.1)
`onedrive_download` lädt den Inhalt über `/me/drive/items/{id}/content` mit der ID aus der Metadaten-Antwort, nicht
erneut über den Pfad. Grund: Beim ersten Test mit einem echten OneDrive meldete Graph für eine vorhandene Datei
404 `itemNotFound`; die Pfadauflösung wird so nur einmal gebraucht. IDs werden nur im Format persönlicher Laufwerke
akzeptiert (Buchstaben, Ziffern, `!._-`, höchstens 200 Zeichen), sonst Rückfall auf den Pfad. Log-Meldungen des
Graph-Clients nennen die Art der Anfrage ohne Pfad, ID oder Suchbegriff.

## D19a – Pfade der Suchtreffer dekodieren (0.2.2)
Graph liefert `parentReference.path` prozentkodiert (`/drive/root:/Test%20MCP/Unterordner%20%C3%84`), den Namen
eines Elements dagegen nicht. Der Ordnerteil wird mit `unquote` dekodiert, bevor der Pfad gebildet und gegen den
Suchordner gefiltert wird. (Die Annahme in D19, der Pfad komme unkodiert, war falsch; erkannt beim ersten Test mit
einem echten OneDrive.)

## D22 – Rückfall bei „nicht gefunden" in `onedrive_download` (0.2.2)
Liefert Graph für den Pfad 404, listet das Tool den übergeordneten Ordner (nur `id,name`) und sucht den Namen: erst
exakt, dann nachsichtig (Unicode-NFC, alle Leerzeichen-Arten als Leerzeichen, unsichtbare Formatzeichen entfernt,
ohne Groß-/Kleinschreibung wie OneDrive selbst). Nur ein eindeutiger Treffer wird genommen, und zwar über seine ID;
bei mehreren oder keinem bleibt es bei „nicht gefunden". Nur bei 404, nie bei anderen Fehlern (z. B. 403). Ausgabe
`lookup: matched_in_parent_folder`, Audit-Log `detail: path_fallback`. Anlass: eine in der Liste sichtbare Datei
(alte Element-ID `…!102`) war über den Pfad nicht auffindbar; Ursache (Sonderzeichen im Namen oder Microsoft-
Eigenheit) war von außen nicht zu unterscheiden, der Rückfall deckt beides ab.

## D23 – `onedrive_upload`: Inhalt, Grenze, Verfahren (M4)
Inhalt als `text` (UTF-8) oder `base64` (Binärdaten), genau eins von beiden. Grenze Standard 10 MB, Options-Flow
1–50 MB (`max_upload_mb`). Bis 4 MB einfacher Upload (`PUT …:/content`), darüber Upload-Session in Teilstücken zu
3,125 MiB (Vielfaches von 320 KiB); die Teilstücke gehen ohne Authorization-Header an die von Graph signierte
Adresse (nur HTTPS, keine IP-Adressen), bei Fehlern wird die Session verworfen. Fehler der Upload-Adresse lösen keinen
Reauth aus. Die HA-Anfragegrenze (16 MiB) wird nur für den erlaubten Benutzer und erst nach der Anmeldung auf
Base64-Größe der Upload-Grenze plus 1 MiB angehoben (wie gmx_mail_mcp D65). Zeitlimit je Tool-Aufruf 300 s.

## D24 – Vorhandene Datei beim Upload (M4)
Standard: Fehler „existiert bereits". Nur mit `overwrite=true` wird ersetzt; die Vorschau nennt die ersetzte Datei,
die alte Fassung bleibt im OneDrive-Versionsverlauf. Graph setzt das mit `conflictBehavior` `fail`/`replace` durch,
auch wenn die Datei zwischen Prüfung und Upload entsteht. Ein Ordner am Zielpfad wird nie ersetzt.

## D25 – Fehlende Zwischenordner (M4)
`onedrive_create_folder` und `onedrive_upload` legen fehlende übergeordnete Ordner an, die Vorschau listet jeden
einzeln. Option `create_missing_folders` (Standard an); aus: Der übergeordnete Ordner muss existieren (beim Anlegen
darf nur die letzte Ebene fehlen). Liegt unterwegs eine Datei, gibt es einen Fehler.

## D26 – Verschieben und Umbenennen (M4)
`onedrive_move(path, destination)`: Ziel ist ein vorhandener Ordner (`/` = Wurzel), der Name bleibt; nicht in sich
selbst oder einen Unterordner, nicht in den bisherigen Ordner, kein Ziel mit gleichem Namen. `onedrive_rename(path,
new_name)`: nur der Name (kein `/`, gleiche Regeln wie Pfadsegmente, höchstens 255 Zeichen); eine Änderung nur der
Groß-/Kleinschreibung ist erlaubt (gleiche Element-ID). Beide adressieren das Element nach der Suche über seine ID
(`PATCH /me/drive/items/{id}`); die Suche nutzt den Rückfall aus D22. Das Audit-Log nennt Quelle (`path`) und Ziel
(`target`).

## D27 – Bestätigungscode für ändernde Tools (M4)
Alle ORGANIZE-Tools laufen in zwei Schritten: ohne `confirm_token` Vorschau plus Code, mit Code Ausführung. Code aus
gmx_mail_mcp (`confirm.py`): HMAC-SHA256 mit Schlüssel nur im Speicher, gebunden an Tool und genaue Argumente (beim
Upload an SHA-256 und Größe des Inhalts), einmalig, gültig 5 Minuten (Options-Flow 1–30, `confirm_ttl_minutes`),
verfällt bei Neustart/Neuladen. Der Plan wird bei beiden Aufrufen neu aus dem aktuellen Zustand erstellt; hat sich
etwas geändert, gibt es einen Fehler statt einer anderen Aktion. Ausnahmen je Tool über `tools_without_confirmation`
(nur bestätigungspflichtige Tools, Standard leer); dann führt der erste Aufruf aus. Audit-Log: `outcome: preview`,
bei Ausführung `detail: confirmed_by_code` bzw. `confirmation_skipped`, ungültiger Code `error: confirm_token_invalid`.
Der Code erzwingt einen Zwischenschritt; er beweist keine Zustimmung.

## D26a – Pfadvergleich beim Verschieben wie OneDrive (0.3.1)
„Nicht in sich selbst oder einen Unterordner“ und „nicht in den bisherigen Ordner“ (D26) werden ohne Unterschied bei
Groß-/Kleinschreibung, Unicode-Form und Leerzeichen-Arten geprüft (`path_key`, segmentweise wie `normalize_name` aus
D22) – zuerst mit den Pfaden des Aufrufs, im Plan zusätzlich mit den echten Pfaden aus `parentReference.path` und
Namen der von Graph gelieferten Elemente; gleiche Element-ID von Quelle und Ziel gilt ebenfalls als „in sich selbst“.
Anlass: Im Live-Test gab `/Ebene 1` → `/ebene 1/Ebene Ä` eine Vorschau samt Code, weil Graph Pfade ohne Rücksicht auf
Groß-/Kleinschreibung auflöst, die Prüfung aber genau verglich.

## D27a – Bestätigungscode vor dem Plan prüfen (0.3.1)
Ein mitgegebener Code wird vor dem Plan vollständig geprüft (Signatur, Tool, Argumente, Ablauf, nicht benutzt), aber
erst nach dem Plan unmittelbar vor der Ausführung verbraucht (`ConfirmTokens.check`/`consume`). Ein ungültiger Code
führt so immer zu `confirm_token_invalid`, ohne dass Graph gefragt wird. Ein Aufruf mit anderen Argumenten verbraucht
den Code weiterhin nicht. Anlass: Im Live-Test meldete ein wiederholter Code „Not found“, weil die Quelle schon
verschoben war.

## D28 – Zusätzliche Audit-Felder (0.3.1)
`replaced: true` bei `onedrive_upload`, wenn eine vorhandene Datei ersetzt wird (Vorschau und Ausführung). `raw_count`
bei `onedrive_search`: Zahl der von Graph gelieferten und geprüften Einträge vor dem Ordnerfilter (bei gekürzter
Ausgabe nur die geprüften), ohne Suchbegriff. Zweck: unterscheiden, ob Graph nichts liefert (Suchindex) oder der
Filter verwirft. Beide Felder fehlen, wenn sie nicht zutreffen bzw. unbrauchbar sind.

## D29 – HACS-Prüfung in der CI (0.3.1)
Der Job `hacs` in `validate.yml` läuft wie bei gmx_mail_mcp, sofern das Repo öffentlich ist
(`if: !github.event.repository.private`), mit `ignore: brands` (nicht in home-assistant/brands eingetragen). Wahl des
Nutzers: schon mit 0.3.1 statt erst mit M6.

## D30 – `onedrive_delete`: nur Papierkorb, Sperren (M5)
`onedrive_delete(path, confirm_token)`, Stufe DELETE, standardmäßig aus, bestätigungspflichtig (reiht sich in Tool-
Schalter und Ausnahmen ein, D17). Gelöscht wird über `DELETE /me/drive/items/{id}` – laut Microsoft-Doku landet das
Element im Papierkorb („moves the items to the recycle bin instead of permanently deleting the item“) und bleibt
wiederherstellbar. `permanentDelete` wird nicht angeboten (Wahl des Nutzers). Gesperrt sind die Wurzel (Pfad `/` oder
Facette `root`) und Microsofts Spezialordner selbst (Facette `specialFolder`); Dateien darin bleiben löschbar
(Wahl des Nutzers). Das Element wird wie bei Verschieben/Umbenennen mit dem Rückfall aus D22 gesucht und über seine
ID gelöscht. Graph 412 → `changed`, 423 → `locked`.

## D31 – Ordner mit Inhalt, Vorschau, Bindung an den Stand (M5)
Ordner werden samt Inhalt in den Papierkorb gelegt (Wahl des Nutzers). Die Vorschau zählt den Inhalt per Breitensuche
über die Element-IDs: Dateien, Ordner, die ersten 20 Namen (relativ zum Ordner); leere Ordner (`childCount` 0) werden
nicht abgefragt. Gezählt wird höchstens bis 1000 Elemente bzw. 200 aufgelistete Ordner (Graph-Anfragen, Zeitlimit),
darüber `count_complete: false`. Der Bestätigungscode wird zusätzlich an den Stand der Vorschau gebunden
(`ConfirmTokens.issue(..., state)`: Element-ID, eTag, Anzahl, vollständig ja/nein); ergibt der Plan bei der
Bestätigung einen anderen Stand, meldet das Tool `changed_since_preview`, ohne den Code zu verbrauchen. Zwischen Plan
und Löschen schützt `If-Match` mit dem eTag. Die Vorprüfung des Codes vor dem Plan (D27a) bleibt; der Stand kann
erst nach dem Plan verglichen werden.

## D32 – Tageslimit fürs Löschen (M5)
Option `max_delete_per_day`, 0 = ohne Limit (Standard, wie gmx_mail_mcp D39), sonst bis 100 000. Gezählt wird jedes
Element: eine Datei 1, ein Ordner 1 plus sein Inhalt (Wahl des Nutzers). Ist ein Limit gesetzt und der Inhalt nicht
vollständig gezählt, wird abgelehnt. Geprüft wird in der Vorschau (kein Code bei Überschreitung) und bei der
Bestätigung; unmittelbar vor dem Löschaufruf wird die Zahl vorgemerkt, damit gleichzeitige Aufrufe das Limit nicht
gemeinsam überschreiten. Lehnt Graph eindeutig ab (HTTP-Fehler), wird die Vormerkung zurückgenommen; bei unbekanntem
Ausgang (Verbindungsfehler) bleibt sie. Der Zähler gilt je lokalem Kalendertag (Zeitzone von HA), zählt auch ohne
Limit und wird mit dem Audit-Log in `.storage` gespeichert (übersteht Neustarts).
**Risiko ohne Limit:** Ein fehlgeleitetes Modell kann über viele Aufrufe (je mit Vorschau und Code) große Teile des
OneDrive in den Papierkorb legen – umkehrbar, solange der Papierkorb sie behält.

## D33 – Audit-Log beim Löschen (M5)
Einträge von `onedrive_delete` nennen Pfad, Anzahl (wie fürs Tageslimit) und die Element-ID (`item_id`), damit ein
späteres Wiederherstellen möglich ist (`POST /me/drive/items/{id}/restore`, laut Microsoft nur bei OneDrive
Personal; vorgemerkt, nicht Teil von M5). `onedrive_get_audit_log` nennt zusätzlich `deleted_today` und
`max_delete_per_day` (null = ohne).

## D34 – Veröffentlichung über Marketplace/HACS (M6)
Seit HA 2026.11 ersetzt der eingebaute Marketplace HACS; er nutzt denselben Katalog und dieselbe `hacs.json`
(offizielle Doku unter contributors.home-assistant.io/marketplace). Festlegungen:
- `hacs.json` `homeassistant` = **2026.10.4**, die HA-Version der Tests (`pytest-homeassistant-custom-component`
  0.13.375; für 2026.11 gab es noch kein Testpaket). Live getestet ist 2026.11.3. Der Test-Job bricht ab, wenn
  `hacs.json` mehr verlangt als die getestete Version; wird der Test-Pin angehoben, darf die Mindestversion folgen.
  Laut Doku prüft der Marketplace die Mindestversion nur bei Repositories mit Releases.
- `manifest.json` `categories`: `productivity_information.documents_photos` (sonst Warnung des HACS-Prüfjobs).
- Repo-Topics (setzt der Nutzer selbst): `marketplace`, `marketplace-integration`, `hacs`, `hacs-integration`. Die Doku
  schreibt keine bestimmten Namen vor, nur dass es Topics gibt.
- `validate.yml` läuft zusätzlich nachts; der Versions-Check vergleicht auch `pyproject.toml`.
- Kein `hide_default_branch` (Wahl des Nutzers): `main` bleibt in HACS wählbar.
- Kein eigenes Icon in M6; `ignore: brands` (D29) bleibt. Möglich wäre `custom_components/onedrive_mcp/brand/icon.png`
  (256×256, `icon@2x.png` 512×512), ohne Microsoft-/OneDrive- oder Home-Assistant-Logo.

## D35 – Releases und Mergen (M6)
Releases legt der Nutzer von Hand an (`docs/RELEASE.md`), das erste nach dem letzten Meilenstein M7; bis dahin
installiert HACS/Marketplace den neuesten Commit von `main`. Kein Release-Workflow, keine nachträglichen Releases für
0.0.1–0.4.0. Versionsnummern je Meilenstein weiter als Minor-Version (M6 = 0.5.0). Pull Requests führt Claude selbst
zusammen (Merge-Commit), sobald alle CI-Prüfungen grün sind; ist etwas rot, wird nicht gemergt (Wahl des Nutzers).

## D36 – Umfang v1: ein Konto, keine Entities, Wiederherstellen in M7 (M6)
Schließt OFFENE-PUNKTE 5 und 6. **Konten:** v1 ist für ein Microsoft-Konto gebaut und getestet. Weitere Einträge mit
anderen Konten verhindert der Config-Flow nicht (je Eintrag eigener Endpunkt `/api/onedrive_mcp/<entry_id>/mcp`,
dasselbe Laufwerk zweimal wird abgelehnt), sie sind aber nicht getestet. **Entities:** keine; reiner MCP-Dienst
(`integration_type: service`). **Wiederherstellen** (`onedrive_restore` über die `item_id` aus dem Audit-Log, D33)
wird eigener Meilenstein M7 und ist der letzte vor dem ersten Release.

## D37 – Zwei-Schritt-Modul und Audit-Ergänzungen (M6)
Der Zwei-Schritt-Ablauf (`run_two_step`, `Plan`, Code-Prüfung, `TOKEN_SCHEMA`, `TWO_STEP`) und die Helfer `id_url`,
`summary_with_path` liegen in `mcp/tools/two_step.py`; `organize.py` und `delete.py` importieren von dort. Ergänzungen
aus dem Live-Test von 0.4.0: Fehler `daily_delete_limit` tragen `count` (bei nicht vollständiger Zählung eine
Untergrenze), Fehler von `onedrive_move`/`onedrive_rename` tragen `target`, sobald das Ziel feststeht
(`ArgumentError(audit=…)`, `tool_error(audit=…)`, `run_two_step(error_audit=…)`; `outcome` und Fehlercode lassen sich
dabei nicht überschreiben). Die Beschreibung von `onedrive_get_audit_log` nennt `deleted_today` und
`max_delete_per_day`.

## D38 – Grundlagen Wiederherstellen laut Microsoft-Doku (M7)
Belegt (learn.microsoft.com, Graph v1.0, gelesen 2026-12-01): `POST /me/drive/items/{item-id}/restore` stellt ein
Element aus dem Papierkorb wieder her, „currently only available for OneDrive Personal“, Berechtigung
`Files.ReadWrite.All` (delegiert, persönliches Konto). Body optional: `parentReference` (ItemReference, Beispiel nur mit
`id`) als Zielordner und `name` als neuer Name (ohne Angabe der ursprüngliche); Antwort `200 OK` mit dem
wiederhergestellten driveItem. `GET /me/drive/items/{id}?includeDeletedItems=true` liefert auch gelöschte Elemente –
nur über die ID und nur bei OneDrive Personal; die Facette `deleted` (`state`) kennzeichnet gelöschte Elemente.
**Nicht dokumentiert** (offen, im Live-Test zu klären, siehe OFFENE-PUNKTE 9): Verhalten bei Namenskonflikt (kein
`conflictBehavior` beschrieben), wenn der ursprüngliche Ordner selbst gelöscht ist, welche Felder (z. B.
`parentReference`) Graph für ein Element im Papierkorb liefert, ob ein Ordner samt Inhalt zurückkommt, ob die ID gleich
bleibt (bei Wiederherstellung im Web blieb sie gleich), Fehlercodes. Die Integration verlässt sich auf nichts davon:
Papierkorb-Prüfung, Zielordner und Namenskonflikt prüft sie selbst (D39, D40).

## D39 – `onedrive_restore(item_id, destination?, new_name?)`: Schnittstelle, Stufe, erlaubte IDs (M7)
Adressierung über die Element-ID (`item_id` aus den `onedrive_delete`-Einträgen des Audit-Logs), da Elemente im
Papierkorb keinen Pfad haben; Format wie D18a, sonst `invalid_item_id`. `destination` optional (vorhandener Ordner,
`/` = Wurzel), `new_name` optional (Regeln wie `onedrive_rename`). Stufe ORGANIZE (nicht zerstörend), standardmäßig aus,
bestätigungspflichtig und in Tool-Schalter und Ausnahmen eingereiht (D8, D10). **Jede ID im Papierkorb** ist erlaubt,
nicht nur von dieser Integration gelöschte (Wahl des Nutzers). Ob ein Element im Papierkorb liegt: Findet Graph es ohne
`includeDeletedItems` und ohne Facette `deleted`, liegt es nicht dort (`not_in_recycle_bin`); sonst muss Graph es mit
`includeDeletedItems=true` liefern, andernfalls `not_found` (wiederhergestellt, endgültig gelöscht oder Papierkorb
geleert).

## D40 – Zielordner und Konflikte (M7)
Zielordner: `destination`, sonst der ursprüngliche Ordner – zuerst aus dem neuesten erfolgreichen Löscheintrag dieser
ID im Audit-Log (`AuditLog.last_with_item`, innerhalb der Aufbewahrung; ein vom Audit-Log gekürzter Pfad zählt nicht),
sonst aus `parentReference.id` von Graph; ist beides unbekannt, `destination_required`. Der Zielordner wird immer
ausdrücklich als `parentReference.id` mitgegeben, `name` nur bei `new_name`. Konflikte werden vorab geprüft, ohne Code
(Wahl des Nutzers): Name am Ziel vergeben → `conflict` („new_name oder destination angeben“); ursprünglicher Ordner
fehlt oder ist selbst gelöscht → `original_folder_missing` („erst den Ordner wiederherstellen oder destination
angeben“); am Pfad liegt kein Ordner → `not_a_folder`. Nie ersetzen, nie automatisch umbenennen, keine Ordner
anlegen. Meldet Graph einen anderen Namen zurück, nennt die Antwort den tatsächlichen Pfad.

## D41 – Vorschau, Bindung, Tageszähler, Audit-Log (M7)
Vorschau: Name, Typ, Größe (Graph), ursprünglicher Pfad (`deleted_path`), Löschzeit (`deleted_at`) und Anzahl (`count`)
aus dem Löscheintrag, Ziel (`to`) und dessen Herkunft (`target_from`: `destination`/`audit_log`/`graph`). Ohne
Löscheintrag ist `count` bei Dateien 1, bei Ordnern `null`. Der Code ist an Argumente und Stand gebunden (Element-ID,
eTag falls geliefert, Zielordner-ID, Name; wie D31) → sonst `changed_since_preview`. `deleted_today` bleibt
unverändert (sonst ließe sich das Tageslimit durch Löschen und Wiederherstellen umgehen); kein eigenes Limit (Wahl des
Nutzers). Audit-Log: `item_id`, `path` = ursprünglicher Pfad (falls bekannt), `target`, `count`; Fehler tragen
`item_id` und – sobald bekannt – `path` und `target` (D37). Dafür liest `run_two_step` zusätzliche Fehler-Fakten erst
im Fehlerfall. Argumentfehler (z. B. unbrauchbare ID) stehen ohne `item_id` im Log.

## D42 – Versionen bis zum ersten Release, Icon (M7)
M7 ist 0.6.0 (D35). Nach erfolgreichem Live-Test von `onedrive_restore` hebt ein kleiner PR auf **1.0.0**, und der
Nutzer legt das erste Release 1.0.0 an; Korrekturen davor sind 0.6.x (Wahl des Nutzers). Icon jetzt statt später
(Wahl des Nutzers): `brand/icon.png` (256×256) und `icon@2x.png` (512×512), Datei-Symbol mit umgeknickter Ecke und
weißer, schlichter Wolke im Blauverlauf #0364B8 → #28A8EA, transparenter Hintergrund; kein Microsoft-/OneDrive- oder
Home-Assistant-Logo (D34). Variante mit Textzeilen verworfen (zu nah am Google-Docs-Symbol). Laut Marketplace-Doku
genügt ein `brand`-Ordner mit `icon.png` für die Brand-Prüfung des Katalogs; `ignore: brands` in `validate.yml` bleibt,
bis geklärt ist, ob die HACS-Action das lokale Icon anerkennt (OFFENE-PUNKTE 10). Nachtrag (1.0.0, PR #15): Sie erkennt
es an; `ignore: brands` ist entfernt, die HACS-Prüfung läuft ohne Ausnahme.

## D43 – Wiederherstellen, wenn Graph das Element nicht meldet (0.6.1)
Live-Test von 0.6.0 (2026-12-02): `GET /me/drive/items/{id}` liefert für Elemente im Papierkorb ohne und mit
`includeDeletedItems=true` `404 itemNotFound` – bei drei Elementen mit IDs der Form `…!s…`, davon eines zehn Sekunden
nach dem Löschen; im OneDrive-Web lagen sie im Papierkorb. Die Doku (gelesen 2026-12-02, v1.0 und beta) beschreibt den
Parameter unverändert. Folge (Wahl des Nutzers): Liefert Graph das Element in beiden Abfragen mit 404, aber gibt es einen
erfolgreichen Löscheintrag dieser ID im Audit-Log (D40), stützen sich Vorschau (Name = letzter Teil des Pfads, `type`
und `size` unbekannt), Ziel und Konfliktprüfung darauf; die Vorschau nennt `item_from: audit_log` (sonst `graph`). Der
Code ist zusätzlich an die Zeit des Löscheintrags gebunden (ersetzt den fehlenden eTag). Antwortet `POST …/restore` mit
404, ist das `not_found` (nicht mehr im Papierkorb). Ohne Löscheintrag bleibt es bei `not_found`, mit Hinweis aufs
OneDrive-Web. Nur 404 löst den Rückfall aus, andere Fehler brechen ab. Der Löscheintrag wird vor der ersten Graph-Abfrage
gelesen, damit auch frühe Fehler den ursprünglichen Pfad im Audit-Log tragen (D41). Ob `POST …/restore` bei diesen IDs
funktioniert, klärt der erneute Live-Test (OFFENE-PUNKTE 9).

## D44 – Graph stellt unter dem ursprünglichen Namen wieder her (0.6.2)
Live-Test von 0.6.1 (2026-12-02): `POST …/restore` funktioniert für Elemente, die Graph per ID nicht meldet (D43); ID
bleibt gleich, Ordner kommen samt Inhalt zurück. Aber: Mit `{"parentReference": {"id": …}, "name": "M6-Test alt"}` für
einen Ordner ignorierte Graph `name`, stellte ihn als `M6-Test` wieder her und benannte den am Ziel schon vorhandenen
Ordner `M6-Test` in `M6-Test(1)` um – ohne Fehler. Folge (Wahl des Nutzers): Der ursprüngliche Name (von Graph, sonst
aus dem Pfad des Löscheintrags) muss am Zielordner immer frei sein, auch mit `new_name`; sonst `conflict` („give
destination“). Der Body enthält nie `name`; `new_name` wird danach per `PATCH` (Konfliktverhalten wie
`onedrive_rename`: Fehler) umbenannt, nachdem auch dieser Name vorab geprüft wurde. Scheitert das Umbenennen, ist das
Element unter dem ursprünglichen Namen wiederhergestellt; Fehler und Audit-Log nennen diesen Pfad. `target` im Audit-Log
ist immer der tatsächliche Pfad. Bleibt: Wird der Name zwischen Prüfung und Wiederherstellen am Ziel belegt, benennt Graph
das andere Element um – nicht vermeidbar, weil Graph kein Konfliktverhalten anbietet.

## D45 – Wiederherstellen nur über den ursprünglichen Ordner (0.6.3)
Live-Test von 0.6.2 (2026-12-02): `POST …/restore` mit `{"parentReference": {"id": <anderer Ordner>}}` stellte die
Datei trotzdem in ihrem ursprünglichen Ordner wieder her und benannte die dort liegende gleichnamige Datei in `k(1).txt`
um. Graph ignoriert den Body also ganz (vgl. D44: `name`). Folge (Wahl des Nutzers, „nur Originalort, sicher“):
- `onedrive_delete` speichert die ID des Elternordners im Löscheintrag (`parent_id`, neues Audit-Feld).
- `onedrive_restore` bestimmt den ursprünglichen Ordner über diese ID (sonst über `parentReference` von Graph, falls Graph
  das Element meldet). Ohne beides: `original_folder_unknown` (u. a. alle vor 0.6.3 gelöschten Elemente) mit Hinweis aufs
  OneDrive-Web. Der Ordner muss vorhanden und nicht gelöscht sein (`original_folder_missing`) und heute denselben Pfad
  haben wie beim Löschen (`original_folder_moved`; wie Graph sonst verfährt, ist nicht geklärt).
- Der ursprüngliche Name muss in diesem Ordner frei sein (`conflict`, „rename or move that item first“); `destination`
  und `new_name` helfen dagegen nicht. Sie werden nach dem Wiederherstellen per `PATCH` (verschieben/umbenennen,
  Graph lehnt vergebene Namen dabei ab) ausgeführt; das Endziel wird vorher geprüft. Scheitert der zweite Schritt, nennt
  der Fehler den Ort des wiederhergestellten Elements.
- Den tatsächlichen Pfad nimmt das Tool aus Graphs Antwort (`parentReference.path` und `name`), sonst aus dem
  ursprünglichen Ordner und dem gemeldeten Namen. Einen abweichend gemeldeten Namen benennt es nicht zurück.
- Code gebunden an Element-ID, eTag, ursprünglichen Ordner, Zielordner, Pfad nach dem Wiederherstellen und Zeit des
  Löscheintrags. Vorschau: `restored_at` (dort stellt OneDrive wieder her) und `to` (Endziel).
- Nicht vermeidbar: Wird der Name zwischen Prüfung und Wiederherstellen belegt, benennt Graph das andere Element um.

## D46 – Direkt-Upload: Festlegungen (M8, 1.1.0)
Abstimmung zum Konzept `docs/KONZEPT-DIREKT-UPLOAD.md` (2026-12-04). Anlass: In der Arbeitsumgebung von claude.ai
werden Base64-Inhalte ab grob 30–150 KB unbemerkt abgeschnitten, `onedrive_upload` (D23) taugt dort nicht für Fotos.
Abgleich mit dem Repo: Der MCP-Server läuft nicht separat, sondern in HA (D1); der Upload-Endpunkt wird ein weiterer
`HomeAssistantView` dieser Integration und lädt über den eigenen `GraphClient` hoch (nicht über die Core-`onedrive`, D7).
Die Arbeitsumgebung hat kein HA-Token: Der Endpunkt ist allein durch das Einmal-Token geschützt (anders als D3).
- **Tool** `onedrive_request_upload_token(destination)`: nur der Zielordner; der Dateiname kommt mit der Upload-Anfrage
  (Wahl des Nutzers, statt vollem Pfad im Token). Stufe ORGANIZE, standardmäßig aus, mit Bestätigungscode (§3, D8; die
  Vorschau kann nur Ziel und Grenzen zeigen, die Datei kommt erst danach), Ausnahme je Tool wie bisher.
- **Konflikt am Ziel:** automatisch umbenennen (Graph `conflictBehavior=rename`), nie überschreiben; die Antwort nennt
  den tatsächlichen Pfad. Bewusste Abweichung von D24 für diesen Weg.
- **Token:** Zufallswert mit 256 Bit, nur im Speicher, einmalig, gebunden an Entry und Zielordner; Standard 2 Minuten,
  Option 1–30 (Wahl des Nutzers). Verfällt bei Neustart/Neuladen und sobald das Tool ausgeschaltet wird. Übergabe im
  Header, nie in der URL (wie `auth.py`).
- **Typen und Größe:** JPEG, PNG, WebP, GIF, HEIC, PDF – an den Bytes geprüft, die Dateiendung muss zum Typ passen;
  Standard 20 MB, Option 1–50 MB.
- **Basisordner:** Liste im Konfigurationsdialog, **Standard leer** (Wahl des Nutzers): Ohne Eintrag gibt das Tool kein
  Token aus. `destination` muss ein Basisordner oder darunter liegen (Pfadregeln wie D15, Vergleich wie D26a).
- **Zwischenspeicher:** nur Arbeitsspeicher; nichts wird auf die HA-Platte geschrieben (also auch nichts in Backups).
- **Endpunkt-Modus** (Wahl des Nutzers): Der Endpunkt nimmt nur an, solange ein ausgestelltes Token weder abgelaufen
  noch benutzt ist; sonst antwortet er wie ein unbekannter Pfad (404). Kein eigener Schalter: Mit dem Tool aus gibt es
  kein gültiges Token, der Endpunkt ist damit aus.
- **IP-Sperre** (Wahl des Nutzers): Solange der Endpunkt aktiv ist, zählen Anfragen mit fehlendem oder falschem Token
  für HAs IP-Sperre (`process_wrong_login`, wie am MCP-Endpunkt); die Antwort bleibt 404 ohne Details. **Risiko:** Die
  Arbeitsumgebung nutzt geteilte Ausgangs-IPs; Fehlversuche Dritter in diesem Zeitfenster könnten genau diese IP sperren.
- **Audit-Log:** Der Endpunkt schreibt einen eigenen Eintrag je Upload (ohne Inhalt und ohne Token).
- **Version:** 1.1.0; der Spike (D47) als 1.1.0b1.

## D47 – Spike: Probe-Endpunkt (1.1.0b1)
Vor dem Bau wird geklärt, ob die Arbeitsumgebung den Endpunkt über Nabu Casa erreicht, bis zu welcher Größe und ob die
Bytes unversehrt ankommen (OFFENE-PUNKTE 11). Zweistufig (Wahl des Nutzers): (1) ohne Installation ein `curl` aus der
Arbeitsumgebung gegen den bestehenden MCP-Endpunkt ohne Token (erwartet 401); (2) `probe.py`:
`/api/onedrive_mcp/<entry_id>/upload_probe`, ohne Anmeldung, nur für einen geladenen Entry dieser Domain (sonst 404).
`GET` → `ok`; `POST` liest den Body gestreamt bis 25 MiB (Content-Length darüber → 413 ohne Lesen) und antwortet nur mit
Bytezahl und SHA-256. Nichts wird gespeichert oder hochgeladen. Entfällt mit dem Upload-Endpunkt in 1.1.0.

**Ergebnis (2026-12-04):** Stufe 1 lieferte 401 – die Arbeitsumgebung erreicht den Endpunkt über Nabu Casa. Die
Domain-Freigabe wirkte erst in einem neuen Chat (im alten Chat meldete der Proxy `CONNECT 403`). Stufe 2: `GET` ok;
Dateien mit 100 KB, 2 MB, 10 MB und 20 MB kamen mit identischer Bytezahl und identischem SHA-256 an. Keine Grenze bis
20 MB beobachtet; darüber ist nichts getestet (Option bis 50 MB bleibt, README nennt 20 MB als getestet).

## D48 – Direkt-Upload: Umsetzung (1.1.0)
Ergänzt D46 um die Details, die beim Bau festgelegt wurden.
- **Übergabe:** Header `X-Upload-Token` und `X-Upload-Filename` (Dateiname prozentkodiertes UTF-8, nur ein Name ohne
  `/`, höchstens 255 Zeichen, Regeln wie D15); Body sind die rohen Bytes (kein Base64, kein Multipart). Der Body wird
  gestreamt gelesen, sodass HAs Grenze von 16 MiB für `request.read()` nicht greift; die Größe wird beim Lesen geprüft.
- **Reihenfolge:** Token ansehen (`peek`), dann Dateiname und `Content-Length` prüfen, dann Token einlösen (`consume`),
  dann Body lesen. Ein Fehler im Namen oder eine angekündigte Übergröße kostet das Token nicht; ab dem Lesen des Bodys
  ist es verbraucht (auch bei Typfehler oder Graph-Fehler).
- **Ziel:** `destination` muss ein vorhandener Ordner sein (oder die Wurzel). Er wird beim Upload über seine Element-ID
  angesprochen (`/items/{id}:/{name}:/content` bzw. `:/createUploadSession`, `conflictBehavior=rename`); der echte
  Pfad aus Graph wird noch einmal gegen die Basisordner geprüft. Der Bestätigungscode ist an die Ordner-ID gebunden
  (D31): wurde der Ordner zwischen Vorschau und Bestätigung ersetzt, gilt der Code nicht.
- **Antworten:** 201 mit `path`, `name`, `requested_name`, `renamed`, `size`, `id`, `modified`; Fehler als JSON mit
  `code` (400 `filename_missing`/`invalid_filename`/`empty`, 413 `too_large`, 415 `type_not_allowed`/`type_mismatch`,
  502 Graph-Fehler, 504 Zeitüberschreitung). Ohne offenes Token oder bei falschem Token immer `404: Not Found`.
- **Audit-Log:** Werkzeug `upload_endpoint`; Erfolg mit `size` und ggf. `renamed_by_onedrive`, Fehler mit Code,
  falsches Token als `rejected`/`invalid_upload_token`. Das Token selbst steht nie im Log; gespeichert wird nur sein
  SHA-256.
- **Grenzen:** höchstens 10 offene Tokens (das älteste fällt weg). Wird das Tool in den Optionen ausgeschaltet, leert
  ein Update-Listener alle offenen Tokens sofort; der Endpunkt prüft den Schalter zusätzlich bei jeder Anfrage.
- **Adresse:** Das Tool nennt die externe URL von HA (`get_url` ohne interne Adresse und ohne IP); gibt es keine,
  bricht es mit `no_external_url` ab.
- **Probe:** `probe.py` (D47) ist entfernt.

## D49 – Direkt-Upload in jeden Ordner, Sensor für den Endpunkt (1.2.0)
Wunsch des Nutzers vor dem Live-Test (2026-12-04), Abstimmung per Formular.
- **Keine Basisordner mehr** (ersetzt den Punkt „Basisordner“ aus D46): `destination` darf jeder vorhandene Ordner sein,
  auch die Wurzel. Schutz bleibt: Tool standardmäßig aus, Vorschau mit dem echten Ordnerpfad und Bestätigungscode je
  Token, Token einmalig, kurz gültig und an die Ordner-ID gebunden. Die Option `upload_base_folders` entfällt; ein
  gespeicherter Wert aus 1.1.0 wird nicht mehr gelesen und beim nächsten Speichern der Optionen entfernt (keine
  Migration nötig, kein Einfluss auf Entry-Daten).
- **Endpunkt-Zustand sichtbar** (zu D46 „Endpunkt-Modus“): Das Verhalten bleibt – ohne offenes Token antwortet der
  Endpunkt wie ein unbekannter Pfad. Eine HA-Route lässt sich zur Laufzeit nicht abmelden, deshalb kein „echtes“
  Abschalten. Neu ist ein Binärsensor `upload_endpoint` (Diagnose, Gerät je Entry vom Typ Dienst): `on` solange ein
  Token offen ist, Attribute `open_tokens` und `active_until` (UTC, Ende des letzten Tokens). `UploadTokens` meldet
  Ausstellen, Einlösen und Verwerfen an angemeldete Beobachter; den Ablauf erkennt der Sensor über einen Zeitgeber auf
  das nächste Token-Ende. Kein eigener Schalter im Dialog: Der Tool-Schalter schaltet den Endpunkt bereits ab.
- **Version:** 1.2.0 (geändertes Verhalten und neue Entität).

**Nachtrag zu D48/D49 – Live-Test 1.2.0 (2026-12-05):** Aus der Arbeitsumgebung (Claude Code im Web) über Nabu Casa,
Optionen: Token 2 Minuten, 20 MB, Bestätigungscode für alle Tools. Alle 14 Testfälle wie erwartet:
- Tool: `not_found` (fehlender Ordner) und `not_a_folder` (Datei als Ziel); Vorschau für `/` und `/Dokumente` ohne
  Basisordner-Fehler; eine Vorschau öffnet den Endpunkt nicht (Sensor bleibt `off`).
- Endpunkt: 201 mit `renamed` false bzw. true (`Foto Test 1.jpg`, `requested_name` `Foto Test.jpg`); prozentkodierter
  Name kommt als `Prüfbericht M8.pdf` an; 415 `type_not_allowed` (Endung `.exe`, Token bleibt gültig), 415
  `type_mismatch` (Text als `.jpg`, Token danach verbraucht), 413 `too_large` (21 MB, nach 0,5 s ohne Lesen des Bodys,
  Token bleibt gültig); benutztes, abgelaufenes, erfundenes und falsches Token je 404 `404: Not Found`. Ein falsches
  Token bei offenem Token löste keine IP-Sperre aus (Grenze nicht ausgereizt).
- Unversehrtheit: JPEG 3,2 MB (einfacher Upload) und PNG 7 MB (Upload-Session) mit identischem SHA-256 per
  `onedrive_download` zurückgelesen. Dauer: 3,2 MB in 2,7–3,3 s, 7 MB in 6,6 s, Abweisungen in 0,5–0,6 s.
- Sensor: `on` mit `open_tokens` 1 und `active_until` = Ausgabe + 2 Minuten (UTC); `off` sofort nach dem Upload und
  ohne weitere Anfrage genau zum Ablauf.
- Audit-Log: `confirmed_by_code` je Token, `upload_endpoint` mit `size` (und `renamed_by_onedrive`), Fehlercodes,
  genau ein `rejected`/`invalid_upload_token`; kein Token, keine Inhalte.
- **Bekannter Fehler (Korrektur in 1.2.1):** Der Audit-Eintrag zu `not_found` von `onedrive_request_upload_token` hat
  `path: null`. Ursache: Das Tool übergibt `run_two_step` den Ordner als `destination`, der Zweig für Graph-Fehler in
  `two_step.py` liest nur `params["path"]`. Vorschlag: dort auf `destination` zurückfallen und einen Test für den
  Audit-Eintrag ergänzen. Nur das Protokoll ist betroffen.
- **Netz der Arbeitsumgebung:** Der erste Upload scheiterte am Proxy der Arbeitsumgebung (`CONNECT tunnel failed,
  response 403`, Home Assistant nicht erreicht); erst nachdem der Nabu-Casa-Host in die erlaubten Hosts der Umgebung
  aufgenommen war, ging er durch (wie in D47 für den Chat).

## D50 – Korrekturen aus dem Live-Test 1.2.0 (1.2.1)
Auftrag des Nutzers nach dem Live-Test (2026-12-05).
- **Pfad im Audit-Log:** `onedrive_request_upload_token` übergibt den Ordner an `run_two_step` als `destination`, der
  Fehlerzweig las nur `params["path"]`; bei `not_found` aus Graph und bei ungültigem Code stand `path: null` im Log.
  Korrektur im Tool über `error_audit={"path": destination}`, nicht allgemein in `two_step.py`: Ein Rückfall auf
  `destination` dort hätte bei `onedrive_restore` den Zielordner statt des ursprünglichen Pfads eingetragen.
- **Code in der Fehlermeldung:** Tool-Fehler (`tool_error`) hängen den Audit-Code an den Text an:
  `<Meldung> (code: <code>)`. Bisher sah Claude nur die Meldung (im Live-Test „Not found in OneDrive“), den Code nur im
  Audit-Log. Als Text statt als eigenes Feld, weil MCP für Fehlerergebnisse nur Inhaltsblöcke vorsieht und jeder Client
  den Text anzeigt. Die Codes sind feste, inhaltsfreie Bezeichner. Unverändert ohne Code: „Tool call timed out“ und
  „Internal error in tool“ (Protokollebene) sowie die Antworten des Upload-Endpunkts (dort steht der Code schon im
  JSON-Feld `error`).
- **Version:** 1.2.1 (Korrektur, keine Änderung an Optionen oder Entry-Daten).

## D51 – Direkt-Upload für möglichst viele Dateiarten, klare Wahl des Upload-Tools (1.3.0)
Wunsch des Nutzers (2026-12-05): den Direkt-Upload „möglichst universell, wo es sinnvoll ist“ nutzen; Claude soll ohne
Nachdenken das richtige Upload-Tool wählen. Ergänzt D46 (dort nur Bilder und PDF).
- **Grundsatz:** Angenommen wird, was sich an den Bytes sicher erkennen lässt und beim Öffnen keinen Code ausführt. Die
  Endung legt die Art fest, der Inhalt muss passen (`file_types.py`, ohne HA-Imports).
- **Gruppen** (Option `direct_upload_types`, je Gruppe abschaltbar; fehlt die Option: alle außer Audio/Video):
  Bilder (JPEG, PNG, GIF, WebP, HEIC, neu TIFF und BMP mit DIB-Kopf-Prüfung), PDF, Office (DOCX/XLSX/PPTX: ZIP mit
  `[Content_Types].xml` des passenden Hauptteils), OpenDocument (ODT/ODS/ODP: `mimetype` als erster ZIP-Eintrag), Text
  (TXT/MD/CSV/TSV/JSON: UTF-8 oder Windows-1252 für CSV aus Excel, ohne Nullbytes und Steuerzeichen), Audio/Video
  (MP3, M4A, MP4, MOV über ID3/MPEG-Frame bzw. `ftyp`-Marke).
- **Makros:** Office mit `vbaProject.bin`, ActiveX oder „macroEnabled“-Inhaltstyp und OpenDocument mit `Basic/` oder
  `Scripts/` → 415 `macros_not_allowed` (Token verbraucht, wie bei `type_mismatch`).
- **Nie:** Programme und Skripte, `.docm` & Co., die alten Formate DOC/XLS/PPT (Makros ohne vollständiges Einlesen nicht
  sicher erkennbar), HTML und SVG (Skripte), Archive (Inhalt nicht prüfbar). Unbekannte Endung oder abgeschaltete
  Gruppe → 415 `type_not_allowed` vor dem Lesen (Token bleibt); die Meldung nennt die erlaubten Endungen.
- **Prüfung ohne Parser-Risiko:** Im ZIP werden nur Verzeichnis und `[Content_Types].xml` bzw. `mimetype` gelesen
  (höchstens 1 MiB je Eintrag), der Inhaltstyp per Bytevergleich statt XML-Parser. Die Prüfung läuft im Executor, die
  Textprüfung auf den Bytes (51 MB in rund 0,2 s).
- **Wahl des Tools:** Titel „Upload a local file to OneDrive“ (`onedrive_upload_local_file`, erste Wahl für jede
  vorhandene Datei) und „Write a text file to OneDrive“ (`onedrive_write_file`, selbst verfasster Text, Ersetzen,
  Base64 nur für andere Formate); die Beschreibungen verweisen aufeinander. Die Server-Anweisungen nennen die Regel nur,
  wenn beide Tools eingeschaltet sind (sie werden je `initialize` gebildet, die Tool-Beschreibungen dagegen einmal).
  Die Tool-Namen bleiben (in den Optionen gespeichert).
- **Schutz:** `onedrive_write_file` lehnt `base64` für eine Endung ab, die der eingeschaltete Direkt-Upload annimmt
  (`use_direct_upload`, vor jedem Graph-Aufruf) – nicht beim Ersetzen (`overwrite=true`, das kann der Direkt-Upload
  nicht) und nicht für Text (dafür gibt es `text`). Die Bytes sind dann schon durch den Chat gelaufen; der Schutz lenkt
  nur für den nächsten Versuch um.
- **Version:** 1.3.0 (neue Option mit Voreinstellung, geändertes Verhalten; Entry-Daten unverändert).

## D52 – Upload-Tools umbenannt (1.3.0)
Der Nutzer gibt die Umbenennung frei (2026-12-05; Konfiguration neu setzen wäre in Ordnung). Neben Titel und
Beschreibung (D51) lenkt auch der Name die Wahl des Modells:
- `onedrive_request_upload_token` → **`onedrive_upload_local_file`** (Titel „Upload a local file to OneDrive“): der Name
  sagt, wofür das Tool da ist, nicht, wie es intern arbeitet.
- `onedrive_upload` → **`onedrive_write_file`** (Titel „Write a text file to OneDrive“): Schreiben von Inhalt, den
  Claude selbst erzeugt, und Ersetzen; Base64 bleibt für andere Formate, deshalb nicht `…_text_file`.
- **Ohne Migration:** `RENAMED_TOOLS` in `mcp/registry.py` bildet alte Namen in `enabled_tools` und
  `tools_without_confirmation` auf die neuen ab (Laufzeit und Vorbelegung des Dialogs); beim nächsten Speichern stehen
  nur noch die neuen Namen in den Optionen. Entry-Daten und Version des Entries bleiben.
- Alte Audit-Einträge behalten den alten Namen. Das Feld `action` der Vorschau bleibt `request_upload_token`.
- Im MCP-Client erscheinen die neuen Namen nach dem erneuten Verbinden; pro Tool gesetzte Freigaben im Client und
  Skills/Prompts mit den alten Namen passt der Nutzer an.

**Nachtrag zu D51/D52 – Live-Test 1.3.0 (2026-12-05):** Aus der Arbeitsumgebung (Claude Code im Web) über Nabu Casa
in `/Test MCP/1.3.0-Test`, Bestätigungscode für alle Tools. Alle 11 Testfälle wie erwartet:
- Tool-Liste: `onedrive_write_file` und `onedrive_upload_local_file` vorhanden, die alten Namen fehlen; die
  Beschreibungen nennen die Dateiarten und verweisen aufeinander. Die Vorschau nennt `allowed_extensions` mit Office,
  OpenDocument und Text, ohne Audio/Video (Voreinstellung).
- Endpunkt, je Token eine Datei, 201 mit unverändertem Namen und gleicher Größe wie lokal: DOCX mit Umlauten
  (`Prüfbericht-Ä.docx`, 36 691 B, python-docx), XLSX mit Zahlen und Formeln (openpyxl), Markdown in UTF-8, CSV in
  Windows-1252 mit `;`, ODT (minimal, `mimetype` zuerst und ungepackt).
- Abweisungen: DOCX mit `word/vbaProject.bin` → 415 `macros_not_allowed`, zweiter POST mit demselben Token → 404;
  `test.zip` → 415 `type_not_allowed`, danach mit demselben Token ODT → 201; Text als `notiz.docx` → 415
  `type_mismatch`. Keine der abgewiesenen Dateien liegt in OneDrive.
- `onedrive_write_file` mit `base64` für `x.pdf` → Fehler `… (code: use_direct_upload)`, nichts angelegt; mit `text`
  (`notiz.md`) Vorschau, Code, angelegt (102 B).
- `onedrive_download`: Markdown (UTF-8) und CSV (Windows-1252) mit richtigen Umlauten.
- Audit-Log: nur neue Namen (`onedrive_upload_local_file`, `onedrive_write_file`, `upload_endpoint`), Fehlercodes
  wie oben; der 404 ohne offenes Token wird nicht protokolliert (wie vorgesehen).
- Beobachtung: Beim `type_not_allowed`-Eintrag steht als Pfad nur der Zielordner (die Prüfung vor dem Lesen des
  Bodys kennt den Namen im Audit-Aufruf nicht), bei `macros_not_allowed`/`type_mismatch` der volle Pfad. Nur das
  Protokoll ist betroffen; korrigiert in 1.3.1 (D53).

## D53 – Pfad im Audit-Log bei Abweisung vor dem Lesen (1.3.1)
Auftrag des Nutzers nach dem Live-Test von 1.3.0 (2026-12-05, Beobachtung im Nachtrag zu D51/D52).
- **Befund:** Fehler, die der Upload-Endpunkt vor dem Lesen des Bodys erkennt (Token bleibt gültig), trugen im Audit-Log
  nur den Zielordner als Pfad; Fehler nach dem Lesen (`macros_not_allowed`, `type_mismatch`, Graph-Fehler) den vollen
  Pfad.
- **Korrektur:** `UploadError` trägt optional den geprüften Namen (`name`). `parse_filename` setzt ihn bei
  `type_not_allowed` (Name gültig, nur die Art nicht erlaubt), die Größenprüfung bei `too_large`; der Audit-Eintrag nennt
  dann `<Zielordner>/<Name>`. Bei `filename_missing`/`invalid_filename` bleibt der Zielordner: Ein ungültiger Name
  gehört nicht ins Protokoll.
- **Version:** 1.3.1 (Korrektur, keine Änderung an Optionen oder Entry-Daten).
