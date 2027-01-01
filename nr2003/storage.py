import json
import os
import shutil
import tempfile
from pathlib import Path


def read_json_data(path, expected_type, *, item_type=None):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return expected_type()
    if not isinstance(data, expected_type):
        raise ValueError(f"Invalid data in {path.name}")
    if item_type is not None:
        entries = data.values() if isinstance(data, dict) else data
        if any(not isinstance(entry, item_type) for entry in entries):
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


def write_json_data(path, data, *, backup=False, item_type=None):
    payload = json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")
    if backup and path.exists():
        read_json_data(path, type(data), item_type=item_type)
        with path.open("rb") as previous:
            replace_file(path.with_suffix(".json.bak"), lambda out: shutil.copyfileobj(previous, out))
    replace_file(path, lambda out: out.write(payload))


class UserData:
    def __init__(self, data_dir: Path):
        data_dir.mkdir(parents=True, exist_ok=True)
        self.settings_file = data_dir / "settings.json"
        self.seasons_file = data_dir / "seasons.json"
        self.telemetry_file = data_dir / "telemetry_log.json"
        self.unreadable_files = set()

    def _item_type(self, path):
        return dict if path in {self.seasons_file, self.telemetry_file} else None

    def read(self, path, expected_type):
        return read_json_data(path, expected_type, item_type=self._item_type(path))

    def load(self, path, expected_type):
        try:
            return self.read(path, expected_type)
        except (OSError, ValueError) as error:
            self.unreadable_files.add(path)
            print(f"[NR2003 Manager] {path}: {error}")
            return expected_type()

    def save(self, path, data):
        if path in self.unreadable_files and path != self.telemetry_file:
            raise ValueError(f"Cannot save {path.name}: initial read failed")
        write_json_data(path, data, backup=True, item_type=self._item_type(path))


def write_telemetry_recovery(directory: Path, run: dict) -> Path:
    with tempfile.NamedTemporaryFile(
        dir=directory, prefix="telemetry_recovery_", suffix=".json", delete=False,
    ) as recovery:
        recovery.write(json.dumps([run], ensure_ascii=False).encode("utf-8"))
        recovery.flush()
        os.fsync(recovery.fileno())
    return Path(recovery.name)
