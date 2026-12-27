# NR2k3 Season Manager

## Repository overview

This is a Windows desktop application for organizing NASCAR Racing 2003 seasons and importing race-result HTML exports.

- `app.py` is the monolithic Python application: NR2003 file parsing, season persistence, standings calculation, game launch/telemetry orchestration, and the `pywebview` JavaScript API.
- `assets/index.html`, `assets/css/app.css`, and `assets/js/app.js` implement the desktop UI as plain HTML/CSS/JavaScript. There is no frontend framework or bundler.
- `assets/translate.json` contains the UI translations for Portuguese (BR), English (US), Spanish, Chinese, Hindi, Arabic, and French.
- `data/settings.json` and `data/seasons.json` are runtime data files; they are intentionally ignored by Git. Their shapes are also used by the application as the persisted on-disk format.
- `cpp/papytelem_bridge.cpp` emits JSON lines for NR2003 shared-memory telemetry. `papytelem_bridge.exe` is the prebuilt bridge bundled with the app.
- `NR2k3SeasonManager.spec` is the PyInstaller configuration. It bundles `assets/` and `papytelem_bridge.exe`, and creates a windowed (`console=False`) executable.

## Build and run

Run this application on Windows in a Python environment:

```powershell
py -m venv .venv
.venv\Scripts\Activate.ps1
py -m pip install -r requirements.txt
py app.py
```

The app requires Windows APIs and an installed/configured NR2003 directory for full functionality.

Build the distributable with PyInstaller:

```powershell
py -m pip install pyinstaller
py -m PyInstaller --clean --noconfirm NR2k3SeasonManager.spec
```

The spec writes the packaged app under `dist/`. `build/` and `dist/` are generated directories and are ignored by Git.

No automated test suite, lint configuration, or formatter configuration is currently present. There is therefore no repository-defined single-test command.

## Architecture and integration boundaries

- Runtime paths switch between source and frozen/PyInstaller layouts:
  - Source mode uses `app.py`'s directory as `BASE_DIR`.
  - Frozen mode uses `sys.executable` as `BASE_DIR` and `_MEIPASS` as `BUNDLE_DIR`.
  - Assets and bundled files are resolved through `ASSETS_DIR` and `BUNDLE_DIR` fallbacks.
- The frontend initializes only after `pywebviewready`, then calls methods exposed by `Api` on `window.pywebview.api`.
- `Api` is the complete bridge between the UI and NR2003. Public methods on `Api` are callable from JavaScript; keep method names and return dictionaries compatible with their existing frontend calls.
- The UI persists settings and seasons through JSON files under `data/`. Preserve JSON keys and nested race/telemetry structures when changing import or standings logic.
- NR2003 folders are read directly from the configured game directory:
  - Player data comes from `players/<folder>/player.ini`.
  - Series data comes from `series/<folder>/series.def`, `2003season.ini`, and `series/<folder>/cars/*.lst`.
  - Track metadata comes from `tracks/<trackDirectory>/track.ini`.
  - Car metadata is extracted from binary `.car` files under the selected series `cars/` directory.
- NR2003 INI text is commonly encoded as Windows-1252. Use `read_nr2003_ini()` for semicolon-comment-tolerant INI parsing and cp1252 with replacement for NR2003 text/binary metadata.
- Imported race files are parsed by `NR2003ResultsParser` and stored in season race records. Race standings aggregate the session named `Race` and identify finishes, starts, points, laps, laps led, and wins from table headers.
- Telemetry is process-oriented: the app starts `papytelem_bridge.exe` before NR2003, reads newline-delimited JSON from its stdout, and associates emitted sessions with imported races. Telemetry runs are appended to `data/telemetry_log.json`.

## Code conventions

- Keep runtime user-facing errors as dictionaries with `error_code` and `error` keys, where possible; the frontend uses these keys to localize messages.
- Add translatable UI text to `assets/translate.json` and use the JavaScript `t()`, `tf()`, or `tSession()` helpers rather than hardcoding frontend labels.
- Frontend API calls use `await window.pywebview.api.<method>(...)`; update both `app.py` and `assets/js/app.js` when changing a bridge method's signature or return shape.
- Preserve case-insensitive matching and NR2003-specific fallbacks in parsers. HTML exports can have malformed or missing closing tags, and INI files may contain comments or inconsistent section names.
- Race and session names are often compared case-insensitively. Driver matching relies on normalized lowercase names, car numbers, and short-name fallbacks.
- Use `Path` for filesystem access and account for spaces and user-selected paths in the Windows NR2003 installation.
- Do not assume `build/` or `dist/` is source; the tracked executable and PyInstaller metadata may be stale snapshots.
