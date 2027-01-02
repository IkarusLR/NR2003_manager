import base64
import io
import re
import subprocess
import threading
import webbrowser
from datetime import datetime
from functools import partial
from pathlib import Path

from . import calendar_store
from .car_images import CarImages
from .championship import (
    compute_standings,
    get_official_series_name,
    load_series_names_table,
    points_system_metadata,
    race_display_date,
    race_winner,
)
from .game_files import (
    apply_historical_weather,
    apply_player_series,
    choose_game_exe,
    has_nr2003_exe,
    list_game_exes,
    read_player_name,
    read_player_series_info,
    read_roster_data,
    read_series_name,
    read_series_rosters,
    read_track_info,
    scan_game_folder,
    scan_game_tracks,
)
from .messages import load_translations, message_response, translate
from .parsers import parse_race_html_file, read_nr2003_ini
from .paths import ASSETS_DIR, DATA_DIR, SERIES_CALENDAR_DB, TELEMETRY_BRIDGE_EXE
from .storage import UserData, write_telemetry_recovery
from .telemetry import (
    bridge_is_ready,
    build_race_from_telemetry_run,
    match_telemetry_for_race,
    read_bridge_sessions,
)
from .track_isolation import TrackIsolation


def _normalize_track_name(name: str) -> str:
    cleaned = re.sub(r"[®™]", "", name or "")
    cleaned = re.sub(r"\s+", " ", cleaned).strip().lower()
    return cleaned


class Api:
    def __init__(self, data_dir: Path = DATA_DIR, bridge_exe: Path = TELEMETRY_BRIDGE_EXE):
        self._data = UserData(data_dir)
        self._tracks = TrackIsolation(data_dir / "tracks_isolate_state.json", self._message_text)
        self._bridge_exe = bridge_exe
        self._window = None
        self._telemetry_lock = threading.RLock()
        self._launch_lock = threading.Lock()
        self._game_warning = None
        self._settings: dict = self._load_settings_disk()
        self._translations = load_translations()
        self._game_dir: Path | None = None
        self._seasons: dict[str, dict] = self._load_seasons_disk()
        self._game_proc = None
        self._bridge_proc = None
        self._monitor_thread = None
        self._game_running = False
        self._active_launch_meta = None
        self._recovered_tracks = False
        self._car_images = CarImages(ASSETS_DIR / "img" / "cars_img.pack")

        saved_dir = self._settings.get("game_dir", "")
        if saved_dir:
            p = Path(saved_dir)
            if has_nr2003_exe(p):
                self._game_dir = p

        # Recupera track.ini isolados por uma execução anterior que não encerrou o finally.
        manifest_tracks_dir = self._tracks.manifest_tracks_dir()
        if self._tracks.has_manifest():
            restore_result = self._tracks.restore_manifest()
            self._recovered_tracks = restore_result["restored"] > 0
            if not restore_result.get("ok"):
                print(f"[NR2003 Manager] Aviso ao restaurar pistas: {restore_result}")
        tracks_dir = manifest_tracks_dir or (
            (self._game_dir / "tracks") if self._game_dir else None
        )
        if tracks_dir:
            if self._tracks.recover_orphans(tracks_dir) > 0:
                self._recovered_tracks = True

    def restore_all_tracks(self):
        """Ação manual de emergência: restaura todos os track.ini isolados."""
        with self._launch_lock:
            if self._game_running:
                return self._message("err_restore_running")
            return self._restore_all_tracks()

    def _restore_all_tracks(self):
        manifest_tracks_dir = self._tracks.manifest_tracks_dir()
        manifest_result = self._tracks.restore_manifest()
        tracks_dir = manifest_tracks_dir or (
            (self._game_dir / "tracks") if self._game_dir else None
        )
        restored = manifest_result["restored"]
        errors = manifest_result["errors"]
        if tracks_dir:
            restored += self._tracks.recover_orphans(tracks_dir, errors)
        if errors:
            return {"ok": False, "restored": restored, **self._message("err_restore_tracks"), "errors": errors}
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

    def get_car_image(self, series_folder: str, image_file: str):
        """Return a packed car image as a data URL for the webview."""
        return self._car_images.get(series_folder, image_file)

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
            raise ValueError(self._message_text("err_track_folder_invalid"))

        logo_dir = ASSETS_DIR / "track_logo"
        logo_path = next(
            (
                logo_dir / f"{track_dir}{extension}"
                for extension in (".tga", ".png", ".jpg", ".jpeg", ".webp")
                if (logo_dir / f"{track_dir}{extension}").is_file()
            ),
            logo_dir / "default.png",
        )

        from PIL import Image

        with Image.open(logo_path) as logo:
            png_data = io.BytesIO()
            logo.convert("RGBA").save(png_data, format="PNG")
        encoded_logo = base64.b64encode(png_data.getvalue()).decode("ascii")
        return f"data:image/png;base64,{encoded_logo}"

    def _load_settings_disk(self) -> dict:
        return self._data.load(self._data.settings_file, dict)

    def _save_settings_disk(self):
        self._data.save(self._data.settings_file, self._settings)

    def _load_seasons_disk(self) -> dict[str, dict]:
        return self._data.load(self._data.seasons_file, dict)

    def _save_seasons_disk(self):
        self._data.save(self._data.seasons_file, self._seasons)

    def _translate(self, key: str, fallback: str) -> str:
        return translate(self._translations, self._settings.get("language"), key, fallback)

    def _message(self, code: str, **args) -> dict:
        return message_response(self._translations, self._settings.get("language"), code, **args)

    def _message_text(self, code: str, **args) -> str:
        return self._message(code, **args)["error"]

    def get_initial_state(self):
        """Retorna temporadas salvas, pasta do jogo, tema, idioma e última seleção."""
        game_data = scan_game_folder(self._game_dir, self._settings.get("game_exe", "")) if self._game_dir else None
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
            "show_driver_images": self._settings.get("show_driver_images", False) is True,
            "translations": self._translations,
            "recovered_tracks": bool(getattr(self, "_recovered_tracks", False)),
            "unreadable_files": sorted(path.name for path in self._data.unreadable_files),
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
        return self._data.load(self._data.telemetry_file, list)

    def _save_telemetry_log(self, entries: list[dict]):
        self._data.save(self._data.telemetry_file, entries)

    def _append_telemetry_run(self, run_data: dict):
        with self._telemetry_lock:
            entries = self._data.read(self._data.telemetry_file, list)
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
        historical_weather: bool = False,
    ):
        """Inicia o bridge de telemetria (se existir) antes do NR2003.exe e grava os tempos."""
        with self._launch_lock:
            return self._launch_game(isolate_track, target_track_dir, season_name, event_id, historical_weather)

    def _launch_game(self, isolate_track, target_track_dir, season_name, event_id, historical_weather=False):
        if not self._game_dir or not has_nr2003_exe(self._game_dir):
            return self._message("err_game_folder_required_launch")

        if self._game_running:
            return {"running": True, "already_running": True}

        chosen_exe = choose_game_exe(self._game_dir, self._settings.get("game_exe", ""))
        exe_path = self._game_dir / chosen_exe if chosen_exe else None
        if not exe_path or not exe_path.is_file():
            return self._message("err_game_exe_unavailable")

        if season_name:
            season = self._seasons.get(season_name)
            if not season:
                return self._message("err_season_not_found")
            try:
                apply_player_series(self._game_dir, season.get("player_folder", ""), season.get("series_folder", ""))
            except (OSError, ValueError, UnicodeError) as error:
                print(f"[NR2003 Manager] {error}")
                return self._message("err_player_series_apply")

        if historical_weather:
            season = self._seasons.get(season_name, {})
            event = next((e for e in season.get("calendar", []) if e.get("event") == event_id), None)
            completed = {r.get("event_id") for r in season.get("races", [])}
            next_event = next((e for e in season.get("calendar", []) if e.get("event") not in completed), None)
            if not event or event is not next_event:
                return self._message("err_weather_missing")
            try:
                weather = calendar_store.read_weather(SERIES_CALENDAR_DB, event.get("date", ""), event.get("db_track", ""))
                if not weather:
                    return self._message("err_weather_missing")
                apply_historical_weather(self._game_dir, season.get("player_folder", ""), weather)
            except (OSError, ValueError, calendar_store.DatabaseError) as error:
                print(f"[NR2003 Manager] {error}")
                return self._message("err_weather_apply")

        isolate_track = bool(isolate_track)
        if isolate_track:
            isolation = self._tracks.isolate(
                self._game_dir / "tracks",
                target_track_dir,
            )
            if not isolation.get("ok"):
                return {**self._message("err_track_isolate_failed"), "details": isolation}

        self._active_launch_meta = {
            "season_name": season_name,
            "event_id": event_id,
            "target_track_dir": target_track_dir,
            "isolated": isolate_track,
        }

        # 1) Se o bridge 32-bit existir, inicia ANTES do NR2003.exe (requisito do papytelemapp.h)
        bridge_proc = None
        bridge_failed = False
        if self._bridge_exe.exists():
            try:
                bridge_proc = subprocess.Popen(
                    [str(self._bridge_exe)],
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
                self._tracks.restore_manifest()
                self._tracks.recover_orphans(self._game_dir / "tracks")
            self._active_launch_meta = None
            print(f"[NR2003 Manager] {e}")
            return self._message("err_game_launch")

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
            response["warning"] = self._message("warn_bridge_unavailable")
        return response

    def _monitor_game_session(self, game_proc, bridge_proc, started_at: str):
        """Lê sessões emitidas em JSON pelo bridge e salva tudo em data/telemetry_log.json."""
        sessions_by_key: dict[str, dict] = {}
        start_dt = datetime.fromisoformat(started_at)

        reader = None
        if bridge_proc:
            reader = threading.Thread(
                target=read_bridge_sessions, args=(bridge_proc.stdout, sessions_by_key), daemon=True,
            )
            reader.start()

        try:
            game_proc.wait()
        finally:
            # Restaura os track.ini antes do fluxo pós-jogo/importação de telemetria.
            try:
                manifest_tracks_dir = self._tracks.manifest_tracks_dir()
                self._tracks.restore_manifest()
                tracks_dir = manifest_tracks_dir or (
                    (self._game_dir / "tracks") if self._game_dir else None
                )
                if tracks_dir:
                    self._tracks.recover_orphans(tracks_dir)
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
                print(f"[NR2003 Manager] {self._data.telemetry_file}: {error}")
                try:
                    recovery = write_telemetry_recovery(self._data.telemetry_file.parent, run_record)
                    self._game_warning = self._message("warn_telemetry_recovery", file=recovery.name)
                except OSError as recovery_error:
                    print(f"[NR2003 Manager] {recovery_error}")
                    self._game_warning = self._message("err_telemetry_save")
            finally:
                self._game_proc = None
                self._bridge_proc = None
                self._active_launch_meta = None
                self._game_running = False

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
            t_info = read_track_info(self._game_dir, track_dir)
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
            return self._message("err_season_required_import")

        entries = self._load_telemetry_log()
        idx = next((i for i, e in enumerate(entries) if e.get("id") == run_id), -1)
        if idx == -1 or entries[idx].get("used_in") or run_id in self._imported_telemetry_ids():
            return self._message("err_telemetry_run_not_found")

        parsed = build_race_from_telemetry_run(
            entries[idx], partial(read_track_info, self._game_dir), year_range,
        )
        if not parsed.get("sessions"):
            return self._message("err_telemetry_no_standings")

        races = self._seasons[season_name].get("races", [])
        if any(r["filename"].lower() == parsed["filename"].lower() for r in races):
            return self._message("err_telemetry_race_duplicate")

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

    def save_show_driver_images(self, enabled: bool):
        self._settings["show_driver_images"] = enabled is True
        self._save_settings_disk()
        return {"show_driver_images": self._settings["show_driver_images"]}

    def save_game_exe(self, exe_name: str):
        if not self._game_dir:
            return self._message("err_game_folder_required")
        clean = (exe_name or "").strip()
        if not clean or Path(clean).name != clean:
            return self._message("err_game_exe_invalid")
        exe_path = self._game_dir / clean
        if not exe_path.is_file():
            return self._message("err_game_exe_not_found", executable=clean)
        self._settings["game_exe"] = clean
        self._save_settings_disk()
        return {"game_exe": clean}

    def get_seasons_state(self):
        """Retorna apenas os nomes das temporadas salvas."""
        return {"seasons": [name for name in self._seasons.keys()]}

    def get_series_rosters(self, series_folder: str, player_folder: str = ""):
        return read_series_rosters(self._game_dir, series_folder, player_folder)

    def get_season_builder_meta(self):
        """Retorna tabela de nomes de série e anos disponíveis no series_calendar.db."""
        series_names = load_series_names_table()
        available_years = {}
        if SERIES_CALENDAR_DB.is_file():
            try:
                available_years = calendar_store.available_years(SERIES_CALENDAR_DB)
            except (OSError, ValueError, calendar_store.DatabaseError) as error:
                print(f"[NR2003 Manager] {error}")

        points_systems, points_systems_data = points_system_metadata()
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

        installed_tracks = scan_game_tracks(self._game_dir)
        by_dir: dict[str, dict] = {t["track_dir"]: t for t in installed_tracks}
        by_dir_lower: dict[str, dict] = {t["track_dir"].lower(): t for t in installed_tracks}
        by_norm_name: dict[str, list[dict]] = {}
        for t in installed_tracks:
            norm = _normalize_track_name(t["track_name"])
            if norm:
                by_norm_name.setdefault(norm, []).append(t)

        aliases: dict[str, str] = {}
        parent_aliases: dict[str, str] = {}
        db_rows = []
        if SERIES_CALENDAR_DB.is_file() and s_type and year_int:
            try:
                aliases, parent_aliases, db_rows = calendar_store.read_calendar(SERIES_CALENDAR_DB, s_type, year_int)
            except Exception as e:
                print(f"[NR2003 Manager] {e}")
                return self._message("err_calendar_read")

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

            # 4) Nome principal cadastrado para a pista do calendário
            if not matched_track:
                parent_track = parent_aliases.get(db_track_low, "")
                parent_dir = aliases.get(parent_track.lower(), "")
                parent_name = _normalize_track_name(parent_track)
                if parent_dir and parent_dir.lower() in by_dir_lower:
                    matched_track = by_dir_lower[parent_dir.lower()]
                elif parent_name in by_norm_name:
                    matched_track = _pick_best_track(by_norm_name[parent_name])
                elif parent_name:
                    slug = re.sub(r"[^a-z0-9]+", "_", parent_name).strip("_")
                    matched_track = by_dir_lower.get(parent_name) or by_dir_lower.get(slug)
                if matched_track:
                    match_source = "parent_alias"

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
                "weather": calendar_store.read_weather(SERIES_CALENDAR_DB, str(row["date"]), db_track),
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
            return self._message("err_track_alias_required")
        if not SERIES_CALENDAR_DB.is_file():
            return self._message("err_calendar_db_missing")

        try:
            calendar_store.save_alias(SERIES_CALENDAR_DB, clean_db_track, clean_dir)
        except Exception as e:
            print(f"[NR2003 Manager] {e}")
            return self._message("err_track_alias_save")

        t_info = read_track_info(self._game_dir, clean_dir)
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
            return self._message("err_db_track_required")
        if not SERIES_CALENDAR_DB.is_file():
            return self._message("err_calendar_db_missing")

        try:
            calendar_store.delete_alias(SERIES_CALENDAR_DB, clean_db_track)
        except Exception as e:
            print(f"[NR2003 Manager] {e}")
            return self._message("err_track_alias_delete")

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
            return self._message("err_no_game_dir")
        if not clean:
            return self._message("err_missing_season_name")
        if clean in self._seasons:
            return self._message("err_season_exists", season=clean)
        if not player_folder:
            return self._message("err_missing_player")
        if not series_folder:
            return self._message("err_missing_series")
        if not roster_file:
            return self._message("err_missing_roster")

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
            t_info = read_track_info(self._game_dir, t_dir) if t_dir else {}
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
            "player_name": read_player_name(self._game_dir, player_folder),
            "series_folder": series_folder,
            "series_name": read_series_name(self._game_dir, series_folder),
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
            return self._message("err_season_not_found")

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
            "player_name": s.get("player_name") or read_player_name(self._game_dir, player_folder),
            "series_folder": series_folder,
            "series_name": s.get("series_name") or read_series_name(self._game_dir, series_folder),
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
                    "date": race_display_date(r),
                    "display_date": race_display_date(r),
                    "winner": race_winner(r).get("driver", ""),
                    "winner_car_number": race_winner(r).get("car_number", ""),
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
            return self._message("err_season_required_import")

        initial_dir = ""
        if self._game_dir and (self._game_dir / "exports_imports").exists():
            initial_dir = str(self._game_dir / "exports_imports")
        elif self._game_dir:
            initial_dir = str(self._game_dir)

        from webview import FileDialog

        result = self._window.create_file_dialog(
            FileDialog.OPEN,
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
            return self._message("err_season_required_import")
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
                return self._message("err_import_html_batch", file=p.name)
            parsed["event_id"] = ""
            parsed_races.append(parsed)
            existing_names.add(p.name.lower())

        entries = self._load_telemetry_log() if parsed_races else []
        matched = False
        imported_items = []
        for parsed in parsed_races:
            telemetry_data = match_telemetry_for_race(
                parsed.get("meta", {}).get("track", ""),
                parsed["filename"],
                Path(parsed["path"]),
                entries,
                self._imported_telemetry_ids(),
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
            self._data.save(self._data.seasons_file, {**self._seasons, season_name: updated})
        except (OSError, ValueError) as error:
            print(f"[NR2003 Manager] {self._data.seasons_file}: {error}")
            return self._message("err_seasons_save")
        self._seasons[season_name] = updated
        details = self.get_season_details(season_name)
        if entries is not None:
            try:
                self._save_telemetry_log(entries)
            except (OSError, ValueError) as error:
                print(f"[NR2003 Manager] {self._data.telemetry_file}: {error}")
                details["warning"] = self._message("warn_telemetry_link")
        return details

    def get_driver_history(self, season_name: str, driver_key: str, player_car_number: str = ""):
        """Retorna os resultados de todas as corridas da temporada para um piloto."""
        if season_name not in self._seasons:
            return self._message("err_season_not_found")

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

            rows = race_session["rows"]
            matching_rows = [row for row in rows if drv_idx < len(row) and row[drv_idx].strip().lower() == target]
            if not matching_rows and player_car_number and num_idx != -1:
                matching_rows = [row for row in rows if num_idx < len(row) and row[num_idx].strip() == player_car_number.strip()]
            for row in matching_rows:
                if drv_idx >= len(row):
                    continue
                history.append({
                    "filename": r.get("filename", ""),
                    "event_id": r.get("event_id", ""),
                    "track": r.get("meta", {}).get("track", "-"),
                    "date": race_display_date(r),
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
            return self._message("err_season_not_found")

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
            return self._message("err_season_not_found")
        races = self._seasons[season_name].get("races", [])
        self._seasons[season_name]["races"] = [
            r for r in races if r["filename"] != filename
        ]
        self._save_seasons_disk()
        return self.get_season_details(season_name)

    def get_imported_race(self, season_name: str, filename: str):
        if season_name not in self._seasons:
            return self._message("err_season_not_found")
        race = next(
            (r for r in self._seasons[season_name].get("races", []) if r["filename"] == filename),
            None,
        )
        if not race:
            return self._message("err_race_not_found")
        return {
            **race,
            "display_date": race_display_date(race),
        }

    def select_game_folder(self):
        """Abre diálogo e só aceita uma pasta que contenha 'NR2003.exe'."""
        from webview import FileDialog

        result = self._window.create_file_dialog(FileDialog.FOLDER)
        if not result:
            return None

        folder = Path(result[0])
        if not has_nr2003_exe(folder):
            return self._message("err_missing_nr2003_exe")

        self._game_dir = folder
        self._settings["game_dir"] = str(folder)
        self._save_settings_disk()
        return scan_game_folder(folder, self._settings.get("game_exe", ""))

    def get_player_series_info(self, player_folder: str, series_folder: str):
        return read_player_series_info(self._game_dir, player_folder, series_folder)

    def load_series_data(self, series_folder: str, roster_override: str = "", season_name: str = ""):
        if not self._game_dir or not series_folder:
            return self._message("err_game_series_not_defined")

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
                t_info = read_track_info(self._game_dir, t_dir) if t_dir else {}
                weather = None
                if SERIES_CALENDAR_DB.is_file() and ev.get("date") and ev.get("db_track"):
                    try:
                        weather = calendar_store.read_weather(SERIES_CALENDAR_DB, ev["date"], ev["db_track"])
                    except (OSError, ValueError, calendar_store.DatabaseError) as error:
                        print(f"[NR2003 Manager] {error}")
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
                    "weather": weather,
                    "track_name": t_info.get("track_name") or ev.get("track_name") or ev.get("db_track", ""),
                    "track_length": t_info.get("track_length") or ev.get("track_length", ""),
                    "max_starters": t_info.get("max_starters") or ev.get("max_starters", ""),
                    "speed_limit_mph": t_info.get("speed_limit_mph") or ev.get("speed_limit_mph", ""),
                })

        return {
            "series_name": series_name,
            "season": season_info,
            "tracks": tracks,
            **read_roster_data(cars_dir, roster_override),
        }
