import json
import queue
import re
import threading
from datetime import datetime
from pathlib import Path

from .championship import calculate_race_points


def bridge_is_ready(process, timeout=3.0):
    result = queue.Queue(maxsize=1)

    def read_ready():
        try:
            message = json.loads(process.stdout.readline())
            result.put(isinstance(message, dict) and message.get("type") == "ready")
        except (OSError, ValueError):
            result.put(False)

    threading.Thread(target=read_ready, daemon=True).start()
    try:
        return result.get(timeout=timeout)
    except queue.Empty:
        return False


def match_telemetry_for_race(
    track_name: str, filename: str, html_path: Path | None, entries: list[dict], imported_ids: set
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


def build_race_from_telemetry_run(run_entry: dict, get_track_info, year_range: str = "1949-2003") -> dict:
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
    track_info = get_track_info(track_dir)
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


def read_bridge_sessions(stream, sessions_by_key):
    if stream is None:
        return
    for line in stream:
        line = line.strip()
        if not line:
            continue
        try:
            ev = json.loads(line)
        except Exception:
            continue

        if not isinstance(ev, dict):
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
