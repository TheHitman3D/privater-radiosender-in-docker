import datetime as dt

import numpy as np
import pytest

from app import db
from app.engine import BLOCK, LISTENER_DELAY, RATE, Mixer, soft_limit
from app.rotation import Rotation, cut, get_item


class Clock:
    t = 1_000_000.0

    def __call__(self):
        return self.t


@pytest.fixture
def radio(configure):
    configure(jingle_every_songs=0, ads_every_minutes=0, crossfade_seconds=2)
    clock = Clock()
    mixer = Mixer(Rotation(clock), clock)

    def run(seconds):
        blocks = []
        for _ in range(round(seconds * 10)):
            blocks.append(mixer.render())
            clock.t += BLOCK / RATE
        return np.concatenate(blocks)

    mixer.run = run
    yield mixer
    mixer.reset()


def tone_level(signal, freq):
    """Amplitude einer einzelnen Frequenz im linken Kanal."""
    t = np.arange(len(signal)) / RATE
    return 2 * abs(np.mean(signal[:, 0] * np.exp(-2j * np.pi * freq * t)))


def queue(*ids):
    with db.connect() as con:
        con.executemany("INSERT INTO queue (track_id) VALUES (?)", [(i,) for i in ids])


def test_silence_without_music_then_starts_by_itself(radio, add_track):
    assert not radio.run(1).any()
    add_track(real=True)
    assert tone_level(radio.run(4)[-RATE:], 440) == pytest.approx(0.5, abs=0.02)


def test_first_song_is_shown_right_after_start(radio, add_track):
    song = add_track(real=True, seconds=20)
    radio.run(1)
    assert radio.on_air(delay=5).item.track_id == song


def test_songs_crossfade_without_gap(radio, add_track):
    a, b = add_track(real=True, seconds=6, freq=400), add_track(real=True, seconds=6, freq=1000)
    queue(a, b)
    out = radio.run(9)
    mid = out[int(4.9 * RATE) : int(5.1 * RATE)]
    assert tone_level(mid, 400) == pytest.approx(0.35, abs=0.06)
    assert tone_level(mid, 1000) == pytest.approx(0.35, abs=0.06)
    rms = [np.sqrt(np.mean(x**2)) for x in np.array_split(out[RATE // 2 : 9 * RATE], 80)]
    assert min(rms) > 0.8 * np.median(rms)
    assert tone_level(out[int(7 * RATE) : 8 * RATE], 400) < 0.01


def test_shortened_song_plays_only_its_part_and_fades_out(radio, add_track, configure):
    configure(crossfade_seconds=0)
    song, spot = add_track(real=True, seconds=20, freq=440), add_track("ad", real=True, seconds=5, freq=1000)
    with db.connect() as con:
        row = con.execute("SELECT * FROM tracks WHERE id = ?", (song,)).fetchone()
        con.execute(
            "UPDATE tracks SET cue_in = :cue_in, cue_out = :cue_out, full_in = :full_in, full_out = :full_out "
            "WHERE id = 1",
            cut(row, 4, 14),
        )
    queue(song, spot)
    signal = radio.run(12)
    second = lambda s: tone_level(signal[int(s * RATE) : int((s + 0.2) * RATE)], 440)  # noqa: E731
    assert second(0) < second(1) == pytest.approx(0.5, abs=0.02) == second(6.5)
    assert second(7.5) > second(8.5) > second(9.5) > 0.01
    assert second(10.2) < 0.01 and tone_level(signal[int(10.3 * RATE) : 11 * RATE], 1000) > 0.4


def test_spot_starts_at_full_volume(radio, add_track):
    a, spot = add_track(real=True, seconds=6, freq=400), add_track("ad", real=True, seconds=3, freq=1000)
    queue(a, spot)
    out = radio.run(6)
    assert tone_level(out[int(5.1 * RATE) : int(5.3 * RATE)], 1000) == pytest.approx(0.5, abs=0.03)


def test_overlay_ducks_music_and_restores_it(radio, add_track):
    song, spot = (
        add_track(real=True, seconds=20, freq=400),
        add_track("jingle", real=True, seconds=2, freq=1000),
    )
    queue(song)
    radio.run(2)
    started = radio.on_air().started_at
    radio.play_over(get_item(spot))
    out = radio.run(1.5)[RATE:]
    assert tone_level(out, 1000) == pytest.approx(0.5, abs=0.03)
    assert tone_level(out, 400) == pytest.approx(0.11, abs=0.02)
    state = radio.on_air()
    assert (state.item.track_id, state.overlay.track_id, state.started_at) == (song, spot, started)
    out = radio.run(4)[-RATE:]
    assert tone_level(out, 400) == pytest.approx(0.5, abs=0.03)
    assert tone_level(out, 1000) < 0.01
    assert radio.on_air().overlay is None


def test_play_now_and_skip(radio, add_track):
    song, spot = add_track(real=True, seconds=20, freq=400), add_track("ad", real=True, seconds=10, freq=1000)
    queue(song, song)
    radio.run(2)
    radio.play_now(get_item(spot))
    assert tone_level(radio.run(2)[-RATE // 2 :], 1000) == pytest.approx(0.5, abs=0.03)
    assert radio.on_air().item.track_id == spot
    radio.skip()
    out = radio.run(2)[-RATE // 2 :]
    assert tone_level(out, 400) == pytest.approx(0.5, abs=0.03)
    assert tone_level(out, 1000) < 0.01


def scheduled(track, mode, radio, seconds):
    """Plant eine Ansage so, dass sie bei den Hörern in `seconds` Sekunden ankommen soll."""
    at = dt.datetime.fromtimestamp(radio.clock.t + seconds)
    radio.clock.t += -(at.second + at.microsecond / 1e6) % 60  # Pläne gelten auf die Minute genau
    at = dt.datetime.fromtimestamp(radio.clock.t + seconds)
    radio.rotation.clockwork.checked_until = radio.clock.t
    with db.connect() as con:
        con.execute(
            "INSERT INTO schedules (track_id, rule, time, days, mode) VALUES (?, 'time', ?, '0123456', ?)",
            (track, at.strftime("%H:%M"), mode),
        )


def test_scheduled_overlay_reaches_listeners_on_time(radio, add_track):
    queue(add_track(real=True, seconds=60, freq=400))
    spot = add_track("jingle", real=True, seconds=2, freq=1000, enabled=0)
    radio.run(1)
    scheduled(spot, "over", radio, seconds=10)
    out = radio.run(12)
    start = next(i for i in range(120) if tone_level(out[i * BLOCK : (i + 1) * BLOCK], 1000) > 0.3) / 10
    assert start + LISTENER_DELAY == pytest.approx(10, abs=1.2)
    with db.connect() as con:
        assert con.execute("SELECT play_count FROM tracks WHERE id = ?", (spot,)).fetchone()[0] == 1


def test_scheduled_spots_at_the_same_time_do_not_talk_over_each_other(radio, add_track):
    queue(add_track(real=True, seconds=60, freq=400))
    spots = [add_track("jingle", real=True, seconds=2, freq=f, enabled=0) for f in (1000, 1500, 2000)]
    radio.run(1)
    for spot, mode in zip(spots, ("now", "over", "now"), strict=True):
        scheduled(spot, mode, radio, seconds=10)
    out = radio.run(20)
    blocks = [out[i * BLOCK : (i + 1) * BLOCK] for i in range(200)]
    heard = [[f for f in (1000, 1500, 2000) if tone_level(b, f) > 0.2] for b in blocks]
    assert max(len(h) for h in heard) == 1
    assert {f for h in heard for f in h} == {1000, 1500, 2000}


def test_scheduled_spots_run_after_the_song_and_before_wishes(radio, add_track):
    queue(add_track(real=True, seconds=12, freq=400), add_track(real=True, seconds=20, freq=1000))
    spots = [add_track("jingle", real=True, seconds=2, freq=f, enabled=0) for f in (1500, 2000)]
    radio.run(1)
    for spot in spots:
        scheduled(spot, "next", radio, seconds=10)
    out = radio.run(20)
    seconds = [out[i * RATE : (i + 1) * RATE] for i in range(20)]
    heard = [max((400, 1000, 1500, 2000), key=lambda f: tone_level(s, f)) for s in seconds]
    assert [f for i, f in enumerate(heard) if i == 0 or f != heard[i - 1]] == [400, 1500, 2000, 1000]


def test_spot_after_a_song_runs_between_it_and_the_next(radio, add_track):
    song = add_track(real=True, seconds=6, freq=400)
    spot = add_track("jingle", real=True, seconds=3, freq=1500, enabled=0)
    with db.connect() as con:
        con.execute("INSERT INTO schedules (track_id, rule, song_id) VALUES (?, 'after', ?)", (spot, song))
    queue(song, add_track(real=True, seconds=6, freq=1000))
    out = radio.run(13)
    seconds = [out[i * RATE : (i + 1) * RATE] for i in range(13)]
    heard = [max((400, 1000, 1500), key=lambda f: tone_level(s, f)) for s in seconds]
    assert [f for i, f in enumerate(heard) if i == 0 or f != heard[i - 1]] == [400, 1500, 1000]


def test_spot_waits_for_overlay_at_end_of_song(radio, add_track):
    ad = add_track("ad", real=True, seconds=2, freq=1500)
    queue(add_track(real=True, seconds=6, freq=400), ad)
    over = add_track("jingle", real=True, seconds=4, freq=1000)
    radio.run(3)
    radio.play_over(get_item(over))
    out = radio.run(9)
    blocks = [out[i * BLOCK : (i + 1) * BLOCK] for i in range(90)]
    assert not any(tone_level(b, 1000) > 0.2 and tone_level(b, 1500) > 0.2 for b in blocks)
    assert any(tone_level(b, 1500) > 0.4 for b in blocks)


def test_missing_file_does_not_stop_the_show(radio, add_track):
    queue(add_track(seconds=5), add_track(real=True, seconds=5))
    assert tone_level(radio.run(3)[-RATE:], 440) == pytest.approx(0.5, abs=0.02)


def test_many_transitions_leave_no_processes_behind(radio, add_track):
    for _ in range(3):
        add_track(real=True, seconds=3)
    radio.run(60)
    assert len(radio.fading) <= 1
    with db.connect() as con:
        assert con.execute("SELECT count(*) FROM plays").fetchone()[0] >= 25


def test_soft_limit_keeps_quiet_parts_and_never_clips():
    x = np.array([[0.5, -0.5], [1.7, -3.0]], dtype=np.float32)
    y = soft_limit(x.copy())
    assert (y[0] == x[0]).all()
    assert 0.8 < y[1][0] < 1 and -1 <= y[1][1] < -0.8
