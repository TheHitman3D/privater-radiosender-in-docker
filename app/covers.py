"""Bilder zu den Liedern, für die App und das Autodisplay.

Ein Bild entsteht erst, wenn es jemand braucht: aus der Datei selbst oder, bei Liedern von YouTube, aus dem
Vorschaubild des Videos. So haben auch alle Lieder eines, die schon länger im Pool sind.
"""

import json
import logging
import subprocess
import threading
import urllib.error
import urllib.request
from pathlib import Path

from . import config
from .media import SAFE_INPUT

log = logging.getLogger("radio.covers")

SIZE = 512
MAX_BYTES = 5 * 1024 * 1024
_SQUARE = f"scale={SIZE}:{SIZE}:force_original_aspect_ratio=increase,crop={SIZE}:{SIZE}"
_lock = threading.Lock()


def _path(file: str) -> Path:
    return config.DATA_DIR / "covers" / f"{Path(file).stem}.jpg"


def find(file: str, source: str) -> Path | None:
    """Liefert das quadratische Bild. Eine leere Datei merkt sich, dass es keines gibt."""
    path = _path(file)
    with _lock:
        if not path.exists():
            try:
                image = _from_youtube(source[3:]) if source.startswith("yt:") else _from_file(file)
            except (OSError, subprocess.SubprocessError) as e:
                log.warning("Kein Bild für %s: %s", file, e)  # beim nächsten Mal noch einmal versuchen
                return None
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(image)
        return path if path.stat().st_size else None


def forget(file: str) -> None:
    _path(file).unlink(missing_ok=True)


def _square(args: list[str], data: bytes | None = None) -> bytes:
    r = subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-max_pixels", "50000000", *args,
         "-frames:v", "1", "-vf", _SQUARE, "-q:v", "4", "-f", "mjpeg", "pipe:1"],
        input=data, capture_output=True, timeout=20,
    )  # fmt: skip
    return r.stdout if r.returncode == 0 else b""


def _from_file(file: str) -> bytes:
    media = str(config.MEDIA_DIR / file)
    r = subprocess.run(
        ["ffprobe", "-v", "error", *SAFE_INPUT, "-of", "json", "-show_streams", media],
        capture_output=True, timeout=20,
    )  # fmt: skip
    streams = json.loads(r.stdout or b"{}").get("streams", []) if r.returncode == 0 else []
    for s in streams:
        if s.get("disposition", {}).get("attached_pic"):
            return _square([*SAFE_INPUT, "-i", media, "-map", f"0:{s['index']}"])
    return b""


def _from_youtube(video: str) -> bytes:
    # Das große Bild gibt es nicht für jedes Video, das kleine immer.
    for name in ("hq720", "mqdefault"):
        try:
            with urllib.request.urlopen(f"https://i.ytimg.com/vi/{video}/{name}.jpg", timeout=10) as r:
                return _square(["-f", "mjpeg", "-i", "pipe:0"], r.read(MAX_BYTES))
        except urllib.error.HTTPError as e:
            if e.code != 404:
                raise
    return b""
