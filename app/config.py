"""Feste Betriebsparameter. Alles, was man im Alltag ändert, steht in den Einstellungen der Web-UI."""

import os
from pathlib import Path


def _flag(name: str, default: str = "0") -> bool:
    return os.environ.get(name, default).strip().lower() in ("1", "true", "yes", "on")


DATA_DIR = Path(os.environ.get("DATA_DIR", "/data"))
MEDIA_DIR = DATA_DIR / "media"
TMP_DIR = DATA_DIR / "tmp"
CA_DIR = DATA_DIR / "ca"
# Nur das öffentliche CA-Zertifikat, damit der Reverse Proxy es lesen kann.
CA_PUBLIC_DIR = Path(os.environ.get("CA_PUBLIC_DIR", "/certs"))

PORT = int(os.environ.get("PORT", "8080"))
STREAM_BITRATE = int(os.environ.get("STREAM_BITRATE", "192"))  # kbit/s
# Nur einschalten, wenn der Port ausschließlich über den mitgelieferten Caddy erreichbar ist:
# Der Radio-Container vertraut dann dem Header X-Client-Cert-Serial.
CERT_AUTH = _flag("CERT_AUTH")
YTDLP_AUTO_UPDATE = _flag("YTDLP_AUTO_UPDATE", "1")

MIN_FREE_DISK_MB = 500
SESSION_DAYS = 30
DEVICE_DAYS = 400  # länger merken sich Browser kein Cookie; jeder Besuch verlängert von vorn
INVITE_DAYS = 7
