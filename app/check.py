"""Musikprüfung: findet doppelte Lieder und unsaubere Namen und macht Vorschläge. Geändert wird nur auf Wunsch."""

import logging
import math
import os
import queue
import threading
from itertools import combinations
from pathlib import Path

import numpy as np

from . import config, db, fingerprint, names

log = logging.getLogger("radio.check")

# Wie viel Klang ein Format aus einem Kilobit herausholt, verglichen mit MP3
FORMATS = {
    ".mp3": ("MP3", 1), ".m4a": ("AAC", 1.3), ".aac": ("AAC", 1.3), ".mp4": ("AAC", 1.3), ".ogg": ("Ogg", 1.2),
    ".oga": ("Ogg", 1.2), ".opus": ("Opus", 1.5), ".webm": ("Opus", 1.5), ".wma": ("WMA", 1),
    ".flac": ("FLAC", 9), ".wav": ("WAV", 9), ".aiff": ("AIFF", 9), ".aif": ("AIFF", 9),
}  # fmt: skip


class CheckError(Exception):
    """Fehler mit einer Meldung, die dem Benutzer gezeigt wird."""


# --- Fingerabdrücke --------------------------------------------------------------------------


def remember(track_id: int, path: Path) -> None:
    """Berechnet und speichert den Fingerabdruck. Scheitert das, wird der Titel nur nach Namen verglichen."""
    try:
        data = fingerprint.compute(path).tobytes()
    except Exception as e:
        log.warning("Kein Fingerabdruck für %s: %s", path.name, e)
        return
    with db.connect() as con:
        # Der Titel kann inzwischen gelöscht sein.
        con.execute(
            "INSERT OR REPLACE INTO fingerprints (track_id, data) SELECT id, ? FROM tracks WHERE id = ?",
            (data, track_id),
        )


def _prints(con) -> dict[int, np.ndarray]:
    rows = con.execute(
        "SELECT f.track_id, f.data FROM fingerprints f JOIN tracks t ON t.id = f.track_id WHERE t.kind = 'music'"
    )
    return {r["track_id"]: np.frombuffer(r["data"], dtype="<u4") for r in rows}


# --- Vergleich nach Namen --------------------------------------------------------------------


def _same_names(tracks) -> set[tuple[int, int]]:
    keys = {t["id"]: names.song_key(t["artist"], t["title"]) for t in tracks}
    by_title: dict[str, list[int]] = {}
    for i, (_, title) in keys.items():
        by_title.setdefault(title, []).append(i)
    pairs = set()
    for title, ids in by_title.items():
        if not title:
            continue  # nur Sonderzeichen
        known = [i for i in ids if keys[i][0]]
        nameless = [i for i in ids if not keys[i][0]]
        close = {(a, b) for a, b in combinations(known, 2) if names.same_artist(keys[a][0], keys[b][0])}
        pairs |= close | set(combinations(nameless, 2))
        # Ohne Interpret passt ein Titel nur dazu, wenn klar ist, welches Lied gemeint ist.
        if len(close) == math.comb(len(known), 2):
            pairs |= {(a, b) for a in known for b in nameless}
        # Interpret und Titel vertauscht
        for i in known:
            pairs |= {(i, j) for j in by_title.get(keys[i][0], []) if j != i and keys[j][0] == title}
    return {(min(p), max(p)) for p in pairs}


def twin_note(track_id: int) -> str:
    """Hinweis nach der Aufnahme, wenn es das neue Lied schon gibt."""
    with db.connect() as con:
        tracks = {t["id"]: t for t in con.execute("SELECT * FROM tracks WHERE kind = 'music'")}
        prints = _prints(con)
    if track_id in prints:
        found = [m for m in fingerprint.matches(prints, only=track_id) if m.same]
        for m in found:
            return f"Klingt wie „{_label(tracks[m.a if m.b == track_id else m.b])}“, das schon im Pool ist."
    for a, b in _same_names(tracks.values()):
        if track_id in (a, b):
            other = tracks[a if b == track_id else b]
            return f"Das Lied gibt es schon in einer anderen Aufnahme: „{_label(other)}“."
    return ""


def _label(t) -> str:
    return f"{t['artist']} – {t['title']}" if t["artist"] else t["title"]


# --- Vorschläge ------------------------------------------------------------------------------


class _Groups:
    def __init__(self):
        self.parent: dict[int, int] = {}

    def find(self, i: int) -> int:
        while (up := self.parent.setdefault(i, i)) != i:
            i = up
        return i

    def join(self, a: int, b: int) -> None:
        self.parent[self.find(a)] = self.find(b)


def _facts(con) -> dict[int, dict]:
    """Alles, was man wissen muss, um zwischen doppelten Titeln zu wählen."""
    tracks = {}
    for t in con.execute("SELECT * FROM tracks WHERE kind = 'music'"):
        try:
            size = (config.MEDIA_DIR / t["file"]).stat().st_size
        except OSError:
            size = 0
        kbit = round(size * 8 / 1000 / max(t["duration"], 1))
        suffix = Path(t["file"]).suffix.lower()
        name, worth = FORMATS.get(suffix, (suffix[1:].upper(), 1))
        tracks[t["id"]] = {
            "id": t["id"], "title": t["title"], "artist": t["artist"], "length": t["cue_out"] - t["cue_in"],
            "format": f"{name}, {kbit} kbit/s", "quality": min(kbit * worth, 400), "enabled": bool(t["enabled"]),
            "youtube": t["source"].startswith("yt:"), "play_count": t["play_count"], "sets": [], "spots": 0,
        }  # fmt: skip
    for r in con.execute("SELECT st.track_id, s.name FROM set_tracks st JOIN sets s ON s.id = st.set_id"):
        tracks[r["track_id"]]["sets"].append(r["name"])
    for r in con.execute("SELECT before_id FROM schedules WHERE before_id IS NOT NULL"):
        tracks[r["before_id"]]["spots"] += 1
    return tracks


def _rank(t: dict) -> tuple:
    """Das Beste zuerst. Kleine Unterschiede in der Bitrate hört niemand, deshalb grobe Stufen."""
    return (-round(math.log2(t["quality"] + 1) * 2), not t["artist"], -len(t["sets"]) - t["spots"],
            -t["play_count"], t["id"])  # fmt: skip


def suggestions(found: list[fingerprint.Match]) -> dict:
    with db.connect() as con:
        tracks = _facts(con)
        fine = {(r["a"], r["b"]) for r in con.execute("SELECT a, b FROM reviewed")}

    def open_pairs(pairs):
        return [p for p in pairs if p not in fine and p[0] in tracks and p[1] in tracks]

    same = open_pairs((min(m.a, m.b), max(m.a, m.b)) for m in found if m.same)
    partly = open_pairs((min(m.a, m.b), max(m.a, m.b)) for m in found if not m.same)
    named = open_pairs(_same_names(tracks.values()))
    recordings, groups = _Groups(), _Groups()
    for a, b in same:
        recordings.join(a, b)
    for a, b in [*same, *partly, *named]:
        groups.join(a, b)

    members: dict[int, list[dict]] = {}
    for i in groups.parent:
        members.setdefault(groups.find(i), []).append({**tracks[i], "recording": recordings.find(i)})
    result = []
    for group in members.values():
        group.sort(key=_rank)
        order = {}
        for t in group:
            t["keep"] = t["recording"] not in order  # von jeder Aufnahme bleibt die beste
            order.setdefault(t["recording"], len(order))
        group.sort(key=lambda t: order[t["recording"]])
        ids = {t["id"] for t in group}
        kind = "same" if len(order) == 1 else "partly" if any(a in ids for a, _ in partly) else "name"
        result.append({"kind": kind, "tracks": group})
    result.sort(
        key=lambda g: (("same", "partly", "name").index(g["kind"]), _label(g["tracks"][0]).casefold())
    )

    untidy = []
    for t in tracks.values():
        artist, title = names.tidy(t["artist"], t["title"])
        if (artist, title) != (t["artist"], t["title"]) and (t["id"], t["id"]) not in fine:
            untidy.append({"id": t["id"], "old": _label(t), "artist": artist, "title": title})
    untidy.sort(key=lambda n: n["old"].casefold())
    return {"groups": result, "names": untidy, "tracks": len(tracks)}


# --- Aufräumen -------------------------------------------------------------------------------


def resolve(keep: list[int], drop: dict[int, int]) -> None:
    """Löscht `drop`; jeder Schlüssel wird überall durch seinen Wert aus `keep` ersetzt.

    Was bleibt, gilt danach als geprüft und wird nicht noch einmal vorgeschlagen.
    """
    if not keep or not set(drop.values()) <= set(keep) or set(drop) & set(keep):
        raise CheckError("Mindestens ein Titel muss bleiben.")
    with db.connect() as con:
        marks = ",".join("?" * (len(keep) + len(drop)))
        rows = con.execute(f"SELECT * FROM tracks WHERE kind = 'music' AND id IN ({marks})", [*keep, *drop])
        tracks = {r["id"]: dict(r) for r in rows}
        if len(tracks) != len(keep) + len(drop):
            raise CheckError("Einen der Titel gibt es nicht mehr. Bitte noch einmal prüfen.")
        for old, new in drop.items():
            _replace(con, tracks[old], tracks[new])
        con.executemany(
            "INSERT OR IGNORE INTO reviewed (a, b) VALUES (?, ?)", list(combinations(sorted(set(keep)), 2))
        )
    for old in drop:
        (config.MEDIA_DIR / tracks[old]["file"]).unlink(missing_ok=True)


def _replace(con, old: dict, new: dict) -> None:
    pair = {"old": old["id"], "new": new["id"]}
    con.execute("UPDATE queue SET track_id = :new WHERE track_id = :old", pair)
    # Was es beim neuen schon gibt, bleibt am alten hängen und verschwindet mit ihm.
    con.execute("UPDATE OR IGNORE set_tracks SET track_id = :new WHERE track_id = :old", pair)
    con.execute(
        "UPDATE schedules SET before_id = :new WHERE before_id = :old "
        "AND track_id NOT IN (SELECT track_id FROM schedules WHERE before_id = :new)",
        pair,
    )
    if not new["artist"] and old["artist"]:
        new["artist"], new["title"] = old["artist"], old["title"]
    new["enabled"] = new["enabled"] or old["enabled"]
    new["last_played"] = max(new["last_played"] or 0, old["last_played"] or 0) or None
    con.execute(
        "UPDATE tracks SET artist = :artist, title = :title, enabled = :enabled, last_played = :last_played "
        "WHERE id = :id",
        new,
    )
    con.execute("DELETE FROM tracks WHERE id = ?", (old["id"],))


def name_is_fine(track_id: int) -> None:
    with db.connect() as con:
        con.execute(
            "INSERT OR IGNORE INTO reviewed (a, b) SELECT id, id FROM tracks WHERE id = ?", (track_id,)
        )


# --- Prüflauf --------------------------------------------------------------------------------


class Check:
    """Läuft im Hintergrund. Beim ersten Mal wird jeder Titel einmal gelesen, danach nur noch neue."""

    def __init__(self):
        self._lock = threading.Lock()
        self.state = "idle"  # idle, running, done, error
        self.done = self.total = 0
        self.found: list[fingerprint.Match] = []

    def start(self) -> None:
        with self._lock:
            if self.state == "running":
                return
            self.state, self.done, self.total = "running", 0, 0
        threading.Thread(target=self._run, daemon=True, name="check").start()

    def status(self) -> dict:
        result = {"state": self.state, "done": self.done, "total": self.total}
        return {**result, **suggestions(self.found)} if self.state == "done" else result

    def _run(self) -> None:
        try:
            self._fingerprint_missing()
            with db.connect() as con:
                prints = _prints(con)
            self.found = fingerprint.matches(prints)
            self.state = "done"
        except Exception:
            log.exception("Musikprüfung fehlgeschlagen")
            self.state = "error"

    def _fingerprint_missing(self) -> None:
        with db.connect() as con:
            rows = con.execute(
                "SELECT id, file FROM tracks WHERE kind = 'music' "
                "AND id NOT IN (SELECT track_id FROM fingerprints)"
            ).fetchall()
        self.total = len(rows)
        waiting: queue.SimpleQueue = queue.SimpleQueue()
        for r in rows:
            waiting.put(r)

        def work():
            while True:
                try:
                    r = waiting.get_nowait()
                except queue.Empty:
                    return
                remember(r["id"], config.MEDIA_DIR / r["file"])
                with self._lock:
                    self.done += 1

        workers = [
            threading.Thread(target=work, daemon=True)
            for _ in range(min(4, max(1, (os.cpu_count() or 2) // 2)))
        ]
        for w in workers:
            w.start()
        for w in workers:
            w.join()
