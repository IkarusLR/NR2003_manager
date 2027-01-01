import re
from pathlib import Path

from .parsers import parse_car_file, read_nr2003_ini


def has_nr2003_exe(folder: Path) -> bool:
    if not folder.exists() or not folder.is_dir():
        return False
    return any(p.is_file() and p.name.lower() == "nr2003.exe" for p in folder.iterdir())


def read_track_info(game_dir: Path | None, track_dir: str) -> dict[str, str]:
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

    if not game_dir or not track_dir:
        return info

    ini_path = game_dir / "tracks" / track_dir / "track.ini"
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


def read_player_name(game_dir: Path | None, player_folder: str) -> str:
    if not game_dir or not player_folder:
        return player_folder or "-"
    ini_path = game_dir / "players" / player_folder / "player.ini"
    if not ini_path.exists():
        return player_folder
    ini = read_nr2003_ini(ini_path)
    personal = ini.get("Personal Information", {})
    first = personal.get("firstName", "").strip()
    last = personal.get("lastName", "").strip()
    return f"{first} {last}".strip() or player_folder


def read_series_name(game_dir: Path | None, series_folder: str) -> str:
    if not game_dir or not series_folder:
        return series_folder or "-"
    def_path = game_dir / "series" / series_folder / "series.def"
    if not def_path.exists():
        return series_folder
    def_ini = read_nr2003_ini(def_path)
    return def_ini.get("Series", {}).get("given_name", "").strip() or series_folder


def list_game_exes(folder: Path) -> list[str]:
    if not folder or not folder.exists():
        return []
    exes = [
        p.name for p in folder.iterdir()
        if p.is_file() and p.suffix.lower() == ".exe"
    ]
    # Coloca executáveis que começam com "nr2003" no topo
    exes.sort(key=lambda name: (0 if name.lower().startswith("nr2003") else 1, name.lower()))
    return exes


def choose_game_exe(folder: Path, saved_exe: str) -> str:
    exes = list_game_exes(folder)
    saved = (saved_exe or "").strip()
    if saved:
        match = next((e for e in exes if e.lower() == saved.lower()), None)
        if match:
            return match
    default_exe = next((e for e in exes if e.lower() == "nr2003.exe"), None)
    return default_exe or (exes[0] if exes else "")


def _list_rosters(cars_dir: Path) -> list[str]:
    if not cars_dir.exists():
        return []
    return sorted(f.name for f in cars_dir.iterdir() if f.suffix.lower() == ".lst")


def read_series_rosters(game_dir: Path | None, series_folder: str, player_folder: str = ""):
    """Lista os arquivos .lst disponíveis para uma série e indica o preferido do player."""
    if not game_dir or not series_folder:
        return {"rosters": [], "selected_roster": ""}

    cars_dir = game_dir / "series" / series_folder / "cars"
    rosters = _list_rosters(cars_dir)

    selected_roster = ""
    if player_folder:
        ini_path = game_dir / "players" / player_folder / "player.ini"
        if ini_path.exists():
            ini = read_nr2003_ini(ini_path)
            pref = ini.get(series_folder, {}).get("SelectedRoster", "").strip()
            if pref in rosters:
                selected_roster = pref

    if not selected_roster and rosters:
        selected_roster = rosters[0]

    return {"rosters": rosters, "selected_roster": selected_roster}


def scan_game_tracks(game_dir: Path | None) -> list[dict]:
    """Escaneia todas as pastas em \\tracks que possuem track.ini."""
    tracks: list[dict] = []
    if not game_dir:
        return tracks
    tracks_dir = game_dir / "tracks"
    if not tracks_dir.exists():
        return tracks

    for d in sorted(tracks_dir.iterdir(), key=lambda p: p.name.lower()):
        if not d.is_dir() or not (d / "track.ini").is_file():
            continue
        info = read_track_info(game_dir, d.name)
        tracks.append({
            "track_dir": d.name,
            "track_name": info["track_name"] or d.name,
            "track_length": info["track_length"],
            "max_starters": info["max_starters"],
            "speed_limit_mph": info["speed_limit_mph"],
        })
    return tracks


def scan_game_folder(folder: Path, saved_exe: str):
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
        "executables": list_game_exes(folder),
        "game_exe": choose_game_exe(folder, saved_exe),
    }


def read_player_series_info(game_dir: Path | None, player_folder: str, series_folder: str):
    if not game_dir or not player_folder or not series_folder:
        return {}
    ini_path = game_dir / "players" / player_folder / "player.ini"
    if not ini_path.exists():
        return {}

    data = read_nr2003_ini(ini_path)
    personal = data.get("Personal Information", {})
    series_sec = data.get(series_folder, {})

    car_file = series_sec.get("SelectedCarFile", "")
    roster_file = series_sec.get("SelectedRoster", "")
    car_info = {}
    if car_file:
        car_path = game_dir / "series" / series_folder / "cars" / car_file
        car_info = parse_car_file(car_path)

    return {
        "player_full_name": f"{personal.get('firstName', '')} {personal.get('lastName', '')}".strip(),
        "selected_car_file": car_file,
        "selected_roster": roster_file,
        "car_info": car_info,
    }


def _short_key_from_parts(first_name: str, last_name: str) -> str:
    fn = first_name.strip().lower()
    ln = last_name.strip().lower()
    if fn and ln:
        return f"{fn[0]} {ln}"
    return ln or fn


def read_roster_data(cars_dir: Path, roster_override: str) -> dict:
    lst_files = _list_rosters(cars_dir)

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
        "lst_files": lst_files,
        "active_lst": chosen_lst,
        "drivers": drivers,
        "name_map": {
            "by_num_and_short": by_num_and_short,
            "by_short": by_short,
            "by_num": by_num,
        },
    }


def apply_player_series(game_dir: Path, player_folder: str, series_folder: str):
    for folder in (player_folder, series_folder):
        if not folder or Path(folder).name != folder or folder in ('.', '..') or any(c in folder for c in '\r\n/\\'):
            raise ValueError("Invalid folder name")
    ini_path = game_dir / "players" / player_folder / "player.ini"
    text = ini_path.read_bytes().decode("latin-1")
    section = re.search(r"(?im)^[ \t]*\[Personal Information\][^\r\n]*", text)
    if not section:
        raise ValueError("Personal Information section missing")
    next_section = re.search(r"(?m)^[ \t]*\[", text[section.end():])
    end = section.end() + next_section.start() if next_section else len(text)
    body = text[section.end():end]
    pattern = re.compile(r"(?im)^([ \t]*series[ \t]*=)[^\r\n]*")
    if pattern.search(body):
        body = pattern.sub(lambda match: match.group(1) + series_folder, body)
    else:
        newline = "\r\n" if "\r\n" in text else "\n"
        if not body.endswith(("\r", "\n")):
            body += newline
        body += "series=" + series_folder + newline
    ini_path.write_bytes((text[:section.end()] + body + text[end:]).encode("latin-1"))


def apply_historical_weather(game_dir: Path, player_folder: str, weather: dict):
    if not player_folder or Path(player_folder).name != player_folder or player_folder in ('.', '..'):
        raise ValueError("Invalid player folder")
    ini_path = game_dir / "players" / player_folder / "player.ini"
    data = ini_path.read_bytes()
    text = data.decode("latin-1")
    section = re.search(r"(?im)^\s*\[Single Race\][^\r\n]*", text)
    if not section:
        raise ValueError("Single Race section missing")
    next_section = re.search(r"(?m)^\s*\[", text[section.end():])
    end = section.end() + next_section.start() if next_section else len(text)
    body = text[section.end():end]
    newline = "\r\n" if "\r\n" in text else "\n"
    if not body.startswith(("\r", "\n")):
        body = newline + body
    values = {"RealisticWeather": 0, "Temperature": weather["temperature"],
              "WeatherConditions": weather["weather_conditions"],
              "WindDirection": weather["wind_direction"], "WindSpeed": weather["wind_speed"]}
    for key, value in values.items():
        pattern = re.compile(r"(?im)^([ \t]*" + key + r"[ \t]*=)[^\r\n]*")
        if pattern.search(body):
            body = pattern.sub(lambda m: m.group(1) + str(value), body)
        else:
            if body and not body.endswith(("\r", "\n")):
                body += newline
            body += key + "=" + str(value) + newline
    ini_path.write_bytes((text[:section.end()] + body + text[end:]).encode("latin-1"))
