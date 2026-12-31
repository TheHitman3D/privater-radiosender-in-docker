"""Sets: eine feste Auswahl an Liedern, die zu einer Uhrzeit statt des Zufallsprogramms läuft.

Mit Endzeit oder Dauer wiederholen sich die Lieder bis dahin, sonst läuft jedes einmal. Der Stand steht in der Datenbank,
deshalb geht es nach einem Neustart an derselben Stelle weiter. Beginnt ein Set, während ein anderes läuft, hat
das neue Vorrang; danach geht es mit dem alten weiter.
"""

import random

from . import db, schedule

RESUME_WITHIN = 1800  # Sekunden; nach einer längeren Pause wird ein Set ohne Endzeit nicht fortgesetzt
TIMES = ("time", "days", "date", "until", "minutes")
COLUMNS = ("name", *TIMES, "mode", "shuffle", "intro_id", "pure")


def end_of(row, start: float) -> float | None:
    """Wann ein Set endet, das bei `start` beginnt; None, wenn jedes Lied einmal läuft."""
    if row["minutes"]:
        return start + row["minutes"] * 60
    return schedule.end_of(start, row["until"]) if row["until"] else None


def _begin(con, set_id: int, now: float, ends_at: float | None) -> None:
    con.execute("UPDATE set_tracks SET done = 0 WHERE set_id = ?", (set_id,))
    con.execute(
        "UPDATE sets SET running_since = ?, ends_at = ?, intro_due = 1 WHERE id = ?", (now, ends_at, set_id)
    )


def _end(con, set_id: int) -> None:
    con.execute("UPDATE sets SET running_since = NULL, ends_at = NULL WHERE id = ?", (set_id,))


# --- Sendeablauf -----------------------------------------------------------------------------


def begin_due(now: float) -> str | None:
    """Startet fällige Sets. „now“ heißt: Der laufende Titel soll dafür abbrechen."""
    mode = None
    with db.connect() as con:
        rows = con.execute("SELECT * FROM sets WHERE time IS NOT NULL OR ends_at IS NOT NULL").fetchall()
        for s in rows:
            if s["ends_at"] and s["ends_at"] <= now:
                _end(con, s["id"])
            at = schedule.last_run(s, now) if s["time"] else None
            if at is None or at == s["handled"]:
                continue
            ends_at = end_of(s, at)
            punctual = now - at <= schedule.MAX_WINDOW
            # Mitten in einem Zeitraum wird noch eingestiegen, ein verpasstes Set ohne Ende entfällt.
            if ends_at and ends_at <= now or not ends_at and not punctual:
                continue
            _begin(con, s["id"], now, ends_at)
            con.execute("UPDATE sets SET handled = ? WHERE id = ?", (at, s["id"]))
            mode = "now" if mode == "now" or punctual and s["mode"] == "now" else "next"
    return mode


def pick(con, now: float, last_artist: str = ""):
    """Das nächste Lied des laufenden Sets, oder None, wenn gerade keines läuft.

    In `intro` steht die Ansage, die davor gehört, solange das Set noch nicht angesagt ist.
    """
    running = con.execute(
        "SELECT * FROM sets WHERE running_since IS NOT NULL ORDER BY running_since DESC, id DESC"
    ).fetchall()
    for s in running:
        rows = con.execute(
            "SELECT t.*, st.done, ? AS intro FROM set_tracks st JOIN tracks t ON t.id = st.track_id "
            "WHERE st.set_id = ? ORDER BY st.position",
            (s["intro_id"] if s["intro_due"] else None, s["id"]),
        ).fetchall()
        over = s["ends_at"] and s["ends_at"] <= now
        left = [] if over else [r for r in rows if not r["done"]]
        if not left and rows and s["ends_at"] and not over:
            con.execute("UPDATE set_tracks SET done = 0 WHERE set_id = ?", (s["id"],))
            latest = max(rows, key=lambda r: r["last_played"] or 0)
            left = [r for r in rows if r is not latest] if s["shuffle"] and len(rows) > 1 else rows
        if left:
            if not s["shuffle"]:
                return left[0]
            return random.choice([r for r in left if r["artist"] != last_artist] or left)
        _end(con, s["id"])
    return None


def is_pure(con, now: float) -> bool:
    """Ob gerade ein Set läuft, bei dem Werbung und Ansagen aus der Rotation pausieren."""
    row = con.execute(
        "SELECT pure FROM sets WHERE running_since IS NOT NULL AND (ends_at IS NULL OR ends_at > ?) "
        "ORDER BY running_since DESC, id DESC",
        (now,),
    ).fetchone()
    return bool(row and row["pure"])


def played(con, track_id: int) -> None:
    con.execute("UPDATE sets SET intro_due = 0 WHERE intro_id = ? AND running_since IS NOT NULL", (track_id,))
    con.execute(
        "UPDATE set_tracks SET done = 1 WHERE track_id = ? "
        "AND set_id IN (SELECT id FROM sets WHERE running_since IS NOT NULL)",
        (track_id,),
    )


def resume(now: float) -> None:
    """Beim Start des Senders: Sets ohne Endzeit nur nach kurzer Unterbrechung fortsetzen."""
    with db.connect() as con:
        last = con.execute("SELECT max(started_at) FROM plays").fetchone()[0] or 0
        if now - last > RESUME_WITHIN:
            con.execute("UPDATE sets SET running_since = NULL WHERE ends_at IS NULL")


# --- Verwaltung ------------------------------------------------------------------------------


def overview(now: float) -> list[dict]:
    with db.connect() as con:
        rows = con.execute(
            "SELECT s.*, t.title AS intro FROM sets s LEFT JOIN tracks t ON t.id = s.intro_id "
            "ORDER BY s.time IS NULL, s.time, s.name"
        ).fetchall()
        songs = con.execute(
            "SELECT st.set_id, st.track_id, st.done, t.cue_out - t.cue_in AS length "
            "FROM set_tracks st JOIN tracks t ON t.id = st.track_id ORDER BY st.position"
        ).fetchall()
    result = []
    for s in rows:
        mine = [x for x in songs if x["set_id"] == s["id"]]
        result.append({
            **{k: s[k] for k in ("id", *COLUMNS, "intro", "ends_at")},
            "shuffle": bool(s["shuffle"]),
            "pure": bool(s["pure"]),
            "track_ids": [x["track_id"] for x in mine],
            "length": sum(x["length"] for x in mine),
            "played": sum(x["done"] for x in mine),
            "running": s["running_since"] is not None,
            "next_run": schedule.next_run(s, now) if s["time"] else None,
        })  # fmt: skip
    return result


def on_air() -> str | None:
    with db.connect() as con:
        row = con.execute(
            "SELECT name FROM sets WHERE running_since IS NOT NULL ORDER BY running_since DESC, id DESC"
        ).fetchone()
    return row and row["name"]


def save(row: dict, track_ids: list[int], now: float, set_id: int | None = None) -> int | None:
    """Legt ein Set an oder ändert es. Ein laufendes geht weiter, solange sich die Zeiten nicht ändern."""
    with db.connect() as con:
        old = con.execute("SELECT * FROM sets WHERE id = ?", (set_id,)).fetchone()
        if set_id and not old:
            return None
        if old:
            con.execute(
                f"UPDATE sets SET {', '.join(f'{c} = :{c}' for c in COLUMNS)} WHERE id = :id",
                {**row, "id": set_id},
            )
        else:
            set_id = con.execute(
                f"INSERT INTO sets ({', '.join(COLUMNS)}) VALUES ({', '.join(f':{c}' for c in COLUMNS)})", row
            ).lastrowid
        if not old or any(old[c] != row[c] for c in TIMES):
            _end(con, set_id)
            # Ein Zeitraum, der schon läuft, beginnt gleich. Ein Startpunkt, der vorbei ist, erst beim nächsten Mal.
            past = schedule.last_run(row, now) if row["time"] and not end_of(row, now) else None
            con.execute("UPDATE sets SET handled = ? WHERE id = ?", (past, set_id))
        done = {r["track_id"] for r in con.execute(
            "SELECT track_id FROM set_tracks WHERE set_id = ? AND done", (set_id,))}  # fmt: skip
        con.execute("DELETE FROM set_tracks WHERE set_id = ?", (set_id,))
        con.executemany(
            "INSERT INTO set_tracks (set_id, track_id, position, done) VALUES (?, ?, ?, ?)",
            [(set_id, t, i, t in done) for i, t in enumerate(track_ids)],
        )
    return set_id


def start(set_id: int, now: float) -> bool:
    """Von Hand gestartet, beginnt ein Set nach dem laufenden Titel und läuft für seine Dauer oder einmal durch."""
    with db.connect() as con:
        s = con.execute(
            "SELECT minutes FROM sets WHERE id = ? AND id IN (SELECT set_id FROM set_tracks)", (set_id,)
        ).fetchone()
        if not s:
            return False
        _begin(con, set_id, now, now + s["minutes"] * 60 if s["minutes"] else None)
    return True


def stop(set_id: int) -> None:
    with db.connect() as con:
        _end(con, set_id)


def delete(set_id: int) -> None:
    with db.connect() as con:
        con.execute("DELETE FROM sets WHERE id = ?", (set_id,))
