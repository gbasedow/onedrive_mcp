# Release anlegen (von Hand, D35)

Releases legt der Nutzer selbst an – das erste als 1.0.0 nach dem Live-Test von `onedrive_restore` (M7, D42). Bis dahin installieren HACS und
Marketplace den neuesten Commit von `main`; die angezeigte „Version" ist dann ein Commit-Hash.

Wichtig aus der Marketplace-Doku
([Releases and updates](https://contributors.home-assistant.io/marketplace/guides/releases/)):

- Die Version ist der Tag des neuesten **veröffentlichten GitHub-Releases**. Ein Tag allein genügt nicht.
- Die Version in `manifest.json` soll dem Tag entsprechen. Deshalb Tags **ohne** „v“: `1.0.0`, nicht `v1.0.0`.
- Der Text des Releases erscheint in Home Assistant als Änderungshinweis der Update-Entität. Was Nutzer vorher tun
  müssen (z. B. geänderte Optionen, neu einrichten), gehört an den Anfang.
- `homeassistant` in `hacs.json` wird erst mit Releases geprüft: Nutzer mit älterem HA bekommen das Release nicht
  angeboten.
- Bei Repositories, die als Link/benutzerdefiniert hinzugefügt wurden, fragt der Marketplace etwa alle 48 Stunden bei
  GitHub nach Updates; ein neues Release kann also bis dahin unsichtbar sein.
- Ältere Releases nicht löschen: Nutzer können darüber auf frühere Versionen zurück.

## Vorher prüfen

1. Der Pull Request mit dem Versionssprung ist auf `main` gemergt.
2. Auf `main` sind „Tests" und „Validate" grün (Actions-Tab).
3. `custom_components/onedrive_mcp/manifest.json` und `pyproject.toml` tragen die neue Version (prüft die CI).
4. `CHANGELOG.md` hat einen Abschnitt `## [X.Y.Z] - Datum` (prüft die CI).
5. `hacs.json` → `homeassistant` passt (höchstens die getestete Version, prüft die CI).

## Anlegen in GitHub

1. Repository → **Releases** → **Draft a new release**.
2. **Choose a tag** → `X.Y.Z` eingeben (ohne „v“) → **Create new tag on publish**; Ziel (**Target**): `main`.
3. **Release title**: `X.Y.Z`.
4. **Beschreibung**: den Abschnitt `## [X.Y.Z]` aus `CHANGELOG.md` einfügen (ohne die Überschrift selbst).
5. Eine Vorabversion (zum Testen) als **Set as a pre-release** markieren; Nutzer bekommen sie nur mit eingeschaltetem
   Schalter „Pre-release" für dieses Repository. Sonst **Set as the latest release**.
6. **Publish release**.

Alternativ mit der GitHub-CLI (im Repo-Verzeichnis, Abschnitt vorher in `notes.md` speichern):

```bash
gh release create X.Y.Z --target main --title X.Y.Z --notes-file notes.md
```

## Danach

- In Home Assistant erscheint das Update unter *Einstellungen* bei den Updates (Marketplace) bzw. in HACS; nach dem
  Installieren eines Updates Home Assistant neu starten (der Marketplace legt dafür eine Reparatur mit Neustart-Knopf an).
- Für den Katalog (Auffinden ohne Link) ist das Icon seit 0.6.0 vorhanden (`brand/icon.png`, D42), und die HACS-Prüfung
  läuft seit 1.0.0 ohne `ignore: brands` (OFFENE-PUNKTE 10) – siehe [Get into the catalog](https://contributors.home-assistant.io/marketplace/guides/catalog/).
