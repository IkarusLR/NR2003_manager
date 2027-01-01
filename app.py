import base64
import ctypes
import io
import json
import os
import queue
import re
import shutil
import sqlite3
import sys
from html.parser import HTMLParser
from pathlib import Path
import subprocess
import threading
import tempfile
import time
from datetime import datetime
import webview
from PIL import Image
import webbrowser

ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("nr2003.manager.app")

BASE_DIR = (
    Path(sys.executable).parent
    if getattr(sys, "frozen", False)
    else Path(__file__).parent
)
BUNDLE_DIR = Path(getattr(sys, "_MEIPASS", BASE_DIR))
ASSETS_DIR = BUNDLE_DIR / "assets"
if not ASSETS_DIR.is_dir():
    ASSETS_DIR = BASE_DIR / "assets"
DATA_DIR = BASE_DIR / "data"
SEASONS_FILE = DATA_DIR / "seasons.json"
SETTINGS_FILE = DATA_DIR / "settings.json"
TRANSLATE_FILE = ASSETS_DIR / "translate.json"
POINTS_SYSTEM_FILE = ASSETS_DIR / "database" / "NASCAR_Points_System.json"
SERIES_CALENDAR_DB = ASSETS_DIR / "database" / "series_calendar.db"
SERIES_NAMES_FILE = ASSETS_DIR / "database" / "series_names.json"
DATA_DIR.mkdir(parents=True, exist_ok=True)
TELEMETRY_LOG_FILE = DATA_DIR / "telemetry_log.json"
TRACK_ISOLATE_STATE_FILE = DATA_DIR / "tracks_isolate_state.json"
TRACK_BACKUP_SUFFIX = ".nr2003mgr_bak"
BRIDGE_READY_TIMEOUT = 3.0
TELEMETRY_BRIDGE_EXE = BUNDLE_DIR / "papytelem_bridge.exe"
if not TELEMETRY_BRIDGE_EXE.is_file():
    TELEMETRY_BRIDGE_EXE = BASE_DIR / "papytelem_bridge.exe"


def read_json_data(path, expected_type):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return expected_type()
    if not isinstance(data, expected_type):
        raise ValueError(f"Invalid data in {path.name}")
    if path == SEASONS_FILE and any(not isinstance(season, dict) for season in data.values()):
        raise ValueError(f"Invalid season in {path.name}")
    if expected_type is list and any(not isinstance(entry, dict) for entry in data):
        raise ValueError(f"Invalid entry in {path.name}")
    return data


def replace_file(path, write):
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    temporary = Path(name)
    try:
        with os.fdopen(fd, "wb") as stream:
            write(stream)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def write_json_data(path, data, *, backup=False):
    payload = json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")
    if backup and path.exists():
        read_json_data(path, type(data))
        with path.open("rb") as previous:
            replace_file(path.with_suffix(".json.bak"), lambda out: shutil.copyfileobj(previous, out))
    replace_file(path, lambda out: out.write(payload))


def bridge_is_ready(process):
    result = queue.Queue(maxsize=1)

    def read_ready():
        try:
            message = json.loads(process.stdout.readline())
            result.put(isinstance(message, dict) and message.get("type") == "ready")
        except (OSError, ValueError):
            result.put(False)

    threading.Thread(target=read_ready, daemon=True).start()
    try:
        return result.get(timeout=BRIDGE_READY_TIMEOUT)
    except queue.Empty:
        return False


def strip_ini_comments(value: str) -> str:
    return value.split(";", 1)[0].strip()


def read_nr2003_ini(path: Path) -> dict[str, dict[str, str]]:
    """Lê arquivos INI do NR2003 tolerando espaços nos nomes das seções e comentários ';'."""
    sections: dict[str, dict[str, str]] = {}
    current_section = None

    with open(path, "r", encoding="cp1252", errors="replace") as f:
        for raw_line in f:
            line = raw_line.strip()
            if not line or line.startswith(";"):
                continue

            if line.startswith("[") and line.endswith("]"):
                current_section = line[1:-1].strip()
                sections.setdefault(current_section, {})
                continue

            if current_section is not None and "=" in line:
                key, val = line.split("=", 1)
                sections[current_section][key.strip()] = strip_ini_comments(val)

    return sections


CAR_MAKE_MANUFACTURERS = {
    "0": "Chevrolet",
    "1": "Dodge",
    "2": "Ford",
    "3": "Pontiac",
}


def parse_car_file(car_path: Path) -> dict[str, str]:
    """Extrai a seção [Driver] de um arquivo .car binário do NR2003."""
    info = {
        "file": car_path.name,
        "car_number": "",
        "first_name": "",
        "last_name": "",
        "full_name": car_path.stem,
        "sponsor": "",
        "team_name": "",
        "car_make": "",
        "manufacturer": "",
    }

    if not car_path.exists():
        return info

    try:
        data = car_path.read_bytes()
        start = data.find(b"[Driver]")
        if start == -1:
            start = data.find(b"INIC")
        end = data.find(b"XETC", start if start != -1 else 0)

        if start == -1:
            return info

        chunk = data[start : end if end != -1 else start + 4096].decode(
            "cp1252", errors="ignore"
        )

        in_driver = False
        for raw_line in chunk.splitlines():
            line = raw_line.strip()
            if not line:
                continue
            if line.startswith("[") and line.endswith("]"):
                in_driver = line[1:-1].strip().lower() == "driver"
                continue
            if in_driver and "=" in line:
                k, v = line.split("=", 1)
                k = k.strip().lower()
                v = v.strip()
                if k in ("car_number", "first_name", "last_name", "sponsor", "team_name", "car_make"):
                    info[k] = v

        info["manufacturer"] = CAR_MAKE_MANUFACTURERS.get(info["car_make"].strip(), "")

        full_name = f"{info['first_name']} {info['last_name']}".strip()
        if full_name:
            info["full_name"] = full_name
    except Exception:
        pass

    return info


class NR2003ResultsParser(HTMLParser):
    """Lê todas as sessões e metadados do HTML exportado pelo NR2003 (tolerando <TR> sem </TR>)."""

    def __init__(self):
        super().__init__()
        self.meta: dict[str, str] = {}
        self.race_stats: dict[str, str] = {}
        self.sessions: list[dict] = []

        self._current_section = "HEADER"
        self._in_h3 = False
        self._h3_parts: list[str] = []

        self._in_table = False
        self._in_row = False
        self._in_cell = False
        self._current_table: list[list[str]] = []
        self._current_row: list[str] = []
        self._cell_parts: list[str] = []
        self._last_session_obj: dict | None = None

    def _flush_row(self):
        if self._in_row and any(c for c in self._current_row):
            self._current_table.append(self._current_row)
        self._current_row = []
        self._in_row = False

    def _flush_cell(self):
        if self._in_cell:
            text = re.sub(r"\s+", " ", "".join(self._cell_parts)).strip()
            self._current_row.append(text)
            self._cell_parts = []
            self._in_cell = False

    def handle_starttag(self, tag, attrs):
        t = tag.lower()
        if t == "h3":
            self._in_h3 = True
            self._h3_parts = []
        elif t == "table":
            self._in_table = True
            self._current_table = []
        elif t == "tr" and self._in_table:
            self._flush_cell()
            self._flush_row()
            self._in_row = True
            self._current_row = []
        elif t in ("td", "th") and self._in_table:
            self._flush_cell()
            if not self._in_row:
                self._in_row = True
                self._current_row = []
            self._in_cell = True
            self._cell_parts = []

    def handle_endtag(self, tag):
        t = tag.lower()
        if t == "h3" and self._in_h3:
            text = re.sub(r"\s+", " ", "".join(self._h3_parts)).strip()
            self._in_h3 = False
            self._process_h3(text)
        elif t in ("td", "th") and self._in_cell:
            self._flush_cell()
        elif t == "tr" and self._in_row:
            self._flush_cell()
            self._flush_row()
        elif t == "table" and self._in_table:
            self._flush_cell()
            self._flush_row()
            self._in_table = False

            headers = self._current_table[0] if self._current_table else []
            rows = self._current_table[1:] if len(self._current_table) > 1 else []
            session_obj = {
                "name": self._current_section,
                "headers": headers,
                "rows": rows,
                "weather": "",
            }
            self.sessions.append(session_obj)
            self._last_session_obj = session_obj

    def handle_data(self, data):
        if self._in_h3:
            self._h3_parts.append(data)
        elif self._in_cell:
            self._cell_parts.append(data)

    def _process_h3(self, text: str):
        if not text or text.upper() == "OFFICIAL STANDINGS":
            return

        if text.startswith("Track:"):
            self.meta["track"] = text.split(":", 1)[1].strip()
        elif text.startswith("Date:"):
            self.meta["date"] = text.split(":", 1)[1].strip()
        elif text.startswith("Session:"):
            self._current_section = text.split(":", 1)[1].strip()
        elif text.upper() == "PENALTIES":
            self._current_section = "Penalties"
        elif text.startswith("Weather:"):
            val = text.split(":", 1)[1].strip()
            if self._last_session_obj is not None:
                self._last_session_obj["weather"] = val
            if self._current_section == "Race":
                self.race_stats["Weather"] = val
        elif ":" in text:
            k, v = text.split(":", 1)
            self.race_stats[k.strip()] = v.strip()


def _safe_int(val: str) -> int:
    cleaned = re.sub(r"[^\d-]", "", str(val))
    try:
        return int(cleaned)
    except ValueError:
        return 0


def _normalize_range(label: str) -> str:
    return (label or "").replace("–", "-").replace("—", "-").strip()


def load_points_system(year_range: str = "1949-2003") -> dict:
    """Carrega a tabela de pontuação do NASCAR_Points_System.json."""
    if not POINTS_SYSTEM_FILE.is_file():
        return {}
    try:
        systems = json.loads(POINTS_SYSTEM_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}

    target = _normalize_range(year_range)
    for item in systems:
        if _normalize_range(item.get("year_range", "")) == target:
            return item
    return systems[0] if systems else {}


def _ordinal_key(pos: int) -> str:
    """Converte 1 -> '1st', 2 -> '2nd', 3 -> '3rd', 4 -> '4th', 21 -> '21st', etc."""
    if 10 <= (pos % 100) <= 20:
        suffix = "th"
    else:
        suffix = {1: "st", 2: "nd", 3: "rd"}.get(pos % 10, "th")
    return f"{pos}{suffix}"


def calculate_race_points(standings_rows: list[dict], year_range: str = "1949-2003") -> list[dict]:
    """
    Calcula os pontos para cada linha da corrida.
    Cada item de standings_rows deve ter ao menos: {"finish": int, "laps_led": int}.
    Retorna a mesma lista preenchida com "points" e "led_most": bool.
    """
    rule = load_points_system(year_range)
    pos_map = rule.get("points_by_position", {})
    bonus = rule.get("bonus_points", {})

    pts_lead_lap = int(bonus.get("lead_a_lap", 0))
    pts_lead_most = int(bonus.get("lead_the_most_laps", 0))
    pts_win = int(bonus.get("win_the_race", 0))

    max_led = max((int(r.get("laps_led", 0) or 0) for r in standings_rows), default=0)

    for r in standings_rows:
        pos = int(r.get("finish", 0) or 0)
        led = int(r.get("laps_led", 0) or 0)

        pts = int(pos_map.get(_ordinal_key(pos), 0))
        if pos == 1:
            pts += pts_win
        if led > 0:
            pts += pts_lead_lap
        if max_led > 0 and led == max_led:
            pts += pts_lead_most
            r["led_most"] = True
        else:
            r["led_most"] = False

        r["points"] = pts

    return standings_rows

def load_series_names_table() -> dict:
    """Carrega a tabela de nomes oficiais por tipo de série e ano."""
    if not SERIES_NAMES_FILE.is_file():
        return {}
    try:
        data = json.loads(SERIES_NAMES_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def get_official_series_name(series_type: str, year: int) -> str:
    """Retorna o nome oficial da série para o tipo (cup/noaps/truck) e ano informados."""
    table = load_series_names_table()
    entries = table.get((series_type or "").strip().lower(), [])
    for item in entries:
        try:
            start_y = int(item.get("start_year", 0))
            end_y = int(item.get("end_year", 9999))
            if start_y <= year <= end_y:
                return str(item.get("name", "")).strip()
        except (TypeError, ValueError):
            continue
    return ""


def _normalize_track_name(name: str) -> str:
    cleaned = re.sub(r"[®™]", "", name or "")
    cleaned = re.sub(r"\s+", " ", cleaned).strip().lower()
    return cleaned


def _connect_calendar_db() -> sqlite3.Connection:
    conn = sqlite3.connect(str(SERIES_CALENDAR_DB))
    conn.row_factory = sqlite3.Row
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS track_aliases (
            db_track TEXT PRIMARY KEY,
            track_dir TEXT NOT NULL
        )
        """
    )
    return conn


def _short_key_from_parts(first_name: str, last_name: str) -> str:
    fn = first_name.strip().lower()
    ln = last_name.strip().lower()
    if fn and ln:
        return f"{fn[0]} {ln}"
    return ln or fn


def _has_nr2003_exe(folder: Path) -> bool:
    if not folder.exists() or not folder.is_dir():
        return False
    return any(p.is_file() and p.name.lower() == "nr2003.exe" for p in folder.iterdir())


def _rename_with_short_retry(src: Path, dst: Path, attempts: int = 5, delay: float = 0.15) -> None:
    """Renomeia arquivo tolerando bloqueios transitórios do Windows (PermissionError)."""
    last_error = None
    for attempt in range(attempts):
        try:
            src.rename(dst)
            return
        except PermissionError as e:
            last_error = e
            if attempt < attempts - 1:
                time.sleep(delay)
    if last_error is not None:
        raise last_error


def _unlink_with_short_retry(path: Path, attempts: int = 5, delay: float = 0.15) -> None:
    last_error = None
    for attempt in range(attempts):
        try:
            path.unlink()
            return
        except PermissionError as e:
            last_error = e
            if attempt < attempts - 1:
                time.sleep(delay)
    if last_error is not None:
        raise last_error


def parse_race_html_file(html_path: Path) -> dict:
    content = html_path.read_text(encoding="cp1252", errors="replace")
    parser = NR2003ResultsParser()
    parser.feed(content)
    return {
        "filename": html_path.name,
        "path": str(html_path),
        "meta": parser.meta,
        "race_stats": parser.race_stats,
        "sessions": parser.sessions,
    }


def compute_standings(races: list[dict]) -> list[dict]:
    """Soma os resultados da sessão Race de todos os HTMLs importados na temporada."""
    totals: dict[str, dict] = {}

    for race in races:
        race_session = next(
            (s for s in race.get("sessions", []) if s.get("name", "").lower() == "race"),
            None,
        )
        if not race_session or not race_session.get("rows"):
            continue

        headers = [h.upper() for h in race_session.get("headers", [])]
        f_idx = headers.index("F") if "F" in headers else -1
        s_idx = headers.index("S") if "S" in headers else -1
        num_idx = headers.index("#") if "#" in headers else -1
        drv_idx = headers.index("DRIVER") if "DRIVER" in headers else -1
        laps_idx = headers.index("LAPS") if "LAPS" in headers else -1
        led_idx = headers.index("LED") if "LED" in headers else -1
        pts_idx = headers.index("POINTS") if "POINTS" in headers else -1

        if drv_idx == -1:
            continue

        for row in race_session["rows"]:
            if drv_idx >= len(row):
                continue
            driver = row[drv_idx].strip()
            if not driver:
                continue

            key = driver.lower()
            entry = totals.setdefault(
                key,
                {
                    "driver": driver,
                    "car_number": "",
                    "races": 0,
                    "points": 0,
                    "wins": 0,
                    "top5": 0,
                    "top10": 0,
                    "poles": 0,
                    "laps": 0,
                    "laps_led": 0,
                },
            )

            if num_idx != -1 and num_idx < len(row):
                entry["car_number"] = row[num_idx].strip()

            entry["races"] += 1

            if pts_idx != -1 and pts_idx < len(row):
                entry["points"] += _safe_int(row[pts_idx])
            if laps_idx != -1 and laps_idx < len(row):
                entry["laps"] += _safe_int(row[laps_idx])
            if led_idx != -1 and led_idx < len(row):
                entry["laps_led"] += _safe_int(row[led_idx])

            if f_idx != -1 and f_idx < len(row):
                finish = _safe_int(row[f_idx])
                if finish == 1:
                    entry["wins"] += 1
                if 1 <= finish <= 5:
                    entry["top5"] += 1
                if 1 <= finish <= 10:
                    entry["top10"] += 1

            if s_idx != -1 and s_idx < len(row):
                start = _safe_int(row[s_idx])
                if start == 1:
                    entry["poles"] += 1

    standings = sorted(
        totals.values(),
        key=lambda x: (
            -x["points"],
            -x["wins"],
            -x["top5"],
            -x["top10"],
            -x["laps_led"],
            x["driver"].lower(),
        ),
    )

    leader_pts = standings[0]["points"] if standings else 0
    for pos, item in enumerate(standings, start=1):
        item["pos"] = pos
        item["gap"] = 0 if pos == 1 else item["points"] - leader_pts

    return standings


class Api:
    def __init__(self):
        self._window = None
        self._unreadable_files = set()
        self._telemetry_lock = threading.RLock()
        self._launch_lock = threading.Lock()
        self._game_warning = None
        self._settings: dict = self._load_settings_disk()
        self._game_dir: Path | None = None
        self._seasons: dict[str, dict] = self._load_seasons_disk()
        self._game_proc = None
        self._bridge_proc = None
        self._monitor_thread = None
        self._game_running = False
        self._active_launch_meta = None
        self._recovered_tracks = False

        saved_dir = self._settings.get("game_dir", "")
        if saved_dir:
            p = Path(saved_dir)
            if _has_nr2003_exe(p):
                self._game_dir = p

        # Recupera track.ini isolados por uma execução anterior que não encerrou o finally.
        manifest_tracks_dir = self._get_tracks_dir_from_manifest()
        if TRACK_ISOLATE_STATE_FILE.exists():
            restore_result = self._restore_track_inis_from_manifest()
            self._recovered_tracks = restore_result["restored"] > 0
            if not restore_result.get("ok"):
                print(f"[NR2003 Manager] Aviso ao restaurar pistas: {restore_result}")
        tracks_dir = manifest_tracks_dir or (
            (self._game_dir / "tracks") if self._game_dir else None
        )
        if tracks_dir:
            if self._recover_orphan_track_backups(tracks_dir) > 0:
                self._recovered_tracks = True

    def _get_tracks_dir_from_manifest(self) -> Path | None:
        if not TRACK_ISOLATE_STATE_FILE.exists():
            return None
        try:
            manifest = json.loads(TRACK_ISOLATE_STATE_FILE.read_text(encoding="utf-8"))
            if isinstance(manifest, dict):
                tracks_dir = str(manifest.get("tracks_dir", "") or "").strip()
                if tracks_dir:
                    return Path(tracks_dir)
        except Exception:
            pass
        return None

    def _restore_track_inis_from_manifest(self) -> dict:
        """Restaura os track.ini renomeados conforme o manifesto, com fallback seguro."""
        result = {"ok": True, "restored": 0, "removed_duplicates": 0, "errors": []}
        if not TRACK_ISOLATE_STATE_FILE.exists():
            return result

        try:
            manifest = json.loads(TRACK_ISOLATE_STATE_FILE.read_text(encoding="utf-8"))
        except Exception as e:
            result["ok"] = False
            result["errors"].append(f"Manifesto inválido: {e}")
            return result

        if not isinstance(manifest, dict):
            result["ok"] = False
            result["errors"].append("Manifesto inválido: estrutura inesperada.")
            return result

        renamed = manifest.get("renamed", [])
        if not isinstance(renamed, list):
            result["ok"] = False
            result["errors"].append("Manifesto inválido: campo 'renamed' não é uma lista.")
            return result

        for item in renamed:
            if not isinstance(item, dict):
                result["ok"] = False
                result["errors"].append("Entrada inválida no manifesto.")
                continue
            original_raw = str(item.get("original", "") or "").strip()
            backup_raw = str(item.get("backup", "") or "").strip()
            if not original_raw or not backup_raw:
                result["ok"] = False
                result["errors"].append("Caminhos ausentes no manifesto.")
                continue
            original = Path(original_raw)
            backup = Path(backup_raw)
            try:
                backup_exists = backup.exists()
                original_exists = original.exists()
                if backup_exists and not original_exists:
                    _rename_with_short_retry(backup, original)
                    result["restored"] += 1
                elif backup_exists and original_exists:
                    # Mantém o original; só remove o backup se for duplicado idêntico (órfão).
                    try:
                        same_content = (
                            backup.stat().st_size == original.stat().st_size
                            and backup.read_bytes() == original.read_bytes()
                        )
                        if same_content:
                            _unlink_with_short_retry(backup)
                            result["removed_duplicates"] += 1
                        else:
                            raise ValueError(f"Backup difere do original: {backup}")
                    except Exception as e:
                        result["ok"] = False
                        result["errors"].append(str(e))
                elif not backup_exists and not original_exists:
                    result["ok"] = False
                    result["errors"].append(f"Backup ausente no manifesto: {backup}")
            except Exception as e:
                result["ok"] = False
                result["errors"].append(f"Falha ao restaurar {original}: {e}")

        if result["ok"]:
            try:
                _unlink_with_short_retry(TRACK_ISOLATE_STATE_FILE)
            except Exception as e:
                result["ok"] = False
                result["errors"].append(f"Falha ao remover manifesto: {e}")
        return result

    def _recover_orphan_track_backups(self, tracks_dir: Path, errors=None) -> int:
        """Fallback: restaura track.ini.nr2003mgr_bak sem track.ini correspondente."""
        restored = 0
        if not tracks_dir or not tracks_dir.is_dir():
            return restored
        backup_name = f"track.ini{TRACK_BACKUP_SUFFIX}"
        try:
            subdirs = sorted(tracks_dir.iterdir(), key=lambda p: p.name.lower())
        except OSError as e:
            if errors is not None:
                errors.append(str(e))
            return restored
        for d in subdirs:
            if not d.is_dir():
                continue
            original = d / "track.ini"
            backup = d / backup_name
            if backup.is_file() and not original.exists():
                try:
                    _rename_with_short_retry(backup, original)
                    restored += 1
                except Exception as e:
                    print(f"[NR2003 Manager] Falha ao restaurar backup órfão {backup}: {e}")
                    if errors is not None:
                        errors.append(str(e))
        return restored

    def _isolate_tracks_for_race(
        self,
        tracks_dir: Path,
        target_track_dir: str,
        game_pid: int | None = None,
    ) -> dict:
        """Renomeia apenas track.ini das outras pistas para isolar a pista alvo."""
        result = {
            "ok": False,
            "renamed": [],
            "skipped": [],
            "errors": [],
            "target_track_dir": target_track_dir,
        }
        clean_target = str(target_track_dir or "").strip()
        if (
            not clean_target
            or Path(clean_target).name != clean_target
            or clean_target in {".", ".."}
        ):
            result["error"] = "Pasta da pista alvo inválida."
            return result

        target_ini = tracks_dir / clean_target / "track.ini"
        if not target_ini.is_file():
            result["error"] = f"track.ini não encontrado na pista alvo '{clean_target}'."
            return result

        # Limpa sobras de isolamentos anteriores antes de renomear.
        previous = self._restore_track_inis_from_manifest()
        if not previous["ok"]:
            result["errors"].extend(previous["errors"])
            return result
        self._recover_orphan_track_backups(tracks_dir)

        backup_name = f"track.ini{TRACK_BACKUP_SUFFIX}"
        try:
            subdirs = sorted(tracks_dir.iterdir(), key=lambda p: p.name.lower())
        except Exception as e:
            result["error"] = f"Falha ao listar a pasta de pistas: {e}"
            return result

        planned = []
        for d in subdirs:
            if not d.is_dir() or d.name.casefold() == clean_target.casefold():
                continue
            original = d / "track.ini"
            backup = d / backup_name
            if backup.exists():
                result["errors"].append(f"Backup já existente: {backup}")
            elif original.is_file():
                planned.append({"original": str(original), "backup": str(backup)})

        if result["errors"]:
            return result

        manifest = {
            "tracks_dir": str(tracks_dir),
            "target_track_dir": clean_target,
            "created_at": datetime.now().isoformat(timespec="seconds"),
            "game_pid": game_pid,
            "renamed": planned,
        }
        try:
            write_json_data(TRACK_ISOLATE_STATE_FILE, manifest)
        except (OSError, ValueError) as e:
            result["errors"].append(f"Falha ao salvar manifesto: {e}")
            return result

        for item in planned:
            try:
                _rename_with_short_retry(Path(item["original"]), Path(item["backup"]))
                result["renamed"].append(item)
            except OSError as e:
                result["errors"].append(str(e))
                result["errors"].extend(self._restore_track_inis_from_manifest()["errors"])
                return result

        result["ok"] = True
        return result

    def restore_all_tracks(self):
        """Ação manual de emergência: restaura todos os track.ini isolados."""
        with self._launch_lock:
            if self._game_running:
                return {"error_code": "err_restore_running"}
            return self._restore_all_tracks()

    def _restore_all_tracks(self):
        manifest_tracks_dir = self._get_tracks_dir_from_manifest()
        manifest_result = self._restore_track_inis_from_manifest()
        tracks_dir = manifest_tracks_dir or (
            (self._game_dir / "tracks") if self._game_dir else None
        )
        restored = manifest_result["restored"]
        errors = manifest_result["errors"]
        if tracks_dir:
            restored += self._recover_orphan_track_backups(tracks_dir, errors)
        if errors:
            return {"ok": False, "restored": restored, "error_code": "err_restore_tracks", "errors": errors}
        return {"ok": True, "restored": restored}

    def minimize_window(self):
        if self._window:
            self._window.minimize()

    def toggle_maximize(self):
        if self._window:
            # Alterna entre maximizado e restaurado
            if getattr(self, "_is_max", False):
                self._window.restore()
                self._is_max = False
            else:
                self._window.maximize()
                self._is_max = True

    def close_window(self):
        if self._window:
            self._window.destroy()

    def set_window(self, window):
        self._window = window

    def open_url(self, url: str):
        if isinstance(url, str) and url.startswith(("https://", "http://")):
            webbrowser.open(url)

    def get_track_logo(self, track_dir: str) -> str:
        if (
            not isinstance(track_dir, str)
            or not track_dir
            or Path(track_dir).name != track_dir
            or track_dir in {".", ".."}
        ):
            raise ValueError("Nome da pasta da pista inválido.")

        logo_dir = ASSETS_DIR / "track_logo"
        logo_path = next(
            (
                logo_dir / f"{track_dir}{extension}"
                for extension in (".tga", ".png", ".jpg", ".jpeg", ".webp")
                if (logo_dir / f"{track_dir}{extension}").is_file()
            ),
            logo_dir / "default.png",
        )

        with Image.open(logo_path) as logo:
            png_data = io.BytesIO()
            logo.convert("RGBA").save(png_data, format="PNG")
        encoded_logo = base64.b64encode(png_data.getvalue()).decode("ascii")
        return f"data:image/png;base64,{encoded_logo}"

    def _load_settings_disk(self) -> dict:
        return self._load_user_data(SETTINGS_FILE, dict)

    def _save_settings_disk(self):
        self._save_user_data(SETTINGS_FILE, self._settings)

    def _load_seasons_disk(self) -> dict[str, dict]:
        return self._load_user_data(SEASONS_FILE, dict)

    def _save_seasons_disk(self):
        self._save_user_data(SEASONS_FILE, self._seasons)

    def _load_user_data(self, path, expected_type):
        try:
            return read_json_data(path, expected_type)
        except (OSError, ValueError) as error:
            self._unreadable_files.add(path)
            print(f"[NR2003 Manager] {path}: {error}")
            return expected_type()

    def _save_user_data(self, path, data):
        if path in self._unreadable_files and path != TELEMETRY_LOG_FILE:
            raise ValueError(f"Cannot save {path.name}: initial read failed")
        write_json_data(path, data, backup=True)

    def _get_track_ini_info(self, track_dir: str) -> dict[str, str]:
        """Lê track_name, track_length, max_starters e speed_limit_MPH do track.ini."""
        info = {
            "track_name": "",
            "track_length": "",
            "max_starters": "",
            "speed_limit_mph": "",
        }

        def _clean_track_name(name: str) -> str:
            cleaned = re.sub(r"[®™]", "", name or "")
            return re.sub(r"\s+", " ", cleaned).strip()

        if not self._game_dir or not track_dir:
            return info

        ini_path = self._game_dir / "tracks" / track_dir / "track.ini"
        if not ini_path.exists():
            return info

        try:
            data = read_nr2003_ini(ini_path)
            for sec_name, sec_vals in data.items():
                sec_low = sec_name.lower()
                if sec_low == "track":
                    for k, v in sec_vals.items():
                        k_low = k.lower()
                        if k_low == "track_name":
                            info["track_name"] = _clean_track_name(v)
                        elif k_low == "track_length":
                            info["track_length"] = v.strip()
                        elif k_low == "max_starters":
                            info["max_starters"] = v.strip()
                elif sec_low == "pit_lane_0":
                    for k, v in sec_vals.items():
                        if k.lower() == "speed_limit_mph":
                            val = v.strip()
                            # Remove ".0" quando for número inteiro (ex.: 35.0 -> 35)
                            try:
                                num = float(val)
                                info["speed_limit_mph"] = str(int(num)) if num.is_integer() else str(num)
                            except ValueError:
                                info["speed_limit_mph"] = val

            # Fallback caso track_name não esteja em [track]
            if not info["track_name"]:
                for sec_vals in data.values():
                    for k, v in sec_vals.items():
                        if k.lower() == "track_name":
                            info["track_name"] = _clean_track_name(v)
                            break
        except Exception:
            pass

        return info

    def _get_player_display_name(self, player_folder: str) -> str:
        if not self._game_dir or not player_folder:
            return player_folder or "-"
        ini_path = self._game_dir / "players" / player_folder / "player.ini"
        if not ini_path.exists():
            return player_folder
        ini = read_nr2003_ini(ini_path)
        personal = ini.get("Personal Information", {})
        first = personal.get("firstName", "").strip()
        last = personal.get("lastName", "").strip()
        return f"{first} {last}".strip() or player_folder

    def _get_series_display_name(self, series_folder: str) -> str:
        if not self._game_dir or not series_folder:
            return series_folder or "-"
        def_path = self._game_dir / "series" / series_folder / "series.def"
        if not def_path.exists():
            return series_folder
        def_ini = read_nr2003_ini(def_path)
        return def_ini.get("Series", {}).get("given_name", "").strip() or series_folder

    def _load_translations(self) -> dict:
        if TRANSLATE_FILE.exists():
            try:
                return json.loads(TRANSLATE_FILE.read_text(encoding="utf-8"))
            except Exception:
                return {}
        return {}

    def _translate(self, key: str, fallback: str) -> str:
        translations = self._load_translations()
        language = self._settings.get("language", "pt-BR")
        localized = translations.get(language) or translations.get("pt-BR", {})
        value = localized.get(key, fallback)
        return value if isinstance(value, str) else fallback

    def get_initial_state(self):
        """Retorna temporadas salvas, pasta do jogo, tema, idioma e última seleção."""
        game_data = self._scan_game_folder(self._game_dir) if self._game_dir else None
        last_season = self._settings.get("last_season", "")
        if last_season not in self._seasons:
            last_season = ""
        last_race = self._settings.get("last_race", "") if last_season else ""
        if last_season and last_race:
            race_exists = any(
                r.get("filename") == last_race
                for r in self._seasons[last_season].get("races", [])
            )
            if not race_exists:
                last_race = ""
        self._load_telemetry_log()
        return {
            "game": game_data,
            "seasons": [name for name in self._seasons.keys()],
            "last_season": last_season,
            "last_race": last_race,
            "theme": {
                "mode": self._settings.get("theme_mode", "dark"),
                "palette": self._settings.get("theme_palette", "nr2003"),
            },
            "language": self._settings.get("language", "pt-BR"),
            "translations": self._load_translations(),
            "recovered_tracks": bool(getattr(self, "_recovered_tracks", False)),
            "unreadable_files": sorted(path.name for path in self._unreadable_files),
        }

    def save_last_selection(self, season_name: str, race_filename: str = ""):
        self._settings["last_season"] = (season_name or "").strip()
        self._settings["last_race"] = (race_filename or "").strip()
        self._save_settings_disk()
        return {
            "last_season": self._settings["last_season"],
            "last_race": self._settings["last_race"],
        }

    def _load_telemetry_log(self) -> list[dict]:
        return self._load_user_data(TELEMETRY_LOG_FILE, list)

    @staticmethod
    def _race_winner(race: dict) -> dict:
        race_session = next(
            (s for s in race.get("sessions", []) if s.get("name", "").lower() == "race"),
            None,
        )
        if not race_session or not race_session.get("rows"):
            return {}
        headers = [h.upper() for h in race_session.get("headers", [])]
        f_idx = headers.index("F") if "F" in headers else -1
        drv_idx = headers.index("DRIVER") if "DRIVER" in headers else -1
        num_idx = headers.index("#") if "#" in headers else -1
        if f_idx == -1 or drv_idx == -1:
            return {}
        for row in race_session["rows"]:
            if f_idx >= len(row) or _safe_int(row[f_idx]) != 1:
                continue
            driver = row[drv_idx].strip() if drv_idx < len(row) else ""
            car_number = row[num_idx].strip() if num_idx != -1 and num_idx < len(row) else ""
            if driver:
                return {"driver": driver, "car_number": car_number}
        return {}

    @staticmethod
    def _race_display_date(race: dict) -> str:
        telemetry = race.get("telemetry") or {}
        started_at = str(telemetry.get("started_at", "")).strip()
        if started_at:
            try:
                dt = datetime.fromisoformat(started_at)
                return dt.strftime("%d/%m/%y - %H:%M")
            except Exception:
                pass

        html_path = str(race.get("path", "")).strip()
        if html_path:
            try:
                path = Path(html_path)
                if path.exists():
                    dt = datetime.fromtimestamp(path.stat().st_ctime)
                    return dt.strftime("%d/%m/%y - %H:%M")
            except Exception:
                pass

        return str(race.get("meta", {}).get("date", "-")).strip() or "-"

    def _save_telemetry_log(self, entries: list[dict]):
        self._save_user_data(TELEMETRY_LOG_FILE, entries)

    def _append_telemetry_run(self, run_data: dict):
        with self._telemetry_lock:
            entries = read_json_data(TELEMETRY_LOG_FILE, list)
            entries.append(run_data)
            self._save_telemetry_log(entries)

    def get_game_status(self):
        return {"running": self._game_running, "warning": self._game_warning}

    def launch_game(
        self,
        isolate_track: bool = False,
        target_track_dir: str = "",
        season_name: str = "",
        event_id: str = "",
    ):
        """Inicia o bridge de telemetria (se existir) antes do NR2003.exe e grava os tempos."""
        with self._launch_lock:
            return self._launch_game(isolate_track, target_track_dir, season_name, event_id)

    def _launch_game(self, isolate_track, target_track_dir, season_name, event_id):
        if not self._game_dir or not _has_nr2003_exe(self._game_dir):
            return {
                "error_code": "err_no_game_dir",
                "error": "Selecione a pasta do jogo antes de abrir o NR2003.",
            }

        if self._game_running:
            return {"running": True, "already_running": True}

        chosen_exe = self._get_effective_game_exe(self._game_dir)
        exe_path = self._game_dir / chosen_exe if chosen_exe else None
        if not exe_path or not exe_path.is_file():
            return {
                "error_code": "err_missing_nr2003_exe",
                "error": "Executável do jogo não encontrado na pasta selecionada.",
            }

        isolate_track = bool(isolate_track)
        if isolate_track:
            isolation = self._isolate_tracks_for_race(
                self._game_dir / "tracks",
                target_track_dir,
            )
            if not isolation.get("ok"):
                return {
                    "error_code": "err_track_isolate_failed",
                    "error": isolation.get("error")
                    or "Não foi possível isolar a pista selecionada.",
                    "details": isolation,
                }

        self._active_launch_meta = {
            "season_name": season_name,
            "event_id": event_id,
            "target_track_dir": target_track_dir,
            "isolated": isolate_track,
        }

        # 1) Se o bridge 32-bit existir, inicia ANTES do NR2003.exe (requisito do papytelemapp.h)
        bridge_proc = None
        bridge_failed = False
        if TELEMETRY_BRIDGE_EXE.exists():
            try:
                bridge_proc = subprocess.Popen(
                    [str(TELEMETRY_BRIDGE_EXE)],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    creationflags=subprocess.CREATE_NO_WINDOW,
                )
                bridge_failed = not bridge_is_ready(bridge_proc)
            except OSError:
                bridge_failed = True
            if bridge_failed and bridge_proc:
                try:
                    bridge_proc.terminate()
                    bridge_proc.wait(timeout=1)
                except (OSError, subprocess.TimeoutExpired):
                    pass
                bridge_proc = None

        # 2) Abre o jogo
        try:
            game_proc = subprocess.Popen(
                [str(exe_path)],
                cwd=str(self._game_dir),
            )
        except Exception as e:
            if bridge_proc:
                try:
                    bridge_proc.terminate()
                except OSError:
                    pass
            if isolate_track:
                self._restore_track_inis_from_manifest()
                self._recover_orphan_track_backups(self._game_dir / "tracks")
            self._active_launch_meta = None
            return {"error": f"Erro ao abrir o NR2003.exe: {e}"}

        self._game_proc = game_proc
        self._bridge_proc = bridge_proc
        self._game_warning = None
        self._game_running = True

        started_at = datetime.now().isoformat(timespec="seconds")
        self._monitor_thread = threading.Thread(
            target=self._monitor_game_session,
            args=(game_proc, bridge_proc, started_at),
            daemon=True,
        )
        self._monitor_thread.start()
        response = {"running": True, "has_bridge": bridge_proc is not None}
        if bridge_failed:
            response["warning"] = {"error_code": "warn_bridge_unavailable"}
        return response

    def _monitor_game_session(self, game_proc, bridge_proc, started_at: str):
        """Lê sessões emitidas em JSON pelo bridge e salva tudo em data/telemetry_log.json."""
        sessions_by_key: dict[str, dict] = {}
        start_dt = datetime.fromisoformat(started_at)

        def _reader_loop():
            if not bridge_proc or not bridge_proc.stdout:
                return
            for line in bridge_proc.stdout:
                line = line.strip()
                if not line:
                    continue
                try:
                    ev = json.loads(line)
                except Exception:
                    continue

                ev_type = ev.get("type")
                if ev_type not in ("session", "best_lap", "standings"):
                    continue

                s_key = f"{ev.get('track', '')}|{ev.get('session_num', 0)}|{ev.get('session_cookie', 0)}"
                session_entry = sessions_by_key.setdefault(
                    s_key,
                    {
                        "track": ev.get("track", ""),
                        "session_type": ev.get("session_type", "Unknown"),
                        "session_num": ev.get("session_num", 0),
                        "real_seconds": 0.0,
                        "sim_seconds": 0.0,
                        "best_laps": {},
                        "standings": None,
                    },
                )

                if ev_type == "session":
                    session_entry["track"] = ev.get("track", "")
                    session_entry["session_type"] = ev.get("session_type", "Unknown")
                    session_entry["session_num"] = ev.get("session_num", 0)
                    session_entry["real_seconds"] = round(float(ev.get("real_seconds", 0)), 1)
                    session_entry["sim_seconds"] = round(float(ev.get("sim_seconds", 0)), 1)
                elif ev_type == "best_lap":
                    car_num = str(ev.get("car_num", "")).strip()
                    lap_time = round(float(ev.get("best_lap", 0)), 3)
                    if car_num and lap_time > 0:
                        prev = session_entry["best_laps"].get(car_num)
                        if prev is None or lap_time < prev["best_lap"]:
                            session_entry["best_laps"][car_num] = {
                                "driver": ev.get("driver", ""),
                                "best_lap": lap_time,
                            }
                elif ev_type == "standings":
                    prev_st = session_entry.get("standings")
                    is_official = bool(ev.get("official"))
                    # Nunca sobrescreve um snapshot oficial com um não-oficial
                    if prev_st and prev_st.get("official") and not is_official:
                        continue
                    session_entry["track"] = ev.get("track", session_entry["track"])
                    session_entry["session_type"] = ev.get("session_type", session_entry["session_type"])
                    session_entry["session_num"] = ev.get("session_num", session_entry["session_num"])
                    session_entry["standings"] = {
                        "official": is_official,
                        "is_race": bool(ev.get("is_race")),
                        "laps_complete": int(ev.get("laps_complete", 0) or 0),
                        "average_lap": round(float(ev.get("average_lap", 0) or 0), 3),
                        "cautions": int(ev.get("cautions", 0) or 0),
                        "caution_laps": int(ev.get("caution_laps", 0) or 0),
                        "lead_changes": int(ev.get("lead_changes", 0) or 0),
                        "fastest_lap": ev.get("fastest_lap"),
                        "entries": ev.get("entries", []),
                    }

        reader = None
        if bridge_proc:
            reader = threading.Thread(target=_reader_loop, daemon=True)
            reader.start()

        try:
            game_proc.wait()
        finally:
            # Restaura os track.ini antes do fluxo pós-jogo/importação de telemetria.
            try:
                manifest_tracks_dir = self._get_tracks_dir_from_manifest()
                self._restore_track_inis_from_manifest()
                tracks_dir = manifest_tracks_dir or (
                    (self._game_dir / "tracks") if self._game_dir else None
                )
                if tracks_dir:
                    self._recover_orphan_track_backups(tracks_dir)
            except Exception as e:
                print(f"[NR2003 Manager] Erro ao restaurar pistas no fim da sessão: {e}")

            ended_at = datetime.now().isoformat(timespec="seconds")
            total_sec = round((datetime.now() - start_dt).total_seconds(), 1)

            if bridge_proc:
                try:
                    bridge_proc.terminate()
                    bridge_proc.wait(timeout=3)
                except Exception:
                    pass
            if reader:
                reader.join(timeout=2)

            run_record = {
                "id": f"run_{int(start_dt.timestamp())}",
                "started_at": started_at,
                "ended_at": ended_at,
                "total_game_seconds": total_sec,
                "sessions": list(sessions_by_key.values()),
                "used_in": "",
            }
            try:
                self._append_telemetry_run(run_record)
            except (OSError, ValueError) as error:
                print(f"[NR2003 Manager] {TELEMETRY_LOG_FILE}: {error}")
                try:
                    with tempfile.NamedTemporaryFile(
                        dir=TELEMETRY_LOG_FILE.parent, prefix="telemetry_recovery_",
                        suffix=".json", delete=False,
                    ) as recovery:
                        recovery.write(json.dumps([run_record], ensure_ascii=False).encode("utf-8"))
                        recovery.flush()
                        os.fsync(recovery.fileno())
                    self._game_warning = {
                        "error_code": "warn_telemetry_recovery",
                        "error_args": {"file": Path(recovery.name).name},
                    }
                except OSError as recovery_error:
                    print(f"[NR2003 Manager] {recovery_error}")
                    self._game_warning = {"error_code": "err_telemetry_save"}
            finally:
                self._game_proc = None
                self._bridge_proc = None
                self._active_launch_meta = None
                self._game_running = False

    def _match_telemetry_for_race(
        self, track_name: str, filename: str, html_path: Path | None, entries: list[dict]
    ) -> dict | None:
        """Encontra a telemetria usando a data de modificação do HTML (st_mtime) como critério principal."""
        if not entries:
            return None

        target_low = (track_name or "").strip().lower()
        html_dt = None
        if html_path and html_path.exists():
            try:
                html_dt = datetime.fromtimestamp(html_path.stat().st_mtime)
            except Exception:
                html_dt = None

        def _parse_iso(ts: str) -> datetime | None:
            try:
                return datetime.fromisoformat(ts)
            except Exception:
                return None

        def _matches_track(entry: dict) -> bool:
            if not target_low:
                return False
            tracks_in_run = [s.get("track", "").strip().lower() for s in entry.get("sessions", [])]
            return any(t and (t in target_low or target_low in t) for t in tracks_in_run)

        imported_ids = self._imported_telemetry_ids()
        available = [
            (i, e) for i, e in enumerate(entries)
            if not e.get("used_in") and e.get("id") not in imported_ids
        ]
        if not available:
            return None

        chosen_idx = -1

        if html_dt is not None:
            tolerance_sec = 300  # 5 min de margem antes/depois da sessão

            # 1) HTML salvo DENTRO da janela em que o jogo estava aberto (prioriza mesma pista)
            in_window_track = []
            in_window_any = []
            for i, e in available:
                s_dt = _parse_iso(e.get("started_at", ""))
                e_dt = _parse_iso(e.get("ended_at", "")) or s_dt
                if not s_dt or not e_dt:
                    continue
                if (s_dt.timestamp() - tolerance_sec) <= html_dt.timestamp() <= (e_dt.timestamp() + tolerance_sec):
                    dist = min(
                        abs((html_dt - s_dt).total_seconds()),
                        abs((html_dt - e_dt).total_seconds()),
                    )
                    if _matches_track(e):
                        in_window_track.append((dist, i))
                    else:
                        in_window_any.append((dist, i))

            if in_window_track:
                chosen_idx = min(in_window_track, key=lambda x: x[0])[1]
            elif in_window_any:
                chosen_idx = min(in_window_any, key=lambda x: x[0])[1]

            # 2) Se não caiu na janela exata, procura a mesma pista mais próxima (até 24h de diferença)
            if chosen_idx == -1 and target_low:
                max_diff_sec = 24 * 3600
                candidates = []
                for i, e in available:
                    if not _matches_track(e):
                        continue
                    e_dt = _parse_iso(e.get("ended_at", "")) or _parse_iso(e.get("started_at", ""))
                    if not e_dt:
                        continue
                    diff = abs((html_dt - e_dt).total_seconds())
                    if diff <= max_diff_sec:
                        candidates.append((diff, i))
                if candidates:
                    chosen_idx = min(candidates, key=lambda x: x[0])[1]

        # 3) Fallback: execução não usada mais recente da mesma pista (ou qualquer uma)
        if chosen_idx == -1:
            for i, e in reversed(available):
                if _matches_track(e):
                    chosen_idx = i
                    break

        if chosen_idx == -1:
            chosen_idx = available[-1][0]

        entries[chosen_idx]["used_in"] = filename
        return {
            "run_id": entries[chosen_idx].get("id", ""),
            "started_at": entries[chosen_idx].get("started_at", ""),
            "total_game_seconds": entries[chosen_idx].get("total_game_seconds", 0),
            "sessions": entries[chosen_idx].get("sessions", []),
        }

    def _build_race_from_telemetry_run(self, run_entry: dict, year_range: str = "1949-2003") -> dict:
        """Converte um run do telemetry_log.json para o mesmo formato retornado por parse_race_html_file()."""
        tel_sessions = run_entry.get("sessions", [])
        started_at = run_entry.get("started_at", "")
        run_id = run_entry.get("id", "telemetry")

        # Formata data no padrão curto MM/DD/YY (similar ao HTML do NR2003)
        date_str = started_at[:10]
        try:
            dt = datetime.fromisoformat(started_at)
            date_str = dt.strftime("%m/%d/%y")
        except Exception:
            pass

        # Descobre o diretório da pista pela sessão Race (ou primeira sessão disponível)
        race_tel = next(
            (s for s in tel_sessions if (s.get("session_type") or "").lower() == "race" and s.get("standings")),
            None,
        )
        track_dir = (race_tel or (tel_sessions[0] if tel_sessions else {})).get("track", "")
        track_info = self._get_track_ini_info(track_dir)
        track_name = track_info.get("track_name") or track_dir or "-"

        parsed_sessions: list[dict] = []
        race_stats: dict[str, str] = {}

        quali_tel = next(
            (
                session for session in tel_sessions
                if (session.get("session_type") or "").lower().startswith("qualif")
                and session.get("standings")
            ),
            None,
        )
        quali_pos_by_car = {}
        if quali_tel:
            for entry in quali_tel["standings"].get("entries", []):
                car_num = str(entry.get("car_num", "")).strip()
                if car_num:
                    quali_pos_by_car[car_num] = int(entry.get("pos", 0) or 0)

        for s in tel_sessions:
            st = s.get("standings")
            if not st or not st.get("entries"):
                continue

            s_type = (s.get("session_type") or "Session").strip()
            entries = sorted(st.get("entries", []), key=lambda x: int(x.get("pos", 999)))

            if s_type.lower() == "race":
                # Prepara linhas para calcular pontos pelo NASCAR_Points_System.json
                calc_rows = [
                    {
                        "finish": int(e.get("pos", 0) or 0),
                        "laps_led": int(e.get("laps_led", 0) or 0),
                        "entry": e,
                    }
                    for e in entries
                ]
                calculate_race_points(calc_rows, year_range=year_range)

                # Converte track_length do track.ini (ex.: "2.5 miles")
                length_miles = 0.0
                raw_len = track_info.get("track_length", "")
                m_len = re.search(r"([\d.]+)", raw_len)
                if m_len:
                    length_miles = float(m_len.group(1))

                avg_lap_sec = float(st.get("average_lap", 0) or 0)
                st_laps_complete = int(st.get("laps_complete", 0) or 0)
                leader_laps = max(
                    int(entries[0].get("lap", 0) or 0) if entries else 0,
                    st_laps_complete,
                )

                rows = []
                for cr in calc_rows:
                    e = cr["entry"]
                    pos = int(e.get("pos", 0) or 0)
                    car_num = str(e.get("car_num", "")).strip()
                    start_pos = quali_pos_by_car.get(car_num, 0) if quali_tel else 0
                    if start_pos <= 0:
                        start_pos = int(e.get("start_pos", 0) or 0)
                    if start_pos <= 0:
                        start_pos = pos
                    driver = str(e.get("driver", "")).strip()
                    laps_down = int(e.get("lap", 0) or 0)
                    laps = max(0, st_laps_complete - laps_down)
                    led = int(e.get("laps_led", 0) or 0)
                    status = str(e.get("status", "Running")).strip() or "Running"

                    # Reseta interval explicitamente para cada piloto
                    interval = "-"
                    if pos == 1:
                        if length_miles > 0 and avg_lap_sec > 0:
                            mph = (length_miles * 3600.0) / avg_lap_sec
                            interval = f"{mph:.3f}"
                        elif avg_lap_sec > 0:
                            interval = f"{avg_lap_sec:.3f}"
                        else:
                            interval = "0.000"
                    elif leader_laps > 0 and laps > 0 and laps < leader_laps:
                        interval = f"-{leader_laps - laps}L"
                    else:
                        t_diff = float(e.get("time", 0) or 0)
                        interval = f"-{t_diff:.3f}" if t_diff > 0 else "0.000"

                    led_str = f"{led}*" if cr.get("led_most") else str(led)
                    rows.append([
                        str(pos),
                        str(start_pos),
                        car_num,
                        driver,
                        interval,
                        str(laps),
                        led_str,
                        str(cr.get("points", 0)),
                        status,
                    ])

                parsed_sessions.append({
                    "name": "Race",
                    "headers": ["F", "S", "#", "DRIVER", "INTERVAL", "LAPS", "LED", "POINTS", "STATUS"],
                    "rows": rows,
                    "weather": "",
                })

                drivers_who_led = sum(1 for e in entries if int(e.get("laps_led", 0) or 0) > 0)
                race_stats["Caution Flags"] = f"{st.get('cautions', 0)} ({st.get('caution_laps', 0)} laps)"
                race_stats["Lead Changes"] = f"{st.get('lead_changes', 0)} ({drivers_who_led} driver{'s' if drivers_who_led != 1 else ''})"
            else:
                rows = []
                for e in entries:
                    t_val = float(e.get("time", 0) or 0)
                    rows.append([
                        str(e.get("pos", "")),
                        str(e.get("car_num", "")).strip(),
                        str(e.get("driver", "")).strip(),
                        f"{t_val:.3f}" if t_val > 0 else "-",
                    ])
                parsed_sessions.append({
                    "name": s_type,
                    "headers": ["P", "#", "DRIVER", "TIME"],
                    "rows": rows,
                    "weather": "",
                })

        filename = f"{run_id}_{track_dir or 'race'}.telem"
        return {
            "filename": filename,
            "path": "",
            "source": "telemetry",
            "meta": {
                "track": track_name,
                "track_dir": track_dir,
                "date": date_str,
            },
            "race_stats": race_stats,
            "sessions": parsed_sessions,
            "event_id": "",
            "telemetry": {
                "run_id": run_id,
                "started_at": started_at,
                "total_game_seconds": run_entry.get("total_game_seconds", 0),
                "sessions": tel_sessions,
            },
        }

    def _imported_telemetry_ids(self):
        return {
            run_id
            for season in self._seasons.values()
            for race in season.get("races", [])
            if (run_id := (race.get("telemetry") or {}).get("run_id"))
        }

    def get_pending_telemetry_runs(self):
        """Lista execuções salvas no telemetry_log.json que possuem standings de Race e ainda não foram importadas."""
        entries = self._load_telemetry_log()
        pending = []
        imported_ids = self._imported_telemetry_ids()
        for e in entries:
            if e.get("used_in") or e.get("id") in imported_ids:
                continue
            race_s = next(
                (s for s in e.get("sessions", []) if (s.get("session_type") or "").lower() == "race" and s.get("standings")),
                None,
            )
            if not race_s:
                continue
            track_dir = race_s.get("track", "")
            t_info = self._get_track_ini_info(track_dir)
            pending.append({
                "id": e.get("id", ""),
                "started_at": e.get("started_at", ""),
                "track_dir": track_dir,
                "track_name": t_info.get("track_name") or track_dir or "-",
                "laps_complete": race_s["standings"].get("laps_complete", 0),
                "official": bool(race_s["standings"].get("official")),
            })
        return {"runs": pending}

    def import_race_from_telemetry(self, season_name: str, run_id: str, year_range: str = "1949-2003"):
        """Converte um snapshot de telemetria em corrida da temporada e marca como usado."""
        with self._telemetry_lock:
            return self._import_race_from_telemetry(season_name, run_id, year_range)

    def _import_race_from_telemetry(self, season_name, run_id, year_range):
        if season_name not in self._seasons:
            return {
                "error_code": "err_season_required_import",
                "error": "Selecione ou crie uma temporada antes de importar.",
            }

        entries = self._load_telemetry_log()
        idx = next((i for i, e in enumerate(entries) if e.get("id") == run_id), -1)
        if idx == -1 or entries[idx].get("used_in") or run_id in self._imported_telemetry_ids():
            return {"error": "Registro de telemetria não encontrado."}

        parsed = self._build_race_from_telemetry_run(entries[idx], year_range=year_range)
        if not parsed.get("sessions"):
            return {"error": "Esta execução não contém dados de standings para importar."}

        races = self._seasons[season_name].get("races", [])
        if any(r["filename"].lower() == parsed["filename"].lower() for r in races):
            return {"error": "Esta corrida da telemetria já foi importada na temporada."}

        entries[idx]["used_in"] = parsed["filename"]
        details = self._commit_import(season_name, [parsed], entries)
        if details.get("error_code"):
            return details
        details["imported"] = [parsed["filename"]]
        details["imported_items"] = [{
            "filename": parsed["filename"],
            "track": parsed["meta"]["track"],
            "date": parsed["meta"]["date"],
        }]
        details["skipped"] = []
        return details

    def save_language(self, lang: str):
        self._settings["language"] = lang or "pt-BR"
        self._save_settings_disk()
        if self._window:
            title = self._translate("app_title", "Season & Race Results Manager")
            self._window.set_title(f"NR2k3 {title}")
        return {"language": self._settings["language"]}

    def save_theme(self, mode: str, palette: str):
        self._settings["theme_mode"] = "light" if mode == "light" else "dark"
        self._settings["theme_palette"] = palette or "graphite"
        self._save_settings_disk()
        return {
            "mode": self._settings["theme_mode"],
            "palette": self._settings["theme_palette"],
        }

    def _list_game_exes(self, folder: Path) -> list[str]:
        if not folder or not folder.exists():
            return []
        exes = [
            p.name for p in folder.iterdir()
            if p.is_file() and p.suffix.lower() == ".exe"
        ]
        # Coloca executáveis que começam com "nr2003" no topo
        exes.sort(key=lambda name: (0 if name.lower().startswith("nr2003") else 1, name.lower()))
        return exes

    def _get_effective_game_exe(self, folder: Path) -> str:
        exes = self._list_game_exes(folder)
        saved = (self._settings.get("game_exe") or "").strip()
        if saved:
            match = next((e for e in exes if e.lower() == saved.lower()), None)
            if match:
                return match
        default_exe = next((e for e in exes if e.lower() == "nr2003.exe"), None)
        return default_exe or (exes[0] if exes else "")

    def save_game_exe(self, exe_name: str):
        if not self._game_dir:
            return {"error_code": "err_no_game_dir", "error": "Pasta do jogo não definida."}
        clean = (exe_name or "").strip()
        if not clean or Path(clean).name != clean:
            return {"error": "Nome de executável inválido."}
        exe_path = self._game_dir / clean
        if not exe_path.is_file():
            return {"error": f"Executável '{clean}' não encontrado na pasta do jogo."}
        self._settings["game_exe"] = clean
        self._save_settings_disk()
        return {"game_exe": clean}

    def get_seasons_state(self):
        """Retorna apenas os nomes das temporadas salvas."""
        return {"seasons": [name for name in self._seasons.keys()]}

    def get_series_rosters(self, series_folder: str, player_folder: str = ""):
        """Lista os arquivos .lst disponíveis para uma série e indica o preferido do player."""
        if not self._game_dir or not series_folder:
            return {"rosters": [], "selected_roster": ""}

        cars_dir = self._game_dir / "series" / series_folder / "cars"
        rosters = []
        if cars_dir.exists():
            rosters = sorted([f.name for f in cars_dir.iterdir() if f.suffix.lower() == ".lst"])

        selected_roster = ""
        if player_folder:
            ini_path = self._game_dir / "players" / player_folder / "player.ini"
            if ini_path.exists():
                ini = read_nr2003_ini(ini_path)
                pref = ini.get(series_folder, {}).get("SelectedRoster", "").strip()
                if pref in rosters:
                    selected_roster = pref

        if not selected_roster and rosters:
            selected_roster = rosters[0]

        return {"rosters": rosters, "selected_roster": selected_roster}

    def _scan_game_tracks(self) -> list[dict]:
        """Escaneia todas as pastas em \\tracks que possuem track.ini."""
        tracks: list[dict] = []
        if not self._game_dir:
            return tracks
        tracks_dir = self._game_dir / "tracks"
        if not tracks_dir.exists():
            return tracks

        for d in sorted(tracks_dir.iterdir(), key=lambda p: p.name.lower()):
            if not d.is_dir() or not (d / "track.ini").is_file():
                continue
            info = self._get_track_ini_info(d.name)
            tracks.append({
                "track_dir": d.name,
                "track_name": info["track_name"] or d.name,
                "track_length": info["track_length"],
                "max_starters": info["max_starters"],
                "speed_limit_mph": info["speed_limit_mph"],
            })
        return tracks

    def get_season_builder_meta(self):
        """Retorna tabela de nomes de série e anos disponíveis no series_calendar.db."""
        series_names = load_series_names_table()
        available_years: dict[str, list[int]] = {}

        if SERIES_CALENDAR_DB.is_file():
            try:
                with _connect_calendar_db() as conn:
                    rows = conn.execute(
                        "SELECT DISTINCT series, year FROM races ORDER BY series ASC, year DESC"
                    ).fetchall()
                    for r in rows:
                        s_type = str(r["series"]).strip().lower()
                        available_years.setdefault(s_type, []).append(int(r["year"]))
            except Exception:
                pass

        points_systems = []
        points_systems_data = {}
        if POINTS_SYSTEM_FILE.is_file():
            try:
                raw_ps = json.loads(POINTS_SYSTEM_FILE.read_text(encoding="utf-8"))
                if isinstance(raw_ps, list):
                    for item in raw_ps:
                        yr = str(item.get("year_range", "")).strip()
                        if yr:
                            points_systems.append(yr)
                            points_systems_data[yr] = {
                                "points_by_position": item.get("points_by_position", {}),
                                "bonus_points": item.get("bonus_points", {}),
                            }
            except Exception:
                pass

        return {
            "series_types": ["cup", "noaps", "truck"],
            "series_names": series_names,
            "available_years": available_years,
            "points_systems": points_systems,
            "points_systems_data": points_systems_data,
        }

    def get_calendar_preview(self, series_type: str, year: int):
        """Carrega os eventos do banco para (series_type, year) e tenta vincular às pastas em \\tracks."""
        s_type = (series_type or "").strip().lower()
        try:
            year_int = int(year)
        except (TypeError, ValueError):
            year_int = 0

        official_name = get_official_series_name(s_type, year_int)
        suggested_name = f"{official_name} {year_int}".strip() if (official_name and year_int) else (f"{year_int}" if year_int else "")

        installed_tracks = self._scan_game_tracks()
        by_dir: dict[str, dict] = {t["track_dir"]: t for t in installed_tracks}
        by_dir_lower: dict[str, dict] = {t["track_dir"].lower(): t for t in installed_tracks}
        by_norm_name: dict[str, list[dict]] = {}
        for t in installed_tracks:
            norm = _normalize_track_name(t["track_name"])
            if norm:
                by_norm_name.setdefault(norm, []).append(t)

        aliases: dict[str, str] = {}
        db_rows = []
        if SERIES_CALENDAR_DB.is_file() and s_type and year_int:
            try:
                with _connect_calendar_db() as conn:
                    for a in conn.execute("SELECT db_track, track_dir FROM track_aliases").fetchall():
                        aliases[str(a["db_track"]).strip().lower()] = str(a["track_dir"]).strip()

                    db_rows = conn.execute(
                        """
                        SELECT id, year, month, day, date, series, race, track, laps
                        FROM races
                        WHERE LOWER(series) = ? AND year = ?
                        ORDER BY month ASC, day ASC, id ASC
                        """,
                        (s_type, year_int),
                    ).fetchall()
            except Exception as e:
                return {"error": f"Erro ao ler series_calendar.db: {e}"}

        def _pick_best_track(candidates: list[dict]) -> dict:
            # Prefere a pasta base (sem sufixo _night) e depois nome mais curto
            return sorted(
                candidates,
                key=lambda x: (1 if x["track_dir"].lower().endswith("_night") else 0, len(x["track_dir"]), x["track_dir"].lower()),
            )[0]

        events = []
        for row in db_rows:
            db_track = str(row["track"]).strip()
            db_track_low = db_track.lower()
            norm_db_track = _normalize_track_name(db_track)

            matched_track = None
            match_source = ""

            # 1) Alias salvo pelo usuário em track_aliases
            alias_dir = aliases.get(db_track_low, "")
            if alias_dir:
                if alias_dir in by_dir:
                    matched_track = by_dir[alias_dir]
                    match_source = "alias"
                elif alias_dir.lower() in by_dir_lower:
                    matched_track = by_dir_lower[alias_dir.lower()]
                    match_source = "alias"

            # 2) Correspondência exata (normalizada) com track_name do track.ini
            if not matched_track and norm_db_track in by_norm_name:
                matched_track = _pick_best_track(by_norm_name[norm_db_track])
                match_source = "track_name"

            # 3) Correspondência exata com o nome da pasta
            if not matched_track:
                slug = re.sub(r"[^a-z0-9]+", "_", norm_db_track).strip("_")
                if norm_db_track in by_dir_lower:
                    matched_track = by_dir_lower[norm_db_track]
                    match_source = "track_dir"
                elif slug and slug in by_dir_lower:
                    matched_track = by_dir_lower[slug]
                    match_source = "track_dir"

            events.append({
                "id": int(row["id"]),
                "year": int(row["year"]),
                "month": int(row["month"]),
                "day": int(row["day"]),
                "date": str(row["date"]),
                "series": str(row["series"]),
                "race": str(row["race"]).strip(),
                "track": db_track,
                "laps": int(row["laps"]),
                "track_dir": matched_track["track_dir"] if matched_track else "",
                "track_name": matched_track["track_name"] if matched_track else "",
                "track_length": matched_track["track_length"] if matched_track else "",
                "max_starters": matched_track["max_starters"] if matched_track else "",
                "speed_limit_mph": matched_track["speed_limit_mph"] if matched_track else "",
                "matched": bool(matched_track),
                "match_source": match_source,
            })

        return {
            "series_type": s_type,
            "year": year_int,
            "official_series_name": official_name,
            "suggested_name": suggested_name,
            "events": events,
            "installed_tracks": installed_tracks,
        }

    def save_track_alias(self, db_track: str, track_dir: str):
        """Grava o vínculo manual entre uma pista do .db e uma pasta em \\tracks."""
        clean_db_track = (db_track or "").strip()
        clean_dir = (track_dir or "").strip()
        if not clean_db_track or not clean_dir:
            return {"error": "Pista do banco e pasta do jogo são obrigatórias."}
        if not SERIES_CALENDAR_DB.is_file():
            return {"error": "Banco series_calendar.db não encontrado."}

        try:
            with _connect_calendar_db() as conn:
                conn.execute(
                    """
                    INSERT INTO track_aliases (db_track, track_dir)
                    VALUES (?, ?)
                    ON CONFLICT(db_track) DO UPDATE SET track_dir = excluded.track_dir
                    """,
                    (clean_db_track, clean_dir),
                )
                conn.commit()
        except Exception as e:
            return {"error": f"Erro ao salvar vínculo em track_aliases: {e}"}

        t_info = self._get_track_ini_info(clean_dir)
        return {
            "ok": True,
            "db_track": clean_db_track,
            "track_dir": clean_dir,
            "track_name": t_info["track_name"] or clean_dir,
            "track_length": t_info["track_length"],
            "max_starters": t_info["max_starters"],
            "speed_limit_mph": t_info["speed_limit_mph"],
        }

    def delete_track_alias(self, db_track: str):
        """Remove o vínculo manual de uma pista do .db em track_aliases."""
        clean_db_track = (db_track or "").strip()
        if not clean_db_track:
            return {"error": "Pista do banco é obrigatória."}
        if not SERIES_CALENDAR_DB.is_file():
            return {"error": "Banco series_calendar.db não encontrado."}

        try:
            with _connect_calendar_db() as conn:
                conn.execute(
                    "DELETE FROM track_aliases WHERE db_track = ?",
                    (clean_db_track,),
                )
                conn.commit()
        except Exception as e:
            return {"error": f"Erro ao remover vínculo em track_aliases: {e}"}

        return {"ok": True, "db_track": clean_db_track}

    def create_season(
        self,
        name: str,
        player_folder: str,
        series_folder: str,
        roster_file: str,
        year: int = 0,
        series_type: str = "",
        calendar: list | None = None,
        points_system: str = "",
    ):
        clean = (name or "").strip()
        if not self._game_dir:
            return {"error_code": "err_no_game_dir", "error": "Selecione a pasta do jogo antes de criar uma temporada."}
        if not clean:
            return {"error_code": "err_missing_season_name", "error": "Informe um nome para a temporada."}
        if clean in self._seasons:
            return {
                "error_code": "err_season_exists",
                "error": f'A temporada "{clean}" já existe.',
                "error_args": {"season": clean},
            }
        if not player_folder:
            return {
                "error_code": "err_missing_player",
                "error": "Selecione um jogador para a temporada.",
            }
        if not series_folder:
            return {
                "error_code": "err_missing_series",
                "error": "Selecione uma série para a temporada.",
            }
        if not roster_file:
            return {
                "error_code": "err_missing_roster",
                "error": "Selecione um roster (.lst) para a temporada.",
            }

        # Ordena estritamente por mês, dia e id do banco
        raw_calendar = calendar if isinstance(calendar, list) else []
        ordered_raw = sorted(
            raw_calendar,
            key=lambda ev: (
                int(ev.get("month", 0) or 0),
                int(ev.get("day", 0) or 0),
                int(ev.get("id", ev.get("db_id", 0)) or 0),
            ),
        )

        normalized_calendar = []
        for idx, ev in enumerate(ordered_raw, start=1):
            t_dir = str(ev.get("track_dir", "")).strip()
            t_info = self._get_track_ini_info(t_dir) if t_dir else {}
            normalized_calendar.append({
                "event": f"Event{idx}",
                "db_id": int(ev.get("id", ev.get("db_id", 0)) or 0),
                "day": str(ev.get("day", "")).strip(),
                "month": str(ev.get("month", "")).strip(),
                "date": str(ev.get("date", "")).strip(),
                "name": str(ev.get("name") or ev.get("race", "")).strip(),
                "laps": str(ev.get("laps", "")).strip(),
                "track_dir": t_dir,
                "db_track": str(ev.get("db_track") or ev.get("track", "")).strip(),
                "track_name": str(t_info.get("track_name") or ev.get("track_name") or ev.get("track", "")).strip(),
                "track_length": t_info.get("track_length", "") or str(ev.get("track_length", "")),
                "max_starters": t_info.get("max_starters", "") or str(ev.get("max_starters", "")),
                "speed_limit_mph": t_info.get("speed_limit_mph", "") or str(ev.get("speed_limit_mph", "")),
            })

        try:
            year_int = int(year or 0)
        except (TypeError, ValueError):
            year_int = 0

        self._seasons[clean] = {
            "player_folder": player_folder,
            "player_name": self._get_player_display_name(player_folder),
            "series_folder": series_folder,
            "series_name": self._get_series_display_name(series_folder),
            "roster_file": roster_file,
            "year": year_int,
            "series_type": (series_type or "").strip().lower(),
            "points_system": (points_system or "").strip() or "1949-2003",
            "calendar": normalized_calendar,
            "races": [],
        }
        self._save_seasons_disk()
        return self.get_season_details(clean)

    def delete_season(self, name: str):
        if name in self._seasons:
            del self._seasons[name]
            self._save_seasons_disk()
        return self.get_seasons_state()

    def get_season_details(self, name: str):
        if name not in self._seasons:
            return {
                "error_code": "err_season_not_found",
                "error": "Temporada não encontrada.",
            }

        s = self._seasons[name]
        races = s.get("races", [])
        player_folder = s.get("player_folder", "")
        series_folder = s.get("series_folder", "")

        season_times = {
            "practice": 0.0,
            "qualifying": 0.0,
            "race": 0.0,
            "total": 0.0,
        }
        for r in races:
            tel = r.get("telemetry") or {}
            tel_sessions = tel.get("sessions") or []
            for ts in tel_sessions:
                sec = float(ts.get("real_seconds") or ts.get("sim_seconds") or 0)
                s_type = (ts.get("session_type") or "").strip().lower()
                if s_type in ("practice", "testing"):
                    season_times["practice"] += sec
                elif s_type.startswith("qualif"):
                    season_times["qualifying"] += sec
                elif s_type == "race":
                    season_times["race"] += sec
                season_times["total"] += sec

        return {
            "name": name,
            "player_folder": player_folder,
            "player_name": s.get("player_name") or self._get_player_display_name(player_folder),
            "series_folder": series_folder,
            "series_name": s.get("series_name") or self._get_series_display_name(series_folder),
            "roster_file": s.get("roster_file", ""),
            "year": s.get("year", 0),
            "series_type": s.get("series_type", ""),
            "points_system": s.get("points_system", "1949-2003"),
            "calendar": s.get("calendar", []),
            "races": [
                {
                    "filename": r["filename"],
                    "path": r.get("path", ""),
                    "source": r.get("source", "html"),
                    "track": r.get("meta", {}).get("track", "-"),
                    "date": self._race_display_date(r),
                    "display_date": self._race_display_date(r),
                    "winner": self._race_winner(r).get("driver", ""),
                    "winner_car_number": self._race_winner(r).get("car_number", ""),
                    "event_id": r.get("event_id", ""),
                    "telemetry_run_id": (r.get("telemetry") or {}).get("run_id", ""),
                    "telemetry_started_at": (r.get("telemetry") or {}).get("started_at", ""),
                    "telemetry_seconds": (r.get("telemetry") or {}).get("total_game_seconds", 0),
                    "telemetry_sessions": list(dict.fromkeys(
                        ts.get("session_type", "")
                        for ts in ((r.get("telemetry") or {}).get("sessions") or [])
                        if ts.get("session_type")
                    )),
                }
                for r in races
            ],
            "standings": compute_standings(races),
            "season_times": season_times,
        }

    def import_race_html(self, season_name: str):
        """Abre diálogo para escolher um ou mais arquivos HTML para importar na temporada."""
        if season_name not in self._seasons:
            return {
                "error_code": "err_season_required_import",
                "error": "Selecione ou crie uma temporada antes de importar.",
            }

        initial_dir = ""
        if self._game_dir and (self._game_dir / "exports_imports").exists():
            initial_dir = str(self._game_dir / "exports_imports")
        elif self._game_dir:
            initial_dir = str(self._game_dir)

        result = self._window.create_file_dialog(
            webview.FileDialog.OPEN,
            directory=initial_dir,
            allow_multiple=True,
            file_types=(
                self._translate("file_type_html", "HTML Files (*.html;*.htm)"),
                self._translate("file_type_all", "All files (*.*)"),
            ),
        )
        if not result:
            return None

        with self._telemetry_lock:
            return self._import_html_files(season_name, result)

    def _import_html_files(self, season_name, paths):
        if season_name not in self._seasons:
            return {"error_code": "err_season_required_import"}
        races = self._seasons[season_name].get("races", [])
        existing_names = {r["filename"].lower() for r in races}
        parsed_races = []
        skipped = []

        for file_path in paths:
            p = Path(file_path)
            if p.name.lower() in existing_names:
                skipped.append(p.name)
                continue
            try:
                parsed = parse_race_html_file(p)
                if not any(
                    session["name"].lower() not in {"header", "penalties"} and session["rows"]
                    for session in parsed["sessions"]
                ):
                    raise ValueError("No NR2003 session results")
            except (OSError, ValueError) as error:
                print(f"[NR2003 Manager] {p}: {error}")
                return {"error_code": "err_import_html_batch", "error_args": {"file": p.name}}
            parsed["event_id"] = ""
            parsed_races.append(parsed)
            existing_names.add(p.name.lower())

        entries = self._load_telemetry_log() if parsed_races else []
        matched = False
        imported_items = []
        for parsed in parsed_races:
            telemetry_data = self._match_telemetry_for_race(
                parsed.get("meta", {}).get("track", ""),
                parsed["filename"],
                Path(parsed["path"]),
                entries,
            )
            if telemetry_data:
                parsed["telemetry"] = telemetry_data
                matched = True
            imported_items.append({
                "filename": parsed["filename"],
                "track": parsed.get("meta", {}).get("track", ""),
                "date": parsed.get("meta", {}).get("date", ""),
            })

        details = self._commit_import(season_name, parsed_races, entries if matched else None)
        if details.get("error_code"):
            return details
        details["imported"] = [race["filename"] for race in parsed_races]
        details["imported_items"] = imported_items
        details["skipped"] = skipped
        return details

    def _commit_import(self, season_name, parsed_races, entries):
        if not parsed_races:
            return self.get_season_details(season_name)
        season = self._seasons[season_name]
        updated = {**season, "races": [*season.get("races", []), *parsed_races]}
        try:
            self._save_user_data(SEASONS_FILE, {**self._seasons, season_name: updated})
        except (OSError, ValueError) as error:
            print(f"[NR2003 Manager] {SEASONS_FILE}: {error}")
            return {"error_code": "err_seasons_save"}
        self._seasons[season_name] = updated
        details = self.get_season_details(season_name)
        if entries is not None:
            try:
                self._save_telemetry_log(entries)
            except (OSError, ValueError) as error:
                print(f"[NR2003 Manager] {TELEMETRY_LOG_FILE}: {error}")
                details["warning"] = {"error_code": "warn_telemetry_link"}
        return details

    def get_driver_history(self, season_name: str, driver_key: str):
        """Retorna os resultados de todas as corridas da temporada para um piloto."""
        if season_name not in self._seasons:
            return {
                "error_code": "err_season_not_found",
                "error": "Temporada não encontrada.",
            }

        target = (driver_key or "").strip().lower()
        history = []

        for r in self._seasons[season_name].get("races", []):
            race_session = next(
                (s for s in r.get("sessions", []) if s.get("name", "").lower() == "race"),
                None,
            )
            if not race_session or not race_session.get("rows"):
                continue

            headers = [h.upper() for h in race_session.get("headers", [])]
            drv_idx = headers.index("DRIVER") if "DRIVER" in headers else -1
            if drv_idx == -1:
                continue

            f_idx = headers.index("F") if "F" in headers else -1
            s_idx = headers.index("S") if "S" in headers else -1
            num_idx = headers.index("#") if "#" in headers else -1
            laps_idx = headers.index("LAPS") if "LAPS" in headers else -1
            led_idx = headers.index("LED") if "LED" in headers else -1
            pts_idx = headers.index("POINTS") if "POINTS" in headers else -1
            status_idx = headers.index("STATUS") if "STATUS" in headers else -1

            for row in race_session["rows"]:
                if drv_idx >= len(row):
                    continue
                if row[drv_idx].strip().lower() != target:
                    continue

                history.append({
                    "filename": r.get("filename", ""),
                    "event_id": r.get("event_id", ""),
                    "track": r.get("meta", {}).get("track", "-"),
                    "date": self._race_display_date(r),
                    "car_number": row[num_idx].strip() if num_idx != -1 and num_idx < len(row) else "",
                    "start": row[s_idx].strip() if s_idx != -1 and s_idx < len(row) else "-",
                    "finish": row[f_idx].strip() if f_idx != -1 and f_idx < len(row) else "-",
                    "laps": row[laps_idx].strip() if laps_idx != -1 and laps_idx < len(row) else "-",
                    "led": row[led_idx].strip() if led_idx != -1 and led_idx < len(row) else "0",
                    "points": row[pts_idx].strip() if pts_idx != -1 and pts_idx < len(row) else "-",
                    "status": row[status_idx].strip() if status_idx != -1 and status_idx < len(row) else "-",
                })
                break

        return {"races": history}

    def assign_race_event(self, season_name: str, filename: str, event_id: str):
        if season_name not in self._seasons:
            return {
                "error_code": "err_season_not_found",
                "error": "Temporada não encontrada.",
            }

        races = self._seasons[season_name].get("races", [])
        target_race = next((r for r in races if r["filename"] == filename), None)
        if not target_race:
            return self.get_season_details(season_name)

        target_race["event_id"] = event_id or ""

        # Se este arquivo for um HTML (não .telem) e já existir uma entrada de telemetria
        # vinculada ao mesmo event_id, mescla a telemetria no HTML e remove a duplicata.
        if event_id and target_race.get("source") != "telemetry":
            telem_race = next(
                (
                    r for r in races
                    if r is not target_race
                    and r.get("event_id") == event_id
                    and r.get("source") == "telemetry"
                ),
                None,
            )
            if telem_race:
                # Preserva a telemetria (duração das sessões e melhores voltas)
                if telem_race.get("telemetry"):
                    target_race["telemetry"] = telem_race["telemetry"]

                    # Atualiza o used_in no telemetry_log.json para apontar para o HTML
                    run_id = telem_race["telemetry"].get("run_id")
                    if run_id:
                        with self._telemetry_lock:
                            entries = self._load_telemetry_log()
                            for entry in entries:
                                if entry.get("id") == run_id:
                                    entry["used_in"] = target_race["filename"]
                                    self._save_telemetry_log(entries)
                                    break

                # Remove a entrada .telem duplicada da temporada
                self._seasons[season_name]["races"] = [
                    r for r in races if r is not telem_race
                ]

        self._save_seasons_disk()
        return self.get_season_details(season_name)

    def remove_race_from_season(self, season_name: str, filename: str):
        if season_name not in self._seasons:
            return {
                "error_code": "err_season_not_found",
                "error": "Temporada não encontrada.",
            }
        races = self._seasons[season_name].get("races", [])
        self._seasons[season_name]["races"] = [
            r for r in races if r["filename"] != filename
        ]
        self._save_seasons_disk()
        return self.get_season_details(season_name)

    def get_imported_race(self, season_name: str, filename: str):
        if season_name not in self._seasons:
            return {
                "error_code": "err_season_not_found",
                "error": "Temporada não encontrada.",
            }
        race = next(
            (r for r in self._seasons[season_name].get("races", []) if r["filename"] == filename),
            None,
        )
        if not race:
            return {
                "error_code": "err_race_not_found",
                "error": "Corrida não encontrada nesta temporada.",
            }
        return {
            **race,
            "display_date": self._race_display_date(race),
        }

    def select_game_folder(self):
        """Abre diálogo e só aceita uma pasta que contenha 'NR2003.exe'."""
        result = self._window.create_file_dialog(webview.FileDialog.FOLDER)
        if not result:
            return None

        folder = Path(result[0])
        if not _has_nr2003_exe(folder):
            return {
                "error_code": "err_missing_nr2003_exe",
                "error": "A pasta selecionada não contém o arquivo 'NR2003.exe'. Escolha a pasta principal do jogo.",
            }

        self._game_dir = folder
        self._settings["game_dir"] = str(folder)
        self._save_settings_disk()
        return self._scan_game_folder(folder)

    def _scan_game_folder(self, folder: Path):
        players_dir = folder / "players"
        series_dir = folder / "series"

        players = []
        if players_dir.exists():
            for p in sorted(players_dir.iterdir()):
                ini_path = p / "player.ini"
                if p.is_dir() and ini_path.exists():
                    ini = read_nr2003_ini(ini_path)
                    personal = ini.get("Personal Information", {})
                    first = personal.get("firstName", "").strip()
                    last = personal.get("lastName", "").strip()
                    display_name = f"{first} {last}".strip() or p.name
                    players.append({"value": p.name, "label": display_name})

        series = []
        if series_dir.exists():
            for s in sorted(series_dir.iterdir()):
                def_path = s / "series.def"
                if s.is_dir() and def_path.exists():
                    def_ini = read_nr2003_ini(def_path)
                    given_name = def_ini.get("Series", {}).get("given_name", "").strip()
                    series.append({"value": s.name, "label": given_name or s.name})

        return {
            "game_dir": str(folder),
            "players": players,
            "series": series,
            "executables": self._list_game_exes(folder),
            "game_exe": self._get_effective_game_exe(folder),
        }

    def get_player_series_info(self, player_folder: str, series_folder: str):
        if not self._game_dir or not player_folder or not series_folder:
            return {}
        ini_path = self._game_dir / "players" / player_folder / "player.ini"
        if not ini_path.exists():
            return {}

        data = read_nr2003_ini(ini_path)
        personal = data.get("Personal Information", {})
        series_sec = data.get(series_folder, {})

        car_file = series_sec.get("SelectedCarFile", "")
        roster_file = series_sec.get("SelectedRoster", "")
        car_info = {}
        if car_file:
            car_path = self._game_dir / "series" / series_folder / "cars" / car_file
            car_info = parse_car_file(car_path)

        return {
            "player_full_name": f"{personal.get('firstName', '')} {personal.get('lastName', '')}".strip(),
            "selected_car_file": car_file,
            "selected_roster": roster_file,
            "car_info": car_info,
        }

    def load_series_data(self, series_folder: str, roster_override: str = "", season_name: str = ""):
        if not self._game_dir or not series_folder:
            return {
                "error_code": "err_game_series_not_defined",
                "error": "Pasta do jogo ou série não definida.",
            }

        s_dir = self._game_dir / "series" / series_folder
        def_path = s_dir / "series.def"
        cars_dir = s_dir / "cars"

        series_name = series_folder
        if def_path.exists():
            def_ini = read_nr2003_ini(def_path)
            series_name = def_ini.get("Series", {}).get("given_name", series_folder)

        season_info = {"name": "", "year": "", "numEvents": "0"}
        tracks = []

        if season_name and season_name in self._seasons:
            season_obj = self._seasons[season_name]
            saved_calendar = season_obj.get("calendar") or []
            season_info = {
                "name": season_name,
                "year": str(season_obj.get("year") or ""),
                "numEvents": str(len(saved_calendar)),
            }

            ordered = sorted(
                saved_calendar,
                key=lambda ev: (
                    int(ev.get("month", 0) or 0),
                    int(ev.get("day", 0) or 0),
                    int(ev.get("db_id", 0) or 0),
                ),
            )
            for idx, ev in enumerate(ordered, start=1):
                t_dir = ev.get("track_dir", "")
                t_info = self._get_track_ini_info(t_dir) if t_dir else {}
                tracks.append({
                    "event": ev.get("event") or f"Event{idx}",
                    "db_id": ev.get("db_id", 0),
                    "day": str(ev.get("day", "")),
                    "month": str(ev.get("month", "")),
                    "date": str(ev.get("date", "")),
                    "name": ev.get("name", ""),
                    "laps": str(ev.get("laps", "")),
                    "track_dir": t_dir,
                    "db_track": ev.get("db_track", ""),
                    "track_name": t_info.get("track_name") or ev.get("track_name") or ev.get("db_track", ""),
                    "track_length": t_info.get("track_length") or ev.get("track_length", ""),
                    "max_starters": t_info.get("max_starters") or ev.get("max_starters", ""),
                    "speed_limit_mph": t_info.get("speed_limit_mph") or ev.get("speed_limit_mph", ""),
                })

        lst_files = []
        if cars_dir.exists():
            lst_files = sorted([f.name for f in cars_dir.iterdir() if f.suffix.lower() == ".lst"])

        chosen_lst = roster_override if roster_override in lst_files else (lst_files[0] if lst_files else "")
        drivers = []
        by_num_and_short: dict[str, str] = {}
        by_short: dict[str, str] = {}
        by_num: dict[str, str] = {}

        if chosen_lst and cars_dir.exists():
            lst_path = cars_dir / chosen_lst
            with open(lst_path, "r", encoding="cp1252", errors="replace") as f:
                for raw_line in f:
                    line = raw_line.strip()
                    if line.startswith("+"):
                        car_filename = line[1:].strip()
                        car_info = parse_car_file(cars_dir / car_filename)
                        drivers.append(car_info)

                        full = car_info.get("full_name", "").strip()
                        num = car_info.get("car_number", "").strip()
                        short = _short_key_from_parts(
                            car_info.get("first_name", ""),
                            car_info.get("last_name", ""),
                        )
                        if full:
                            if num and short:
                                by_num_and_short[f"{num}|{short}"] = full
                            if short and short not in by_short:
                                by_short[short] = full
                            if num and num not in by_num:
                                by_num[num] = full

        return {
            "series_name": series_name,
            "season": season_info,
            "tracks": tracks,
            "lst_files": lst_files,
            "active_lst": chosen_lst,
            "drivers": drivers,
            "name_map": {
                "by_num_and_short": by_num_and_short,
                "by_short": by_short,
                "by_num": by_num,
            },
        }


if __name__ == "__main__":
    # Impede mais de uma instância do programa ao mesmo tempo
    _mutex = ctypes.windll.kernel32.CreateMutexW(None, False, "NR2003_Manager_SingleInstance")
    if ctypes.windll.kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
        sys.exit(0)

    api = Api()
    html_file = ASSETS_DIR / "index.html"
    icon_file = ASSETS_DIR / "nr2k3n.ico"

    win_w, win_h = 1640, 980

    # Calcula a posição central no monitor principal
    x = y = None
    if webview.screens:
        screen = webview.screens[0]
        x = max(0, int((screen.width - win_w) / 2))
        y = max(0, int((screen.height - win_h) / 2))

    window = webview.create_window(
        f"NR2k3 {api._translate('app_title', 'Season & Race Results Manager')}",
        url=str(html_file),
        js_api=api,
        width=win_w,
        height=win_h,
        x=x,
        y=y,
        min_size=(960, 620),
        frameless=True,
        easy_drag=False,
    )
    api.set_window(window)
    webview.start(icon=str(icon_file) if icon_file.exists() else None, debug=True)
