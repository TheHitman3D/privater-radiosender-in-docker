"""Titel und Interpret: aus Dateinamen und YouTube-Titeln lesen und miteinander vergleichen."""

import re
import unicodedata
from pathlib import Path

NOISE = re.compile(
    r"\s*[(\[][^()\[\]]*\b(official|offizielle[sr]?|video|audio|lyrics?|visuali[sz]er|hd|hq|4k|remaster(ed)?)\b"
    r"[^()\[\]]*[)\]]",
    re.IGNORECASE,
)
_GUEST = re.compile(r"\s*[(\[]?\b(feat|ft|featuring)\b\.?.*", re.IGNORECASE)


def split_title(text: str) -> tuple[str, str]:
    """„Interpret - Titel (Official Video)“ -> (Interpret, Titel)"""
    text = NOISE.sub("", text).strip() or text.strip()
    artist, sep, title = re.sub(r"\s+[–—-]\s+", "\0", text, count=1).partition("\0")
    return (artist.strip(), title.strip()) if sep and title.strip() else ("", text)


def title_from_filename(filename: str) -> tuple[str, str]:
    stem = re.sub(r"\s+", " ", Path(filename).stem.replace("_", " ")).strip()
    stem = re.sub(r"^\d{1,3}(\.\s*|\s+-\s+)", "", stem)  # Titelnummer wie „01 - “ oder „01. “
    return split_title(stem or "Ohne Titel")


def plain(text: str) -> str:
    """„Beyoncé – Halo (Official Video)“ und „beyonce halo“ sollen als dasselbe Lied gelten."""
    text = unicodedata.normalize("NFKD", NOISE.sub("", text).casefold())
    return re.sub(r"[\W_]+", " ", "".join(c for c in text if not unicodedata.combining(c))).strip()


def same_artist(a: str, b: str) -> bool:
    """Vergleicht Ergebnisse von plain(). „Queen“ passt auch zu „Queen, David Bowie“."""
    return bool(a and b) and (f" {a} " in f" {b} " or f" {b} " in f" {a} ")


def tidy(artist: str, title: str) -> tuple[str, str]:
    """Vorschlag für einen sauberen Namen: ohne „(Official Video)“, Interpret nicht im Titel."""
    found, rest = split_title(title)
    if found and (not artist or plain(found) == plain(artist)):
        return artist or found, rest
    return artist, NOISE.sub("", title).strip() or title


def song_key(artist: str, title: str) -> tuple[str, str]:
    """Interpret und Titel in Vergleichsform; Gäste („feat. …“) zählen nicht mit."""
    artist, title = tidy(artist, title)
    return plain(_GUEST.sub("", artist)), plain(_GUEST.sub("", title)) or plain(title)
