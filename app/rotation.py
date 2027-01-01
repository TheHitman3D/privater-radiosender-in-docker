"""Programmplanung: entscheidet, was als Nächstes läuft."""

import logging
import math
import random
import time
from collections import deque
from dataclasses import dataclass

from . import config, db, lineup, schedule, sets, settings

log = logging.getLogger("radio.rotation")

SOFT_IN = 0.3  # Blenden an Stellen, an denen mitten im Lied geschnitten wurde
SOFT_OUT = 3.0
MIN_CUT = 1.0  # kürzer darf ein Ausschnitt nicht sein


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
    soft_in: float = 0
    soft_out: float = 0

    @property
    def length(self) -> float:
        return self.cue_out - self.cue_in

    @property
    def audio_filter(self) -> str:
        """Der zugeschnittene Titel, wie er auf Sendung geht, als Filter für ffmpeg."""
        steps = [f"atrim=start={self.cue_in}:end={self.cue_out}"]
        if self.soft_in:
            steps.append(f"afade=t=in:st={self.cue_in}:d={self.soft_in}")
        if self.soft_out:
            steps.append(f"afade=t=out:st={self.cue_out - self.soft_out}:d={self.soft_out}")
        return ",".join(steps)


def _item(row) -> Item:
    cut = row["kind"] == "music" and row["full_in"] is not None  # Sprache bekommt keine Blenden
    most = (row["cue_out"] - row["cue_in"]) / 3
    return Item(
        track_id=row["id"],
        kind=row["kind"],
        title=row["title"],
        artist=row["artist"],
        path=str(config.MEDIA_DIR / row["file"]),
        cue_in=row["cue_in"],
        cue_out=row["cue_out"],
        gain_db=row["gain_db"],
        soft_in=min(SOFT_IN, most) if cut and row["cue_in"] > row["full_in"] else 0,
        soft_out=min(SOFT_OUT, most) if cut and row["cue_out"] < row["full_out"] else 0,
    )


def get_item(track_id: int) -> Item | None:
    with db.connect() as con:
        row = con.execute("SELECT * FROM tracks WHERE id = ?", (track_id,)).fetchone()
    return _item(row) if row else None


def cut(row, start: float, end: float) -> dict:
    """Die Spalten eines Titels, der von `start` bis `end` laufen soll. Die Datei bleibt, wie sie ist."""
    full_in = row["cue_in"] if row["full_in"] is None else row["full_in"]
    full_out = row["cue_out"] if row["full_out"] is None else row["full_out"]
    # Die Oberfläche rechnet in Zehntelsekunden
    start = full_in if abs(start - full_in) < 0.1 else start
    end = full_out if abs(end - full_out) < 0.1 else end
    if (start, end) == (full_in, full_out):
        return {"cue_in": full_in, "cue_out": full_out, "full_in": None, "full_out": None}
    if not (start >= 0 and start + MIN_CUT <= end <= row["duration"] + 0.1):
        raise ValueError("Der Ausschnitt liegt nicht im Titel oder ist zu kurz.")
    return {"cue_in": start, "cue_out": min(end, row["duration"]), "full_in": full_in, "full_out": full_out}


def cut_item(row, start: float, end: float) -> Item:
    """Zum Probehören, ohne etwas zu speichern."""
    return _item({**dict(row), **cut(row, start, end)})


class Rotation:
    """Reihenfolge: die geplante Ansage nach dem letzten Lied, gewünschte Spots, fälliger Werbeblock, dann
    Musik (Wunschtitel, laufendes Set, Pool).

    Vor der Musik läuft die für dieses Lied geplante Ansage, sonst eine fällige aus der Rotation. Ein Lied mit
    „Als Nächstes“ kommt vor fälliger Werbung und Ansagen; die folgen direkt danach. Während eines Sets, das
    ungestört laufen soll, pausieren sie ganz.
    """

    def __init__(self, clock=time.time):
        self.clock = clock
        self.songs_since_jingle = 0
        self.last_ads_at = clock()
        self.ad_block: deque[int] = deque()
        self.last_artist = ""
        self.follow_up: deque[int] = deque()  # gehört direkt hinter das laufende Lied
        self.pending: deque[int] = deque()  # gehört direkt hinter die laufende Ansage
        self.drawn: set[int] = set()  # aus dem Topf gezogen, aber noch nicht gelaufen
        self.chosen: set[int] = set()  # letzte eigene Musikauswahl samt ihrer Ansagen, noch nicht gelaufen
        self.clockwork = schedule.Clockwork(clock())
        sets.resume(clock())

    def next_item(self) -> Item | None:
        cfg = settings.load()
        with db.connect() as con:
            queued = con.execute(
                "SELECT q.id AS queue_id, t.* FROM queue q JOIN tracks t ON t.id = q.track_id "
                f"ORDER BY {lineup.ORDER} LIMIT 1"
            ).fetchone()
            at_once = con.execute("SELECT 1 FROM queue WHERE front LIMIT 1").fetchone()
            if at_once:
                self._forget_chosen()
            for waiting in (self.follow_up, self.pending):
                while waiting:
                    if item := self._item(con, waiting.popleft()):
                        return item
            if queued and queued["kind"] != "music":
                return self._take_queued(con, queued)
            # Ein schon angefangener Werbeblock läuft aber zu Ende.
            pure = sets.is_pure(con, self.clock())
            if (self.ad_block or not at_once) and not pure and (ad := self._due_ad(con, cfg)):
                return ad
            song, planned = (
                (_item(queued), []) if queued else self._from_set(con) or (self._from_pool(con), [])
            )
            planned += schedule.spots(con, "before", song.track_id) if song else []
            self.chosen = {song.track_id, *planned} if song and not queued else set()
            if not planned and not at_once and not pure and (jingle := self._due_jingle(con, cfg)):
                if song and not queued:  # sonst bleibt es solange in der Warteschlange
                    self.pending.append(song.track_id)
                return jingle
            if queued:
                self._take_queued(con, queued)
            return self._introduce(con, song, planned) if planned else song

    def _introduce(self, con, song: Item, planned: list[int]) -> Item | None:
        self.pending.extend([*planned[1:], song.track_id])
        return self._item(con, planned[0])

    def _from_set(self, con) -> tuple[Item, list[int]] | None:
        """Das nächste Lied des laufenden Sets und, falls es damit beginnt, dessen Ansage."""
        row = sets.pick(con, self.clock(), self.last_artist)
        return (_item(row), [row["intro"]] if row["intro"] else []) if row else None

    @staticmethod
    def _item(con, track_id: int) -> Item | None:
        row = con.execute("SELECT * FROM tracks WHERE id = ?", (track_id,)).fetchone()
        return _item(row) if row else None

    def _take_queued(self, con, row) -> Item:
        con.execute("DELETE FROM queue WHERE id = ?", (row["queue_id"],))
        return _item(row)

    def _due_ad(self, con, cfg) -> Item | None:
        due = cfg.ads_every_minutes and self.clock() - self.last_ads_at >= cfg.ads_every_minutes * 60
        if not self.ad_block and due:
            self.ad_block.extend(self._draw(con, "ad", cfg.ads_per_block))
            self.last_ads_at = self.clock()
        while self.ad_block:
            if item := self._item(con, self.ad_block.popleft()):
                return item
        return None

    def _due_jingle(self, con, cfg) -> Item | None:
        if not cfg.jingle_every_songs or self.songs_since_jingle < cfg.jingle_every_songs:
            return None
        self.songs_since_jingle = 0
        drawn = self._draw(con, "jingle", 1)
        return self._item(con, drawn[0]) if drawn else None

    def _draw(self, con, kind: str, count: int) -> list[int]:
        """Zieht Spots wie Lose aus einem Topf: zufällig, und jeder kommt einmal dran, bevor sich einer
        wiederholt. Auch von Hand oder nach Plan gespielte Spots gelten als gezogen (siehe started).
        """
        rows = con.execute(
            "SELECT id, round_done, last_played FROM tracks WHERE kind = ? AND enabled", (kind,)
        ).fetchall()
        random.shuffle(rows)
        drawn = [r["id"] for r in rows if not r["round_done"]][:count]
        if len(drawn) < count:
            # Topf leer: neue Runde. Der zuletzt gespielte kommt nach hinten, sonst liefe er doppelt.
            con.execute("UPDATE tracks SET round_done = 0 WHERE kind = ?", (kind,))
            latest = max((r["last_played"] or 0 for r in rows), default=0)
            rows.sort(key=lambda r: bool(latest) and r["last_played"] == latest)
            fresh = [r["id"] for r in rows if r["id"] not in drawn][: count - len(drawn)]
            drawn += fresh
        else:
            fresh = drawn
        con.executemany("UPDATE tracks SET round_done = 1 WHERE id = ?", [(i,) for i in fresh])
        self.drawn.update(drawn)
        return drawn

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
        elif item.kind == "jingle":
            self.songs_since_jingle = 0  # der Abstand zählt ab der letzten Ansage, egal wie sie kam
        if item.track_id in self.chosen:
            self.chosen = set()
        extra = item.track_id not in self.drawn  # von Hand oder nach Plan: zählt als Los dieser Runde
        self.drawn.discard(item.track_id)
        with db.connect() as con:
            if item.kind == "music":
                # Was vom vorigen Lied noch aussteht, entfällt: Hinter einem anderen wäre es falsch.
                self.follow_up = deque(schedule.spots(con, "after", item.track_id))
            con.execute(
                "UPDATE tracks SET last_played = ?, play_count = play_count + 1, "
                "round_done = round_done OR ? WHERE id = ?",
                (now, extra, item.track_id),
            )
            con.execute(
                "INSERT INTO plays (kind, title, artist, started_at) VALUES (?, ?, ?, ?)",
                (item.kind, item.title, item.artist, now),
            )
            sets.played(con, item.track_id)
            con.execute("DELETE FROM plays WHERE id <= (SELECT max(id) FROM plays) - 2000")

    def put_next(self, track_id: int) -> None:
        """Eine geplante Ansage läuft nach dem aktuellen Titel, also vor allen Wünschen."""
        with db.connect() as con:
            con.execute("INSERT INTO queue (track_id, planned) VALUES (?, 1)", (track_id,))

    def _forget_chosen(self) -> None:
        self.pending = deque(i for i in self.pending if i not in self.chosen)

    def make_room(self, upnext: Item | None) -> bool:
        """Ein Set beginnt: Was der Zufall schon ausgesucht hat, entfällt samt der Ansage dafür.

        Liefert, ob `upnext` trotzdem laufen soll, weil es gewünscht oder geplant ist.
        """
        self._forget_chosen()
        return upnext is not None and upnext.track_id not in self.chosen

    def open_set(self) -> Item | None:
        """Der Anfang des gerade begonnenen Sets: seine Ansage, die Ansage zum ersten Lied oder das Lied selbst."""
        with db.connect() as con:
            if not (found := self._from_set(con)):
                return None
            song, planned = found
            planned += schedule.spots(con, "before", song.track_id)
            if not planned:
                return song
            waiting, self.pending = self.pending, deque()
            first = self._introduce(con, song, planned)
            self.pending.extend(waiting)
            return first

    def scheduled(self, until: float) -> list[tuple[Item, str]]:
        """Nach Plan bis zum Zeitpunkt `until` fällige Ansagen mit ihrer Abspielart."""
        due = [(get_item(track_id), mode) for track_id, mode in self.clockwork.due(until)]
        return [(item, mode) for item, mode in due if item]
