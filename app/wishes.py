"""Liedwünsche der Hörer. Ein Admin nimmt sie an oder lehnt sie ab.

Angenommen heißt: Das Lied kommt in die Warteschlange. Fehlt es im Pool, wird es vorher von YouTube geholt.
"""

import re
import time
import unicodedata

from . import db
from .ingest import _NOISE, Ingest, youtube_id

MAX_OPEN = 5  # je Person
KEEP_DAYS = 14


class WishError(Exception):
    """Fehler mit einer Meldung, die dem Benutzer gezeigt wird."""


def _plain(text: str) -> str:
    """„Beyoncé – Halo (Official Video)“ und „beyonce halo“ sollen als dasselbe Lied gelten."""
    text = unicodedata.normalize("NFKD", _NOISE.sub("", text).casefold())
    return re.sub(r"[\W_]+", " ", "".join(c for c in text if not unicodedata.combining(c))).strip()


class _Pool:
    """Findet Lieder im Musikpool wieder."""

    def __init__(self, con):
        self.by_source, self.by_title = {}, {}
        for r in con.execute("SELECT id, title, artist, source FROM tracks WHERE kind = 'music'"):
            self.by_source[r["source"]] = r
            self.by_title.setdefault(_plain(r["title"]), []).append(r)

    def find(self, wish):
        if wish["video"] and (same := self.by_source.get(f"yt:{wish['video']}")):
            return same
        artist = _plain(wish["artist"])
        for r in self.by_title.get(_plain(wish["title"]), []):
            theirs = _plain(r["artist"])
            # „Queen“ passt auch zu „Queen, David Bowie“
            if theirs and artist and (f" {artist} " in f" {theirs} " or f" {theirs} " in f" {artist} "):
                return r
        return None


def add(user_id: int, artist: str, title: str, url: str) -> int:
    video = youtube_id(url) if url else ""
    now = time.time()
    with db.connect() as con:
        con.execute(
            "DELETE FROM wishes WHERE state IN ('accepted', 'declined') AND created_at < ?",
            (now - KEEP_DAYS * 86400,),
        )
        mine = con.execute(
            "SELECT count(*) FROM wishes WHERE user_id = ? AND state = 'open'", (user_id,)
        ).fetchone()[0]
        if mine >= MAX_OPEN:
            raise WishError(f"Du hast schon {MAX_OPEN} offene Wünsche. Warte, bis einer davon dran war.")
        return con.execute(
            "INSERT INTO wishes (user_id, artist, title, video, created_at) VALUES (?, ?, ?, ?, ?)",
            (user_id, artist, title, video, now),
        ).lastrowid


def mine(user_id: int) -> list[dict]:
    with db.connect() as con:
        rows = con.execute(
            "SELECT id, artist, title, state FROM wishes WHERE user_id = ? ORDER BY id DESC LIMIT 8",
            (user_id,),
        ).fetchall()
    return [dict(r) for r in rows]


def withdraw(user_id: int, wish_id: int) -> None:
    with db.connect() as con:
        con.execute("DELETE FROM wishes WHERE id = ? AND user_id = ? AND state = 'open'", (wish_id, user_id))


def pending() -> list[dict]:
    """Alles, was der Admin noch entscheiden muss oder was gerade geladen wird."""
    with db.connect() as con:
        rows = con.execute(
            "SELECT w.*, u.name AS user_name FROM wishes w JOIN users u ON u.id = w.user_id "
            "WHERE w.state IN ('open', 'loading') ORDER BY w.id"
        ).fetchall()
        if not rows:
            return []
        pool = _Pool(con)
    found = [pool.find(r) for r in rows]
    return [
        {**dict(r), "track": t and {"id": t["id"], "title": t["title"], "artist": t["artist"]}}
        for r, t in zip(rows, found, strict=True)
    ]


def get_open(wish_id: int):
    with db.connect() as con:
        row = con.execute("SELECT * FROM wishes WHERE id = ? AND state = 'open'", (wish_id,)).fetchone()
    if not row:
        raise WishError("Dieser Wunsch ist nicht mehr offen.")
    return row


def _set_state(con, wish_id: int, old: str, new: str, error: str = "") -> bool:
    return con.execute(
        "UPDATE wishes SET state = ?, error = ? WHERE id = ? AND state = ?", (new, error, wish_id, old)
    ).rowcount > 0  # fmt: skip


def _play(con, wish, track_id: int, old: str) -> None:
    if _set_state(con, wish["id"], old, "accepted"):
        con.execute("INSERT INTO queue (track_id, added_by) VALUES (?, ?)", (track_id, wish["user_id"]))


def accept(ingest: Ingest, admin_id: int, wish_id: int, url: str = "") -> str:
    """Liefert den neuen Zustand. Ein mitgegebener Link geht vor, sonst zählt der Pool, dann der Wunsch-Link."""
    wish = get_open(wish_id)
    chosen = youtube_id(url) if url else ""
    video = chosen or wish["video"]
    with db.connect() as con:
        pool = _Pool(con)
        track = pool.by_source.get(f"yt:{chosen}") if chosen else pool.find(wish)
        if track:
            _play(con, wish, track["id"], "open")
            return "accepted"
        if not video:
            raise WishError("Das Lied ist nicht im Pool. Bitte einen YouTube-Treffer auswählen.")
        if not _set_state(con, wish_id, "open", "loading"):
            raise WishError("Dieser Wunsch ist nicht mehr offen.")

    def finish(job) -> None:
        with db.connect() as con:
            # Auch bei einem Fehler nachsehen: Das Lied kann inzwischen auf anderem Weg dazugekommen sein.
            row = con.execute("SELECT id FROM tracks WHERE source = ?", (f"yt:{video}",)).fetchone()
            if row:
                _play(con, wish, row["id"], "loading")
            else:
                _set_state(con, wish_id, "loading", "open", job.error)

    try:
        ingest.add_youtube(admin_id, f"https://youtu.be/{video}", "music", after=finish)
    except Exception:
        with db.connect() as con:
            _set_state(con, wish_id, "loading", "open")
        raise
    return "loading"


def decline(wish_id: int) -> None:
    with db.connect() as con:
        _set_state(con, wish_id, "open", "declined")


def reopen_interrupted() -> None:
    """Nach einem Neustart gibt es die laufenden Downloads nicht mehr."""
    with db.connect() as con:
        con.execute("UPDATE wishes SET state = 'open' WHERE state = 'loading'")
