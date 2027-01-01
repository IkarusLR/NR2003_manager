import sqlite3
from contextlib import closing
from pathlib import Path
from sqlite3 import DatabaseError


def _connect(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    return conn


def _ensure_aliases(conn: sqlite3.Connection):
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS track_aliases (
            db_track TEXT PRIMARY KEY,
            track_dir TEXT NOT NULL
        )
        """
    )


def available_years(path: Path) -> dict[str, list[int]]:
    years = {}
    with closing(_connect(path)) as conn:
        rows = conn.execute(
            "SELECT DISTINCT series, year FROM races ORDER BY series ASC, year DESC"
        )
        for row in rows:
            series = str(row["series"]).strip().lower()
            years.setdefault(series, []).append(int(row["year"]))
    return years


def read_calendar(path: Path, series_type: str, year: int) -> tuple[dict[str, str], dict[str, str], list[sqlite3.Row]]:
    with closing(_connect(path)) as conn:
        _ensure_aliases(conn)
        aliases = {
            str(row["db_track"]).strip().lower(): str(row["track_dir"]).strip()
            for row in conn.execute("SELECT db_track, track_dir FROM track_aliases")
        }
        parent_aliases = {}
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'track_parent_aliases'").fetchone():
            parent_aliases = {
                str(row["db_track"]).strip().lower(): str(row["parent_track"]).strip()
                for row in conn.execute("SELECT db_track, parent_track FROM track_parent_aliases")
            }
        rows = conn.execute(
            """
            SELECT id, year, month, day, date, series, race, track, laps
            FROM races
            WHERE LOWER(series) = ? AND year = ?
            ORDER BY month ASC, day ASC, id ASC
            """,
            (series_type, year),
        ).fetchall()
    return aliases, parent_aliases, rows


def save_alias(path: Path, track: str, track_dir: str):
    with closing(_connect(path)) as conn, conn:
        _ensure_aliases(conn)
        conn.execute(
            """
            INSERT INTO track_aliases (db_track, track_dir)
            VALUES (?, ?)
            ON CONFLICT(db_track) DO UPDATE SET track_dir = excluded.track_dir
            """,
            (track, track_dir),
        )


def delete_alias(path: Path, track: str):
    with closing(_connect(path)) as conn, conn:
        _ensure_aliases(conn)
        conn.execute("DELETE FROM track_aliases WHERE db_track = ?", (track,))


def read_weather(path: Path, date: str, track: str) -> dict | None:
    with closing(_connect(path)) as conn:
        row = conn.execute(
            "SELECT temperature, weather_conditions, wind_direction, wind_speed FROM race_weather "
            "WHERE date = ? AND TRIM(track) = ? COLLATE NOCASE AND status = 'ok' ORDER BY id DESC LIMIT 1",
            (date, track.strip()),
        ).fetchone()
    if not row or any(value is None for value in row):
        return None
    weather = dict(row)
    if weather['weather_conditions'] not in (0, 1) or weather['wind_direction'] not in range(8):
        return None
    return weather
