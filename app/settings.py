"""Zur Laufzeit änderbare Einstellungen."""

import json
from typing import Literal, get_args

from pydantic import BaseModel, ConfigDict, Field

from . import db

# Je Design ein Ordner unter static/designs mit style.css, cover.png und preview.png
Design = Literal["auge", "kofferradio", "kassette", "plattencover", "anzeigetafel"]
DESIGNS = get_args(Design)


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    station_name: str = Field("Privatradio", min_length=1, max_length=40)
    tagline: str = Field("", max_length=120)
    design: Design = "auge"

    # Eine Stream-Adresse lässt sich weitergeben, deshalb nur auf ausdrücklichen Wunsch.
    stream_links: bool = False

    # Grenzen für neue Titel
    max_music_seconds: int = Field(600, ge=30, le=6 * 3600)
    max_spot_seconds: int = Field(120, ge=5, le=3600)
    max_upload_mb: int = Field(100, ge=1, le=2000)

    # Sendeablauf
    crossfade_seconds: float = Field(4, ge=0, le=12)
    jingle_every_songs: int = Field(4, ge=0, le=100)  # 0 = aus
    ads_every_minutes: int = Field(30, ge=0, le=1440)  # 0 = aus
    ads_per_block: int = Field(2, ge=1, le=10)

    def max_seconds(self, kind: str) -> int:
        return self.max_music_seconds if kind == "music" else self.max_spot_seconds


_current: Settings | None = None


def load() -> Settings:
    """Aus dem Speicher; die Datenbank wird nur beim ersten Aufruf gelesen."""
    global _current
    if _current is None:
        _current = _read()
    return _current


def _read() -> Settings:
    with db.connect() as con:
        rows = con.execute("SELECT key, value FROM settings").fetchall()
    stored = {r["key"]: json.loads(r["value"]) for r in rows}
    return Settings(**{k: v for k, v in stored.items() if k in Settings.model_fields})


def save(new: Settings) -> None:
    global _current
    with db.connect() as con:
        con.executemany(
            "INSERT INTO settings (key, value) VALUES (?, ?) "
            "ON CONFLICT (key) DO UPDATE SET value = excluded.value",
            [(k, json.dumps(v)) for k, v in new.model_dump().items()],
        )
    _current = new
