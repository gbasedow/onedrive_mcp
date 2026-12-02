# Konzept: Direkt-Upload von der Arbeitsumgebung zu OneDrive/Obsidian

Entstanden im Chat mit Claude (Dezember 2026), als Vorarbeit für einen eigenen
Meilenstein in diesem Repo. Vollständiges Dokument (mit Diagramm) auch unter
<https://claude.ai/artifact/DwFTL4dXNEMTyXUf3DhaUa>.

## Ziel

Heute läuft ein Datei-Upload (z. B. ein fotografierter Beleg) aus der
Arbeitsumgebung über den OneDrive-MCP-Server, indem der Dateiinhalt als
Base64-Text durch den Chat geschickt wird. Bei Bildern ab etwa 30–150 KB
Base64-Größe schneiden sowohl Bash- als auch Read-Werkzeuge der Chat-Umgebung
den Text zuverlässig, aber unbemerkt ab, sodass der Upload fehlschlägt oder
beschädigte Dateien erzeugt.

Die Bedienung soll sich für den Nutzer dabei nicht ändern: Foto aufnehmen, im
Chat senden, einen Satz dazu wie "lade das nach Obsidian hoch" – unabhängig
davon, ob er vom Smartphone, Browser oder Notebook aus arbeitet, und ohne dass
ein eigenes Gerät dafür laufen muss.

Dieses Konzept beschreibt einen Upload-Weg, bei dem die Datei nie als Text
durch den Chat-Verlauf muss, sondern direkt von der Arbeitsumgebung zu
OneDrive gelangt.

## Architektur-Überblick

```
   Chat              MCP-Server           Home Assistant         OneDrive
(Foto + Prompt) ──▶ (fordert Token  ──▶ (Upload-Endpoint)  ──▶ (Obsidian-Ordner)
                      an)                      │
                                                ▼
                                          Zwischenspeicher
                                        (kurz, dann gelöscht)
```

Der MCP-Server (läuft separat, erreichbar über Nabu Casa) kann nicht selbst
auf Dateien in der Arbeitsumgebung zugreifen – die beiden sind getrennte
Systeme. Darum braucht es einen Umweg: Der MCP-Server stellt der
Arbeitsumgebung eine kurzlebige Upload-Adresse zur Verfügung, die
Arbeitsumgebung schickt die Datei per HTTPS direkt dorthin (an Home
Assistant), und von dort geht sie sofort weiter zu OneDrive. Der Dateiinhalt
läuft zu keinem Zeitpunkt als Text durch den Chat-Verlauf.

## Komponenten im Detail

1. **Neues MCP-Tool** (z. B. `onedrive_request_upload_token`): Claude ruft es
   auf, bevor die Datei geschickt wird. Es erzeugt ein einmalig gültiges,
   zeitlich begrenztes Token und gibt die Upload-Adresse plus Zielpfad
   zurück. Claude übergibt dabei den gewünschten Zielordner (z. B.
   `Obsidian/Attachments`).
2. **Neuer HTTP-Upload-Endpoint in Home Assistant** (über Nabu Casa von außen
   erreichbar): nimmt eine Datei nur mit gültigem Token entgegen. Ohne
   gültiges Token lehnt er jede Anfrage ab, ohne Details preiszugeben.
3. **Zwischenspeicher im Dateisystem von Home Assistant**: Der Endpunkt legt
   die Datei kurz in einem eigenen Unterordner ab (z. B. unter dem
   Konfigurationsverzeichnis). Von dort lädt die bestehende
   OneDrive-Integration sie sofort zu OneDrive hoch und löscht die lokale
   Kopie danach wieder – die Datei liegt dort nur Sekunden.
4. **Zielpfad-Parameter mit Ordner-Allowlist**: Der Zielordner wird als
   Parameter übergeben, ist aber auf konfigurierte Basisordner beschränkt
   (z. B. `Obsidian/...`). Der Pfad wird gegen Tricks wie `../` geprüft,
   damit kein Upload außerhalb der erlaubten Bereiche landet. Existiert die
   Zieldatei schon, wird standardmäßig nicht überschrieben, sondern ein
   neuer Name vergeben – außer es wird ausdrücklich verlangt.

## Sicherheit

- **Einmal-Token mit kurzer Laufzeit** (z. B. Standard 5 Minuten): ist das
  wichtigste Schutzelement. Ohne gültiges, noch nicht verbrauchtes Token
  nimmt der Endpunkt gar nichts entgegen – ein erratenes Token ist praktisch
  ausgeschlossen. Nach dem ersten Gebrauch verfällt es sofort.
- **Dateigrößen- und Dateityp-Grenzen**: nur Bilder und PDFs, bis zu einer
  konfigurierten maximalen Größe (ein Handyfoto passt problemlos).
- **Erlaubte Zielordner statt freier Pfadwahl**: nur konfigurierte
  Basisordner (z. B. `Obsidian`) sind erreichbar, mit Prüfung gegen
  Pfad-Tricks.
- **Kein Overwrite als Standard**: bestehende Dateien werden nicht
  stillschweigend ersetzt.
- **Nur HTTPS**, kein Zugriff auf die übrige Home-Assistant-Oberfläche über
  diesen Endpunkt.
- **Protokollierung**: jeder Upload wird geloggt, damit sich später
  nachvollziehen lässt, was wann angekommen ist.
- Der Endpunkt lässt sich darüber hinaus auch **ganz abschalten**, sodass er
  gar nicht erreichbar ist, und bei Bedarf wieder einschalten – als weitere
  Konfigurationsoption.

Offen bleibt als strengere Option, den Endpunkt nur kurz nach Ausgabe eines
Tokens aktiv zu schalten statt dauerhaft – das ist aufwendiger und bringt
gegenüber dem Einmal-Token wenig zusätzliche Sicherheit.

## Konfiguration

Alle Werte liegen als Einstellungen der Home-Assistant-Integration, mit
strengen Standardwerten zum Start – lockerbar, wenn es im Alltag klemmt:

| Einstellung | Standardwert | Zweck |
| --- | --- | --- |
| Token-Gültigkeit | 5 Minuten | Zeitfenster, in dem ein ausgestelltes Token verwendet werden kann |
| Max. Dateigröße | z. B. 20 MB | verhindert übergroße oder missbräuchliche Uploads |
| Erlaubte Dateitypen | Bild, PDF | schließt ausführbare oder sonstige Dateien aus |
| Erlaubte Basisordner | `Obsidian` | begrenzt, wohin überhaupt hochgeladen werden kann |
| Endpoint-Modus | dauerhaft aktiv (nur Token schützt) oder komplett deaktiviert | Alternative: nur kurz nach Token-Ausgabe aktiv (strenger, aufwendiger) |
| Zwischenspeicher nach Upload | sofort löschen | Alternative: als Sicherungskopie behalten |

## Nötige Freigaben

Genau zwei Dinge müssen einmalig eingerichtet werden:

1. **Capabilities-Domain-Freigabe**: In den claude.ai-Einstellungen unter
   Capabilities muss die eigene Nabu-Casa-Domain (also die Adresse, unter der
   der Home-Assistant-Server von außen erreichbar ist) für die
   Arbeitsumgebung freigegeben werden. Ein Test aus der Arbeitsumgebung hat
   bestätigt, dass derzeit auch große, bekannte Adressen wie
   `graph.microsoft.com` oder `google.com` ohne diese Freigabe abgewiesen
   werden – nur die freigegebene Domain würde erreichbar. Diese Freigabe ist
   bereits eingerichtet (die eigene Nabu-Casa-Domain steht in den
   Capabilities-Einstellungen).
2. **Erreichbarkeit des MCP-Servers**: Der MCP-Server ist bereits dauerhaft
   von außen erreichbar (sonst könnte Claude ihn gar nicht nutzen). Neu kommt
   nur der eine Upload-Endpunkt hinzu, der ohne gültiges Token praktisch
   wertlos ist.

## Ablauf

Aus Nutzersicht ändert sich nichts: Foto aufnehmen, im Chat senden, sagen,
dass es nach Obsidian soll – von jedem Gerät aus.

Technisch dahinter:

1. Claude erhält das Foto in der Arbeitsumgebung und bereitet es wie bisher
   auf (Zuschnitt, Kontrast, als JPEG).
2. Claude ruft das neue MCP-Tool auf und bekommt eine einmalige, kurzlebige
   Upload-Adresse samt Zielordner zurück.
3. Die Arbeitsumgebung schickt die fertige JPEG-Datei per HTTPS direkt an
   diese Adresse (den Endpunkt in Home Assistant) – nicht durch den Chat.
4. Der Endpunkt prüft das Token, legt die Datei kurz im Zwischenspeicher ab
   und lädt sie sofort zu OneDrive in den Zielordner hoch; die lokale Kopie
   wird danach gelöscht.
5. Claude legt wie gehabt die Notiz mit Zusammenfassung, Tags und Einbettung
   der Datei an – dieser Schritt bleibt unverändert.

## Offene Punkte

- **Nabu-Casa-Routing**: ob Nabu Casa beliebige Endpunkte der eigenen
  Home-Assistant-Integration nach außen durchreicht oder nur bestimmte, feste
  Wege – muss beim Bauen geprüft werden.
- **Größenlimits von Nabu Casa**: mögliche Obergrenzen für Uploads über
  diesen Weg sind noch nicht bekannt; ein Handyfoto sollte aber ohne Probleme
  passen.
- **Zwischenspeicher nach Erfolg**: ob die temporäre Kopie im
  Home-Assistant-Dateisystem als Sicherung aufbewahrt oder sofort gelöscht
  wird, ist eine offene Entscheidung (siehe Konfiguration).
