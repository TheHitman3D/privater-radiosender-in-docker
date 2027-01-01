"""Audiodateien: was ffmpeg öffnen darf, erlaubte Endungen, Größe auf der Platte, Bild und Hörprobe."""

import subprocess
from pathlib import Path

import numpy as np

from . import config

# Hochgeladene Dateien sind fremde Daten. Playlist-Formate wie HLS oder concat könnten ffmpeg dazu
# bringen, andere Dateien oder Adressen zu öffnen, deshalb sind nur echte Audio-Container und nur
# der direkte Dateizugriff erlaubt.
FORMATS = "mp3,mov,mp4,m4a,3gp,3g2,mj2,flac,wav,w64,ogg,matroska,webm,aac,asf,aiff"
SAFE_INPUT = ["-protocol_whitelist", "file,pipe", "-format_whitelist", FORMATS]

EXTENSIONS = {
    ".mp3", ".m4a", ".aac", ".mp4", ".flac", ".wav", ".ogg", ".oga",
    ".opus", ".webm", ".mka", ".wma", ".aif", ".aiff",
}  # fmt: skip


def size(file: str) -> int:
    """Belegter Speicherplatz in Bytes; 0, falls die Datei fehlt."""
    try:
        return (config.MEDIA_DIR / file).stat().st_size
    except OSError:
        return 0


class Unreadable(Exception):
    pass


def _ffmpeg(path: str | Path, *args: str) -> bytes:
    """Mit niedriger Priorität, damit die laufende Sendung immer vorgeht."""
    r = subprocess.run(
        ["nice", "-n", "10", "ffmpeg", "-nostdin", "-v", "error", *SAFE_INPUT, "-i", str(path),
         "-map", "0:a:0", "-map_metadata", "-1", *args, "pipe:1"],
        capture_output=True, timeout=120,
    )  # fmt: skip
    if r.returncode or not r.stdout:
        raise Unreadable(r.stderr.decode(errors="replace")[-300:])
    return r.stdout


def waveform(path: str | Path, bars: int) -> list[int]:
    """Lautstärkeverlauf über die ganze Datei, 0 bis 100."""
    raw = _ffmpeg(path, "-ac", "1", "-ar", "4000", "-f", "s16le")
    parts = np.array_split(np.abs(np.frombuffer(raw, dtype="<i2").astype(np.float32)), bars)
    peaks = np.array([p.max() if len(p) else 0 for p in parts])
    return np.round(peaks / max(peaks.max(), 1) * 100).astype(int).tolist()


def excerpt(path: str | Path, audio_filter: str) -> bytes:
    return _ffmpeg(path, "-af", audio_filter, "-ac", "2", "-ar", "44100", "-b:a", "128k", "-f", "mp3")
