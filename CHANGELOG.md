# Changelog

Alle nennenswerten Änderungen an diesem Projekt werden hier dokumentiert.
Format angelehnt an [Keep a Changelog](https://keepachangelog.com/).

## [Unreleased]

### Hinzugefügt
- Projektgerüst: `manifest.json`, `const.py`, `__init__.py` (Platzhalter, noch nicht funktionsfähig)
- Planungsdokumente: `CLAUDE.md`, `SPEC.md`, `docs/DECISIONS.md`, `docs/OFFENE-PUNKTE.md`, `docs/START-PROMPT.md`
- `hacs.json`, `.gitignore`, `LICENSE` (MIT)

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
