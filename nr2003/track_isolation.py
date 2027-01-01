import json
import time
from datetime import datetime
from pathlib import Path

from .storage import write_json_data

TRACK_BACKUP_SUFFIX = ".nr2003mgr_bak"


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


class TrackIsolation:
    def __init__(self, manifest_path: Path, message_text):
        self._manifest_path = manifest_path
        self._message_text = message_text

    def has_manifest(self) -> bool:
        return self._manifest_path.exists()

    def manifest_tracks_dir(self) -> Path | None:
        if not self._manifest_path.exists():
            return None
        try:
            manifest = json.loads(self._manifest_path.read_text(encoding="utf-8"))
            if isinstance(manifest, dict):
                tracks_dir = str(manifest.get("tracks_dir", "") or "").strip()
                if tracks_dir:
                    return Path(tracks_dir)
        except Exception:
            pass
        return None

    def restore_manifest(self) -> dict:
        """Restaura os track.ini renomeados conforme o manifesto, com fallback seguro."""
        result = {"ok": True, "restored": 0, "removed_duplicates": 0, "errors": []}
        if not self._manifest_path.exists():
            return result

        try:
            manifest = json.loads(self._manifest_path.read_text(encoding="utf-8"))
        except Exception as e:
            result["ok"] = False
            print(f"[NR2003 Manager] {self._manifest_path}: {e}")
            result["errors"].append(self._message_text("err_track_manifest_invalid"))
            return result

        if not isinstance(manifest, dict):
            result["ok"] = False
            result["errors"].append(self._message_text("err_track_manifest_invalid"))
            return result

        renamed = manifest.get("renamed", [])
        if not isinstance(renamed, list):
            result["ok"] = False
            result["errors"].append(self._message_text("err_track_manifest_invalid"))
            return result

        for item in renamed:
            if not isinstance(item, dict):
                result["ok"] = False
                result["errors"].append(self._message_text("err_track_manifest_invalid"))
                continue
            original_raw = str(item.get("original", "") or "").strip()
            backup_raw = str(item.get("backup", "") or "").strip()
            if not original_raw or not backup_raw:
                result["ok"] = False
                result["errors"].append(self._message_text("err_track_manifest_invalid"))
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
                            result["ok"] = False
                            result["errors"].append(self._message_text("err_track_backup_conflict", path=str(backup)))
                    except Exception as e:
                        print(f"[NR2003 Manager] {e}")
                        result["ok"] = False
                        result["errors"].append(self._message_text("err_track_file_operation", path=str(backup)))
                elif not backup_exists and not original_exists:
                    result["ok"] = False
                    result["errors"].append(self._message_text("err_track_backup_missing", path=str(backup)))
            except Exception as e:
                print(f"[NR2003 Manager] {e}")
                result["ok"] = False
                result["errors"].append(self._message_text("err_track_file_operation", path=str(original)))

        if result["ok"]:
            try:
                _unlink_with_short_retry(self._manifest_path)
            except Exception as e:
                print(f"[NR2003 Manager] {e}")
                result["ok"] = False
                result["errors"].append(self._message_text("err_track_file_operation", path=str(self._manifest_path)))
        return result

    def recover_orphans(self, tracks_dir: Path, errors=None) -> int:
        """Fallback: restaura track.ini.nr2003mgr_bak sem track.ini correspondente."""
        restored = 0
        if not tracks_dir or not tracks_dir.is_dir():
            return restored
        backup_name = f"track.ini{TRACK_BACKUP_SUFFIX}"
        try:
            subdirs = sorted(tracks_dir.iterdir(), key=lambda p: p.name.lower())
        except OSError as e:
            print(f"[NR2003 Manager] {e}")
            if errors is not None:
                errors.append(self._message_text("err_track_file_operation", path=str(tracks_dir)))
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
                        errors.append(self._message_text("err_track_file_operation", path=str(backup)))
        return restored

    def isolate(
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
            result["error"] = self._message_text("err_track_folder_invalid")
            return result

        target_ini = tracks_dir / clean_target / "track.ini"
        if not target_ini.is_file():
            result["error"] = self._message_text("err_track_ini_missing", track=clean_target)
            return result

        # Limpa sobras de isolamentos anteriores antes de renomear.
        previous = self.restore_manifest()
        if not previous["ok"]:
            result["errors"].extend(previous["errors"])
            return result
        self.recover_orphans(tracks_dir)

        backup_name = f"track.ini{TRACK_BACKUP_SUFFIX}"
        try:
            subdirs = sorted(tracks_dir.iterdir(), key=lambda p: p.name.lower())
        except Exception as e:
            print(f"[NR2003 Manager] {e}")
            result["error"] = self._message_text("err_track_file_operation", path=str(tracks_dir))
            return result

        planned = []
        for d in subdirs:
            if not d.is_dir() or d.name.casefold() == clean_target.casefold():
                continue
            original = d / "track.ini"
            backup = d / backup_name
            if backup.exists():
                result["errors"].append(self._message_text("err_track_backup_conflict", path=str(backup)))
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
            write_json_data(self._manifest_path, manifest)
        except (OSError, ValueError) as e:
            print(f"[NR2003 Manager] {e}")
            result["errors"].append(self._message_text("err_track_file_operation", path=str(self._manifest_path)))
            return result

        for item in planned:
            try:
                _rename_with_short_retry(Path(item["original"]), Path(item["backup"]))
                result["renamed"].append(item)
            except OSError as e:
                print(f"[NR2003 Manager] {e}")
                result["errors"].append(self._message_text("err_track_file_operation", path=item["original"]))
                result["errors"].extend(self.restore_manifest()["errors"])
                return result

        result["ok"] = True
        return result
