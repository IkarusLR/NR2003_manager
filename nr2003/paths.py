import sys
from pathlib import Path


BASE_DIR = (
    Path(sys.executable).parent
    if getattr(sys, "frozen", False)
    else Path(__file__).resolve().parents[1]
)
BUNDLE_DIR = Path(getattr(sys, "_MEIPASS", BASE_DIR))
ASSETS_DIR = BUNDLE_DIR / "assets"
if not ASSETS_DIR.is_dir():
    ASSETS_DIR = BASE_DIR / "assets"
DATA_DIR = BASE_DIR / "data"
TRANSLATE_FILE = ASSETS_DIR / "translate.json"
POINTS_SYSTEM_FILE = ASSETS_DIR / "database" / "NASCAR_Points_System.json"
SERIES_CALENDAR_DB = ASSETS_DIR / "database" / "series_calendar.db"
SERIES_NAMES_FILE = ASSETS_DIR / "database" / "series_names.json"
TELEMETRY_BRIDGE_EXE = BUNDLE_DIR / "papytelem_bridge.exe"
if not TELEMETRY_BRIDGE_EXE.is_file():
    TELEMETRY_BRIDGE_EXE = BASE_DIR / "papytelem_bridge.exe"
