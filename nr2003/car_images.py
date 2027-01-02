import base64
import re
import threading
import zipfile
from pathlib import Path


class CarImages:
    """Read and cache car images from a ZIP archive for the lifetime of the app."""

    def __init__(self, path: Path):
        self._lock = threading.Lock()
        self._cache: dict[str, str] = {}
        try:
            self._archive = zipfile.ZipFile(path)
        except (OSError, zipfile.BadZipFile):
            self._archive = None

    def get(self, series_folder: str, image_file: str) -> str:
        if (
            not isinstance(series_folder, str)
            or not isinstance(image_file, str)
            or not re.fullmatch(r"[^/\\.][^/\\]*", series_folder)
            or not re.fullmatch(r"[^/\\.][^/\\]*\.png", image_file, re.IGNORECASE)
        ):
            return ""
        member = f"{series_folder}/{image_file}"
        with self._lock:
            if member in self._cache:
                return self._cache[member]
            if self._archive is None:
                return ""
            try:
                data = self._archive.read(member)
                result = "data:image/png;base64," + base64.b64encode(data).decode("ascii")
            except (KeyError, OSError, zipfile.BadZipFile):
                result = ""
            self._cache[member] = result
            return result

    def close(self):
        with self._lock:
            if self._archive is not None:
                self._archive.close()
                self._archive = None
            self._cache.clear()
