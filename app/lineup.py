"""Die Warteschlange.

Zuerst laufen Spots, die nach dem aktuellen Titel kommen sollen (`planned`), dann Lieder mit „Als Nächstes“
(`front`, das zuletzt gewählte zuerst), dann der Rest der Reihe nach.
"""

ORDER = "q.planned DESC, q.front DESC, q.id"


def add(con, track_id: int, user_id: int | None, first: bool = False) -> None:
    planned = front = 0
    if first:
        waiting = con.execute(
            "SELECT id FROM queue WHERE track_id = ? AND NOT planned ORDER BY front DESC, id LIMIT 1",
            (track_id,),
        ).fetchone()
        if waiting:
            return move_first(con, waiting["id"])
        planned = con.execute("SELECT kind != 'music' FROM tracks WHERE id = ?", (track_id,)).fetchone()[0]
        front = 0 if planned else _ahead(con)
    con.execute(
        "INSERT INTO queue (track_id, added_by, planned, front) VALUES (?, ?, ?, ?)",
        (track_id, user_id, planned, front),
    )


def move_first(con, queue_id: int) -> bool:
    return con.execute("UPDATE queue SET front = ? WHERE id = ?", (_ahead(con), queue_id)).rowcount > 0


def _ahead(con) -> int:
    return con.execute("SELECT coalesce(max(front), 0) + 1 FROM queue").fetchone()[0]
