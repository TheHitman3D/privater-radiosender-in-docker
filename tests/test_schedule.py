import datetime as dt
import re
import sqlite3

import pytest

from app import config, db, lineup, schedule
from app.engine import LISTENER_DELAY
from app.rotation import Rotation, get_item


class Clock:
    def __init__(self, text):
        self.t = ts(text)

    def __call__(self):
        return self.t


def ts(text):
    return dt.datetime.fromisoformat(text).timestamp()


def plan(track_id, rule="time", time="12:00", days="0123456", date=None, mode="over", song_id=None):
    with db.connect() as con:
        return con.execute(
            "INSERT INTO schedules (track_id, rule, time, days, date, mode, song_id) VALUES (?,?,?,?,?,?,?)",
            (track_id, rule, time, days, date, mode, song_id),
        ).lastrowid


@pytest.mark.parametrize(
    ("days", "date", "after", "expected"),
    [
        ("0123456", None, "2026-12-31T11:59:59", "2026-12-31T12:00"),
        ("0123456", None, "2026-12-31T12:00:00", "2027-01-01T12:00"),
        ("0", None, "2026-12-31T08:00", "2027-01-04T12:00"),  # Donnerstag -> Montag
        ("3", None, "2026-12-31T13:00", "2027-01-07T12:00"),
        (None, "2027-01-01", "2026-12-31T08:00", "2027-01-01T12:00"),
        (None, "2026-12-30", "2026-12-31T08:00", None),
    ],
)
def test_next_run(days, date, after, expected):
    at = schedule.next_run({"time": "12:00", "days": days, "date": date}, ts(after))
    assert at == (expected and ts(expected))


def test_each_date_fires_exactly_once_and_missed_ones_are_not_repeated(add_track):
    spot = add_track("jingle")
    plan(spot)
    work = schedule.Clockwork(ts("2026-12-31T11:59:50"))
    hits = [t for t in range(60) if work.due(ts("2026-12-31T11:59:50") + t / 2)]
    assert hits == [20]
    late = schedule.Clockwork(ts("2026-12-31T11:00:00"))
    assert late.due(ts("2026-12-31T15:00:00")) == []


def test_clock_set_back_does_not_block_the_plan(add_track):
    plan(add_track("jingle"))
    work = schedule.Clockwork(ts("2027-06-01T00:00"))
    assert work.due(ts("2026-12-31T11:59:59")) == []
    assert len(work.due(ts("2026-12-31T12:00:00"))) == 1


def test_spot_runs_directly_before_its_song_every_time(add_track, configure):
    configure(jingle_every_songs=2, ads_every_minutes=10, ads_per_block=1)
    for _ in range(4):
        add_track()
    song = add_track(title="Lied")
    intro, second = add_track("jingle", enabled=0, title="Intro"), add_track("ad", enabled=0, title="Zwei")
    add_track("jingle", title="Station-ID")
    add_track("ad", title="Werbung")
    plan(intro, rule="before", song_id=song)
    plan(second, rule="before", song_id=song)
    clock = Clock("2026-12-31T08:00")
    rotation, order = Rotation(clock), []
    for _ in range(300):
        item = rotation.next_item()
        rotation.started(item)
        clock.t += 180
        order.append(item.title)
    while order[-1] in ("Intro", "Zwei"):
        order.pop()  # deren Lied käme erst nach dem Ende der Schleife
    spots = [i for i, title in enumerate(order) if title == "Lied"]
    assert len(spots) > 15
    assert all(order[i - 2 : i] == ["Intro", "Zwei"] for i in spots)
    assert order.count("Intro") == len(spots) and "Station-ID" in order and "Werbung" in order


def on_air(rotation, n):
    titles = []
    for _ in range(n):
        item = rotation.next_item()
        rotation.started(item)
        rotation.clock.t += 180
        titles.append(item.title)
    return titles


def test_spot_runs_directly_after_its_song_every_time(add_track, configure):
    configure(jingle_every_songs=2, ads_every_minutes=10, ads_per_block=1)
    for _ in range(4):
        add_track()
    song = add_track(title="Lied")
    first, second = add_track("jingle", enabled=0, title="Eins"), add_track("ad", enabled=0, title="Zwei")
    intro = add_track("jingle", enabled=0, title="Intro")
    add_track("jingle", title="Station-ID")
    add_track("ad", title="Werbung")
    plan(first, rule="after", song_id=song)
    plan(second, rule="after", song_id=song)
    plan(intro, rule="before", song_id=song)
    order = on_air(Rotation(Clock("2026-12-31T08:00")), 300)
    spots = [i for i, title in enumerate(order[:-2]) if title == "Lied"]
    assert len(spots) > 15
    assert all(order[i - 1 : i + 3] == ["Intro", "Lied", "Eins", "Zwei"] for i in spots)
    assert order.count("Eins") - len(spots) in (0, 1) and "Station-ID" in order and "Werbung" in order


def test_spot_after_a_song_comes_before_everything_else(add_track, configure):
    configure(jingle_every_songs=1, ads_every_minutes=1, ads_per_block=1)
    song, wish = add_track(title="Lied"), add_track(title="Wunsch", enabled=0)
    outro = add_track("jingle", enabled=0, title="Outro")
    button, other = (
        add_track("jingle", enabled=0, title="Knopf"),
        add_track("jingle", enabled=0, title="Zu B"),
    )
    add_track("ad", title="Werbung")
    plan(outro, rule="after", song_id=song)
    plan(other, rule="before", song_id=wish)
    rotation = Rotation(Clock("2026-12-31T08:00"))
    assert on_air(rotation, 1) == ["Lied"]
    with db.connect() as con:
        lineup.add(con, wish, None, first=True)
        lineup.add(con, button, None, first=True)
    assert on_air(rotation, 5) == ["Outro", "Knopf", "Zu B", "Wunsch", "Werbung"]


def test_spot_after_a_song_never_runs_late(add_track, configure):
    configure(jingle_every_songs=0, ads_every_minutes=0)
    song, other = add_track(title="Lied"), add_track(title="Anderes", enabled=0)
    plan(add_track("jingle", enabled=0, title="Outro"), rule="after", song_id=song)
    spot = add_track("ad", enabled=0, title="Sofort")
    rotation = Rotation(Clock("2026-12-31T08:00"))
    on_air(rotation, 1)
    rotation.started(get_item(spot))  # ein Spot dazwischen ändert nichts
    assert on_air(rotation, 2) == ["Outro", "Lied"]
    rotation.started(get_item(other))  # ein Set hat das Lied abgebrochen
    assert on_air(rotation, 1) == ["Lied"]


def test_plans_survive_the_upgrade(tmp_path, monkeypatch, add_track):
    song, spot = add_track(), add_track("jingle")
    plan(spot, time="07:30", days="01")
    with db.connect() as con:
        con.execute("DROP TABLE schedules")
        old = db.SCHEMA[db.SCHEMA.index("CREATE TABLE IF NOT EXISTS schedules") :].split(";")[0]
        con.execute(old.replace(", 'after'", "").replace("song_id", "before_id"))
        con.execute("INSERT INTO schedules VALUES (4, ?, 'time', '07:30', '01', NULL, 'now', NULL)", (spot,))
        con.execute(
            "INSERT INTO schedules (id, track_id, rule, before_id) VALUES (7, ?, 'before', ?)", (spot, song)
        )
    db.init()
    db.init()
    plan(spot, rule="after", song_id=song)
    with db.connect() as con:
        rows = [tuple(r) for r in con.execute("SELECT id, rule, time, days, mode, song_id FROM schedules")]
        assert rows[:2] == [(4, "time", "07:30", "01", "now", None), (7, "before", None, None, None, song)]
        assert (schedule.spots(con, "before", song), schedule.spots(con, "after", song)) == ([spot], [spot])
        con.execute("DELETE FROM tracks WHERE id = ?", (song,))
        assert [r["id"] for r in con.execute("SELECT id FROM schedules")] == [4]
        assert not con.execute("SELECT 1 FROM sqlite_master WHERE name = 'old_schedules'").fetchone()


def test_existing_database_is_upgraded(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    old = db.SCHEMA.replace(
        """play_count INTEGER NOT NULL DEFAULT 0,
    round_done INTEGER NOT NULL DEFAULT 0  -- in der laufenden Runde schon gespielt, siehe rotation.py
""",
        "play_count INTEGER NOT NULL DEFAULT 0\n",
    )
    old = re.sub(r"    (minutes|intro_id|pure|intro_due|full_in|full_out) .*\n", "", old)
    old = re.sub(r",\n    planned .*\n    front .*\n", "\n", old)
    old = re.sub(r",\n    design TEXT .*\n", "\n", old)
    old = re.sub(r",\n    device TEXT, .*\n    last_seen .*\n    app .*\n", "\n", old)
    assert not any(
        column in old
        for column in (
            "round_done",
            "planned",
            "front",
            "intro_id",
            "pure",
            "device TEXT",
            "last_seen",
            "    app ",
            "design",
            "full_in",
        )
    )
    con = sqlite3.connect(tmp_path / "radio.db")
    con.executescript(old + "DROP TABLE schedules; DROP TABLE wishes; DROP TABLE invites;")
    con.execute(
        "INSERT INTO tracks (kind, title, file, source, duration, cue_in, cue_out, gain_db, added_at) "
        "VALUES ('jingle', 'Alt', 'x', 'x', 1, 0, 1, 0, 0)"
    )
    con.commit()
    con.close()
    db.init()
    db.init()
    with db.connect() as con:
        assert tuple(con.execute("SELECT round_done, full_in, full_out FROM tracks").fetchone()) == (
            0,
            None,
            None,
        )
        assert con.execute("SELECT count(*) FROM schedules").fetchone()[0] == 0
        assert con.execute("SELECT count(*) FROM queue WHERE planned OR front").fetchone()[0] == 0
        assert (
            con.execute("SELECT count(*) FROM sessions WHERE device = '' OR last_seen OR app").fetchone()[0]
            == 0
        )
        assert not con.execute("SELECT minutes, intro_id, pure, intro_due FROM sets").fetchall()
        assert not con.execute("SELECT design FROM users").fetchall()
        assert con.execute("SELECT count(*) FROM wishes, invites").fetchone()[0] == 0


def test_delay_compensation_is_a_few_seconds():
    assert 3 <= LISTENER_DELAY <= 8
