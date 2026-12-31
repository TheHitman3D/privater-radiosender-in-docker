"""Sendeplan: Ansagen und Werbung zu festen Uhrzeiten oder direkt vor einem bestimmten Lied."""

import datetime as dt

from . import db

ALL_DAYS = "0123456"
MAX_WINDOW = 120  # Sekunden; was länger zurückliegt, gilt als verpasst und wird nicht nachgeholt


def _at(day: dt.date, time: str) -> float:
    """Zeitstempel für eine Uhrzeit nach der Uhr des Servers, Sommerzeit eingerechnet."""
    return dt.datetime.combine(day, dt.time.fromisoformat(time)).timestamp()


def next_run(row, after: float) -> float | None:
    """Der nächste Termin nach `after`, oder None, wenn ein einmaliger Termin vorbei ist."""
    if row["date"]:
        at = _at(dt.date.fromisoformat(row["date"]), row["time"])
        return at if at > after else None
    today = dt.datetime.fromtimestamp(after).date()
    for offset in range(8):
        day = today + dt.timedelta(days=offset)
        if str(day.weekday()) in row["days"] and (at := _at(day, row["time"])) > after:
            return at
    return None


def spots_before(con, song_id: int) -> list[int]:
    rows = con.execute(
        "SELECT track_id FROM schedules WHERE rule = 'before' AND before_id = ? ORDER BY id", (song_id,)
    )
    return [r["track_id"] for r in rows]


class Clockwork:
    """Findet fällige Termine. Jeder Termin wird genau einmal gemeldet."""

    def __init__(self, now: float):
        self.checked_until = now

    def due(self, until: float) -> list[tuple[int, str]]:
        """Alle Termine bis `until` seit dem letzten Aufruf als (Titel-ID, Abspielart)."""
        if self.checked_until > until + MAX_WINDOW:
            self.checked_until = until  # die Uhr des Servers wurde zurückgestellt
        start = max(self.checked_until, until - MAX_WINDOW)
        if until <= start:
            return []
        with db.connect() as con:
            rows = con.execute("SELECT * FROM schedules WHERE rule = 'time' ORDER BY id").fetchall()
        hits = [(at, r) for r in rows if (at := next_run(r, start)) and at <= until]
        self.checked_until = until
        return [(r["track_id"], r["mode"]) for at, r in sorted(hits, key=lambda hit: hit[0])]
