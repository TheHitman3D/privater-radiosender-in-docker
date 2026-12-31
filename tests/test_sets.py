import datetime as dt
import time

import numpy as np
import pytest

from app import db, schedule, sets
from app.engine import BLOCK, LISTENER_DELAY, RATE, Mixer
from app.rotation import Rotation


class Clock:
    def __init__(self, text="2026-12-31T19:50"):
        self.t = ts(text)

    def __call__(self):
        return self.t


def ts(text):
    return dt.datetime.fromisoformat(text).timestamp()


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def make_set(clock):
    def make(ids, set_id=None, **values):
        row = {"name": "Set", "time": "20:00", "days": "0123456", "date": None, "until": None, "minutes": None,
               "mode": "next", "shuffle": False, "intro_id": None, "pure": False, **values}  # fmt: skip
        return sets.save(row, ids, clock.t, set_id)

    return make


@pytest.fixture
def play(clock, configure):
    """Spielt bis zu einer Uhrzeit und liefert die Titel. Wie im Mischer wird vor jedem Titel der Plan geprüft."""
    configure(jingle_every_songs=0, ads_every_minutes=0)
    state = {}

    def run(until, seconds=120):
        rotation = state.setdefault("rotation", Rotation(clock))
        order = []
        while clock.t < ts(until):
            sets.begin_due(clock.t)
            item = rotation.next_item()
            rotation.started(item)
            order.append(item.title)
            clock.t += seconds
        return order

    run.restart = state.clear
    return run


@pytest.fixture
def songs(add_track):
    for i in range(6):
        add_track(title=f"Pool {i}")
    # Set-Lieder laufen auch dann, wenn sie nicht in der Rotation sind.
    return [add_track(title=t, enabled=0) for t in ("A", "B", "C")]


def test_window_end_can_be_on_the_next_day():
    assert schedule.end_of(ts("2026-12-31T20:00"), "22:00") == ts("2026-12-31T22:00")
    assert schedule.end_of(ts("2026-12-31T22:00"), "02:00") == ts("2027-01-01T02:00")
    assert schedule.end_of(ts("2026-12-31T00:00"), "00:00") == ts("2027-01-01T00:00")


def test_last_run():
    row = {"time": "20:00", "days": "3", "date": None}  # 31.12.2026 ist ein Donnerstag
    assert schedule.last_run(row, ts("2026-12-31T20:00")) == ts("2026-12-31T20:00")
    assert schedule.last_run(row, ts("2026-12-31T19:59")) == ts("2026-12-24T20:00")
    once = {"time": "20:00", "days": None, "date": "2026-12-31"}
    assert schedule.last_run(once, ts("2026-12-31T19:59")) is None
    assert schedule.last_run(once, ts("2027-02-01T00:00")) == ts("2026-12-31T20:00")


def test_set_plays_once_in_order_every_evening(play, songs, make_set):
    make_set(songs)
    assert not {"A", "B", "C"} & set(play("2026-12-31T20:00"))
    evening = play("2026-12-31T21:00")
    assert evening[:3] == ["A", "B", "C"] and not {"A", "B", "C"} & set(evening[3:])
    assert "A" not in play("2027-01-01T20:00")
    assert play("2027-01-01T20:06") == ["A", "B", "C"]


def test_set_with_end_repeats_until_then(play, songs, make_set):
    make_set(songs, until="21:00")
    play("2026-12-31T20:00")
    assert play("2026-12-31T21:00") == ["A", "B", "C"] * 10
    assert not {"A", "B", "C"} & set(play("2026-12-31T22:00"))


def test_shuffled_set_plays_everything_before_repeating(play, songs, make_set):
    make_set(songs, until="23:00", shuffle=True)
    play("2026-12-31T20:00")
    order = play("2026-12-31T23:00")
    rounds = [order[i : i + 3] for i in range(0, len(order), 3)]
    assert all(sorted(r) == ["A", "B", "C"] for r in rounds)
    assert len({tuple(r) for r in rounds}) > 1
    assert all(a != b for a, b in zip(order, order[1:], strict=False))


def test_restart_continues_the_set_but_not_days_later(play, songs, make_set, clock):
    make_set(songs)
    play("2026-12-31T20:00")
    assert play("2026-12-31T20:02") == ["A"]
    play.restart()
    clock.t += 60
    assert play("2026-12-31T20:05") == ["B"]
    play.restart()
    clock.t = ts("2027-01-01T10:00")
    assert not {"A", "B", "C"} & set(play("2027-01-01T11:00"))


def test_joins_a_running_window_but_skips_a_missed_start(play, songs, make_set, clock):
    window = make_set(songs[:1], until="22:00")
    make_set(songs[1:])
    clock.t = ts("2026-12-31T21:00")  # der Sender war um 20 Uhr aus
    assert set(play("2026-12-31T21:10")) == {"A"}
    sets.stop(window)  # beendet heißt beendet, auch wenn der Zeitraum noch läuft
    assert not {"A", "B", "C"} & set(play("2026-12-31T23:00"))


def test_new_set_after_its_time_waits_until_tomorrow(play, songs, make_set, clock):
    clock.t = ts("2026-12-31T20:01")
    make_set(songs)
    assert "A" not in play("2027-01-01T20:00")
    assert play("2027-01-01T20:02") == ["A"]


def test_second_set_interrupts_the_first(play, songs, make_set):
    make_set(songs[:1], until="21:00")
    make_set(songs[1:], time="20:30")
    play("2026-12-31T20:00")
    order = play("2026-12-31T21:00")
    assert order == ["A"] * 15 + ["B", "C"] + ["A"] * 13


def test_edit_keeps_a_running_set_going(play, songs, make_set):
    set_id = make_set(songs)
    play("2026-12-31T20:00")
    assert play("2026-12-31T20:02") == ["A"]
    make_set([songs[2], songs[0], songs[1]], set_id, name="Neuer Name")
    assert play("2026-12-31T20:06") == ["C", "B"]


def test_started_by_hand_and_wishes_in_between(play, songs, make_set, clock):
    set_id = make_set(songs, time=None, days=None)
    assert not {"A", "B", "C"} & set(play("2026-12-31T19:54"))
    assert sets.start(set_id, clock.t)
    assert play("2026-12-31T19:56") == ["A"]
    with db.connect() as con:
        con.execute("INSERT INTO queue (track_id) SELECT id FROM tracks WHERE title = 'Pool 0'")
    assert play("2026-12-31T20:02") == ["Pool 0", "B", "C"]
    assert sets.on_air() == "Set"
    play("2026-12-31T20:04")
    assert sets.on_air() is None


def test_deleted_songs_leave_an_empty_set_silent(play, songs, make_set):
    set_id = make_set(songs, until="22:00")
    with db.connect() as con:
        con.execute("DELETE FROM tracks WHERE title IN ('A', 'B', 'C')")
    assert len(play("2026-12-31T20:30")) == 20
    assert not sets.start(set_id, 0)


def test_two_hour_mix_starts_with_its_announcement(play, songs, make_set, add_track):
    make_set(songs, minutes=120, shuffle=True, intro_id=add_track("jingle", title="Mix-Ansage", enabled=0))
    assert not {"A", "B", "C", "Mix-Ansage"} & set(play("2026-12-31T20:00"))
    mix = play("2026-12-31T22:00")
    assert mix[0] == "Mix-Ansage" and len(mix) == 60
    rounds = [sorted(mix[i : i + 3]) for i in range(1, 58, 3)]
    assert rounds == [["A", "B", "C"]] * 19
    assert not {"A", "B", "C", "Mix-Ansage"} & set(play("2027-01-01T20:00"))
    assert play("2027-01-01T20:02") == ["Mix-Ansage"]


def test_mix_started_by_hand_lasts_for_its_duration(play, songs, make_set, add_track, clock):
    intro = add_track("jingle", title="Mix-Ansage", enabled=0)
    mix = make_set(songs, time=None, days=None, minutes=30, intro_id=intro)
    play("2026-12-31T20:10")
    sets.start(mix, clock.t)
    (row,) = sets.overview(clock.t)
    assert row["ends_at"] == clock.t + 1800 and row["intro"] == "Mix-Ansage"
    assert play("2026-12-31T20:20") == ["Mix-Ansage", "A", "B", "C", "A"]
    play.restart()  # nach einem Neustart geht es ohne neue Ansage weiter
    assert play("2026-12-31T20:40") == ["B", "C", "A", "B", "C", "A", "B", "C", "A", "B"]
    assert not {"A", "B", "C"} & set(play("2026-12-31T21:00"))
    with db.connect() as con:
        con.execute("DELETE FROM tracks WHERE id = ?", (intro,))
    sets.start(mix, clock.t)
    assert play("2026-12-31T21:02") == ["A"]


def test_undisturbed_set_holds_back_ads_and_jingles(play, songs, make_set, add_track, configure):
    add_track("ad", title="Werbung")
    add_track("jingle", title="Station-ID")
    make_set(songs, minutes=60, pure=True, intro_id=add_track("jingle", title="Mix-Ansage", enabled=0))
    play("2026-12-31T19:52")
    configure(jingle_every_songs=2, ads_every_minutes=5)
    assert {"Werbung", "Station-ID"} <= set(play("2026-12-31T20:00"))
    mix = play("2026-12-31T21:00")
    assert mix[0] == "Mix-Ansage" and set(mix[1:]) == {"A", "B", "C"}
    assert {"Werbung", "Station-ID"} <= set(play("2026-12-31T21:08"))
    make_set(songs, minutes=60, time="22:00")
    play("2026-12-31T22:00")
    assert {"Werbung", "Station-ID", "A"} <= set(play("2026-12-31T23:00"))


# --- Mit echtem Ton --------------------------------------------------------------------------


@pytest.fixture
def radio(configure, clock):
    configure(jingle_every_songs=0, ads_every_minutes=0, crossfade_seconds=2)
    clock.t = ts("2026-12-31T19:59:30")
    mixer = Mixer(Rotation(clock), clock)

    def run(until):
        """Die lauteste Frequenz in jeder Sekunde bis `until`."""
        heard = []
        while clock.t < ts(until):
            out = np.concatenate([mixer.render() for _ in range(10)])
            t = np.arange(len(out)) / RATE
            level = {
                f: abs(np.mean(out[:, 0] * np.exp(-2j * np.pi * f * t))) for f in (400, 1000, 1500, 2000)
            }
            heard.append(max(level, key=level.get))
            clock.t += 10 * BLOCK / RATE
        return heard

    mixer.run = run
    yield mixer
    mixer.reset()


def test_punctual_set_cuts_in_when_listeners_have_eight_o_clock(radio, add_track, make_set):
    add_track(real=True, seconds=60, freq=400)
    make_set([add_track(real=True, seconds=20, freq=1000, enabled=0)], mode="now")
    heard = radio.run("2026-12-31T20:00:10")
    assert heard.index(1000) + LISTENER_DELAY == pytest.approx(30, abs=1.5)
    assert set(heard[: heard.index(1000)]) == {400} and set(heard[heard.index(1000) + 1 :]) == {1000}


def test_set_waits_for_the_song_and_replaces_what_was_already_chosen(radio, add_track, make_set):
    running = add_track(real=True, seconds=26.5, freq=400, enabled=0)
    chosen, intro = add_track(real=True, seconds=20, freq=2000), add_track("jingle", real=True, freq=1500)
    make_set([add_track(real=True, seconds=20, freq=1000, enabled=0)])
    with db.connect() as con:
        con.execute("INSERT INTO queue (track_id) VALUES (?)", (running,))
        con.execute(
            "INSERT INTO schedules (track_id, rule, before_id) VALUES (?, 'before', ?)", (intro, chosen)
        )
    assert set(radio.run("2026-12-31T19:59:55")) == {400}
    assert radio.upnext.item.track_id == intro  # kurz vor dem Ende schon ausgesucht
    heard = radio.run("2026-12-31T20:00:10")
    assert [f for i, f in enumerate(heard) if not i or f != heard[i - 1]] == [400, 1000]


def test_announcement_at_the_same_time_introduces_the_set(radio, add_track, make_set):
    add_track(real=True, seconds=60, freq=400)
    spot = add_track("jingle", real=True, seconds=4, freq=1500, enabled=0)
    make_set([add_track(real=True, seconds=20, freq=1000, enabled=0)], mode="now")
    with db.connect() as con:
        con.execute(
            "INSERT INTO schedules (track_id, rule, time, days, mode) VALUES (?, 'time', '20:00', '0123456', 'now')",
            (spot,),
        )
    heard = radio.run("2026-12-31T20:00:10")
    assert [f for i, f in enumerate(heard) if not i or f != heard[i - 1]] == [400, 1500, 1000]


def test_own_announcement_opens_a_punctual_set(radio, add_track, make_set):
    add_track(real=True, seconds=60, freq=400)
    spot = add_track("jingle", real=True, seconds=4, freq=1500, enabled=0)
    make_set([add_track(real=True, seconds=20, freq=1000, enabled=0)], mode="now", minutes=120, intro_id=spot)
    heard = radio.run("2026-12-31T20:00:10")
    assert [f for i, f in enumerate(heard) if not i or f != heard[i - 1]] == [400, 1500, 1000]
    assert heard.index(1500) + LISTENER_DELAY == pytest.approx(30, abs=1.5)


def test_intro_of_the_first_song_comes_first(radio, add_track, make_set):
    add_track(real=True, seconds=60, freq=400)
    spot = add_track("jingle", real=True, seconds=4, freq=1500, enabled=0)
    song = add_track(real=True, seconds=20, freq=1000, enabled=0)
    make_set([song], mode="now")
    with db.connect() as con:
        con.execute("INSERT INTO schedules (track_id, rule, before_id) VALUES (?, 'before', ?)", (spot, song))
    heard = radio.run("2026-12-31T20:00:10")
    assert [f for i, f in enumerate(heard) if not i or f != heard[i - 1]] == [400, 1500, 1000]


# --- Schnittstelle ---------------------------------------------------------------------------


def test_api(login, add_track):
    admin = login("admin")
    a, b, spot = add_track(seconds=100), add_track(seconds=50), add_track("jingle")
    body = {"name": " Abend ", "track_ids": [b, a], "time": "20:00", "days": [4, 0, 4], "until": "22:00"}
    set_id = admin.post("/api/sets", json=body).json()["id"]
    (s,) = admin.get("/api/sets").json()["entries"]
    assert (s["name"], s["track_ids"], s["days"], s["length"]) == ("Abend", [b, a], [0, 4], 150)
    assert s["next_run"].endswith("T20:00") and not s["running"]

    assert admin.put(f"/api/sets/{set_id}", json={"name": "Knopf", "track_ids": [a, b]}).status_code == 204
    (s,) = admin.get("/api/sets").json()["entries"]
    assert (s["name"], s["time"], s["days"], s["until"], s["next_run"]) == ("Knopf", None, [], None, None)

    mix = {
        "name": "Mix",
        "track_ids": [a, b],
        "minutes": 120,
        "intro_id": spot,
        "shuffle": True,
        "pure": True,
    }
    assert admin.put(f"/api/sets/{set_id}", json=mix).status_code == 204
    (s,) = admin.get("/api/sets").json()["entries"]
    assert {k: s[k] for k in mix} == mix and s["intro"] and s["ends_at"] is None

    assert admin.post(f"/api/sets/{set_id}/start").status_code == 204
    assert admin.get("/api/sets").json()["entries"][0]["ends_at"]
    assert admin.get("/api/live").json()["set"] == "Mix"
    assert admin.post(f"/api/sets/{set_id}/stop").status_code == 204
    assert admin.get("/api/live").json()["set"] is None

    yesterday = (dt.date.today() - dt.timedelta(days=1)).isoformat()
    for wrong in (
        {"track_ids": []}, {"track_ids": [a, a]}, {"track_ids": [spot]}, {"track_ids": [999]}, {"name": " "},
        {"days": []}, {"days": [7]}, {"time": None}, {"time": "24:00"}, {"until": "8"}, {"mode": "over"},
        {"days": None, "date": yesterday, "until": None}, {"minutes": 60}, {"until": None, "minutes": 0},
        {"until": None, "minutes": 1441}, {"intro_id": a}, {"intro_id": 999},
    ):  # fmt: skip
        assert admin.post("/api/sets", json={**body, **wrong}).status_code == 422, wrong
    assert admin.put("/api/sets/999", json=body).status_code == 404
    assert admin.delete(f"/api/sets/{set_id}").status_code == 204
    assert admin.post(f"/api/sets/{set_id}/start").status_code == 409
    assert admin.get("/api/sets").json()["entries"] == []

    for method, path in (("GET", "/api/sets"), ("POST", "/api/sets"), ("POST", f"/api/sets/{set_id}/start")):
        assert login("dj").request(method, path, json=body).status_code == 403


def test_one_off_window_can_still_be_created_while_it_runs(login, add_track):
    now = dt.datetime.fromtimestamp(time.time())
    begin, end = now - dt.timedelta(minutes=2), now + dt.timedelta(hours=2)
    body = {"name": "Jetzt", "track_ids": [add_track()], "date": begin.date().isoformat(),
            "time": begin.strftime("%H:%M")}  # fmt: skip
    admin = login("admin")
    assert admin.post("/api/sets", json=body).status_code == 422
    assert admin.post("/api/sets", json={**body, "until": end.strftime("%H:%M")}).status_code == 201
    assert admin.post("/api/sets", json={**body, "minutes": 1}).status_code == 422
    assert admin.post("/api/sets", json={**body, "minutes": 60}).status_code == 201
