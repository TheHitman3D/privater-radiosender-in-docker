"""Programmplanung: entscheidet, was als Nächstes läuft."""

import logging
import math
import random
import time
from collections import deque
from dataclasses import dataclass

from . import config, db, settings

log = logging.getLogger("radio.rotation")


@dataclass(frozen=True)
class Item:
    track_id: int
    kind: str
    title: str
    artist: str
    path: str
    cue_in: float
    cue_out: float
    gain_db: float

    @property
    def length(self) -> float:
        return self.cue_out - self.cue_in


def _item(row) -> Item:
    return Item(
        track_id=row["id"],
        kind=row["kind"],
        title=row["title"],
        artist=row["artist"],
        path=str(config.MEDIA_DIR / row["file"]),
        cue_in=row["cue_in"],
        cue_out=row["cue_out"],
        gain_db=row["gain_db"],
    )


def get_item(track_id: int) -> Item | None:
    with db.connect() as con:
        row = con.execute("SELECT * FROM tracks WHERE id = ?", (track_id,)).fetchone()
    return _item(row) if row else None


class Rotation:
    """Reihenfolge: gewünschte Spots, fälliger Werbeblock, fällige Ansage, Wunschtitel, Pool."""

    def __init__(self, clock=time.time):
        self.clock = clock
        self.songs_since_jingle = 0
        self.last_ads_at = clock()
        self.ad_block: deque[int] = deque()
        self.last_artist = ""

    def next_item(self) -> Item | None:
        cfg = settings.load()
        with db.connect() as con:
            queued = con.execute(
                "SELECT q.id AS queue_id, t.* FROM queue q JOIN tracks t ON t.id = q.track_id "
                "ORDER BY q.id LIMIT 1"
            ).fetchone()
            if queued and queued["kind"] != "music":
                return self._take_queued(con, queued)
            if spot := self._due_ad(con, cfg) or self._due_jingle(con, cfg):
                return spot
            if queued:
                return self._take_queued(con, queued)
            return self._from_pool(con)

    def _take_queued(self, con, row) -> Item:
        con.execute("DELETE FROM queue WHERE id = ?", (row["queue_id"],))
        return _item(row)

    def _due_ad(self, con, cfg) -> Item | None:
        due = cfg.ads_every_minutes and self.clock() - self.last_ads_at >= cfg.ads_every_minutes * 60
        if not self.ad_block and due:
            rows = con.execute(
                "SELECT id FROM tracks WHERE kind = 'ad' AND enabled "
                "ORDER BY last_played IS NOT NULL, last_played, random() LIMIT ?",
                (cfg.ads_per_block,),
            ).fetchall()
            self.ad_block.extend(r["id"] for r in rows)
            self.last_ads_at = self.clock()
        while self.ad_block:
            row = con.execute("SELECT * FROM tracks WHERE id = ?", (self.ad_block.popleft(),)).fetchone()
            if row:
                return _item(row)
        return None

    def _due_jingle(self, con, cfg) -> Item | None:
        if not cfg.jingle_every_songs or self.songs_since_jingle < cfg.jingle_every_songs:
            return None
        self.songs_since_jingle = 0
        row = con.execute(
            "SELECT * FROM tracks WHERE kind = 'jingle' AND enabled "
            "ORDER BY last_played IS NOT NULL, last_played, random() LIMIT 1"
        ).fetchone()
        return _item(row) if row else None

    def _from_pool(self, con) -> Item | None:
        """Zufall aus der Hälfte, die am längsten nicht lief: abwechslungsreich, ohne schnelle Wiederholung."""
        rows = con.execute(
            "SELECT * FROM tracks WHERE kind = 'music' AND enabled "
            "ORDER BY last_played IS NOT NULL, last_played, random()"
        ).fetchall()
        if not rows:
            return None
        candidates = rows[: math.ceil(len(rows) / 2)]
        other_artist = [r for r in candidates if not r["artist"] or r["artist"] != self.last_artist]
        return _item(random.choice(other_artist or candidates))

    def started(self, item: Item) -> None:
        """Wird aufgerufen, sobald ein Titel tatsächlich auf Sendung geht."""
        now = self.clock()
        if item.kind == "music":
            self.songs_since_jingle += 1
            self.last_artist = item.artist
        with db.connect() as con:
            con.execute(
                "UPDATE tracks SET last_played = ?, play_count = play_count + 1 WHERE id = ?",
                (now, item.track_id),
            )
            con.execute(
                "INSERT INTO plays (kind, title, artist, started_at) VALUES (?, ?, ?, ?)",
                (item.kind, item.title, item.artist, now),
            )
            con.execute("DELETE FROM plays WHERE id <= (SELECT max(id) FROM plays) - 2000")
