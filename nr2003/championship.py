import json
from datetime import datetime
from pathlib import Path

from .parsers import _safe_int
from .paths import POINTS_SYSTEM_FILE, SERIES_NAMES_FILE


def _normalize_range(label: str) -> str:
    return (label or "").replace("–", "-").replace("—", "-").strip()


def _read_points_systems() -> list[dict]:
    try:
        data = json.loads(POINTS_SYSTEM_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [item for item in data if isinstance(item, dict)] if isinstance(data, list) else []


def points_system_metadata() -> tuple[list[str], dict]:
    ranges = []
    rules = {}
    for item in _read_points_systems():
        year_range = str(item.get("year_range", "")).strip()
        if year_range:
            ranges.append(year_range)
            rules[year_range] = {
                "points_by_position": item.get("points_by_position", {}),
                "bonus_points": item.get("bonus_points", {}),
            }
    return ranges, rules


def load_points_system(year_range: str = "1949-2003") -> dict:
    """Carrega a tabela de pontuação do NASCAR_Points_System.json."""
    systems = _read_points_systems()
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


def race_winner(race: dict) -> dict:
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


def race_display_date(race: dict) -> str:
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
