import re
from html.parser import HTMLParser
from pathlib import Path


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


def _safe_int(val: str) -> int:
    cleaned = re.sub(r"[^\d-]", "", str(val))
    try:
        return int(cleaned)
    except ValueError:
        return 0
