import subprocess
import time

import numpy as np
import pytest

from app import check, config, db, fingerprint, names
from app.ingest import Ingest


@pytest.fixture
def melody(tmp_path):
    """Kleine Zufallsmelodie mit Begleitung; gleiche Nummer, gleiche Aufnahme."""

    def make(seed, name, seconds=30, *args):
        rng = np.random.default_rng(seed)
        rate, step = 22050, 0.25
        t = np.arange(int(step * rate)) / rate
        parts = []
        for _ in range(int(seconds / step)):
            notes = 220 * 2 ** (rng.integers(0, 36, 3) / 12)
            parts.append(sum(np.sin(2 * np.pi * f * t) + np.sin(4 * np.pi * f * t) / 2 for f in notes))
        pcm = (np.concatenate(parts) * 4000).astype("<i2").tobytes()
        path = tmp_path / name
        subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-f", "s16le", "-ar", str(rate), "-ac", "1", "-i", "pipe:0", *args,
             str(path)],
            input=pcm, check=True,
        )  # fmt: skip
        return path

    return make


@pytest.fixture
def store(melody, add_track):
    """Legt eine Melodie samt Fingerabdruck in den Pool."""

    def add(seed, title, artist="", ext="mp3", *args, seconds=30):
        track = add_track(title=title, artist=artist, seconds=seconds)
        file = f"{track}.{ext}"
        melody(seed, file, seconds, *args).rename(config.MEDIA_DIR / file)
        with db.connect() as con:
            con.execute("UPDATE tracks SET file = ? WHERE id = ?", (file, track))
        return track

    return add


@pytest.fixture
def run_check():
    def run():
        c = check.Check()
        c.start()
        deadline = time.time() + 30
        while c.state == "running":
            assert time.time() < deadline
            time.sleep(0.02)
        assert c.state == "done"
        return c

    return run


def ids(group):
    return [t["id"] for t in group["tracks"]]


def test_same_recording_is_found_in_any_shape(melody):
    prints = {
        1: fingerprint.compute(melody(1, "a.flac")),
        2: fingerprint.compute(melody(1, "b.mp3", 30, "-b:a", "48k", "-af", "volume=-12dB")),
        3: fingerprint.compute(melody(1, "c.opus", 30, "-af", "adelay=2300:all=1", "-b:a", "32k")),
        4: fingerprint.compute(melody(1, "d.mp3", 14)),
        5: fingerprint.compute(melody(2, "e.mp3")),
        6: fingerprint.compute(melody(3, "f.mp3")),
        7: fingerprint.compute(melody(1, "g.mp3", 1)),  # zu kurz für einen Fingerabdruck
    }
    found = {(m.a, m.b): m.same for m in fingerprint.matches(prints)}
    found = {(min(p), max(p)): same for p, same in found.items()}
    assert found == {(1, 2): True, (1, 3): True, (2, 3): True, (1, 4): False, (2, 4): False, (3, 4): False}
    assert {(m.a, m.b) for m in fingerprint.matches(prints, only=5)} == set()
    assert len(fingerprint.matches(prints, only=4)) == 3


@pytest.mark.parametrize(
    ("a", "b", "same"),
    [
        (("Beyoncé", "Halo"), ("beyonce", "Halo (Official Video)"), True),
        (("", "Queen - Radio Ga Ga"), ("Queen", "Radio Ga Ga"), True),
        (("Queen, David Bowie", "Under Pressure"), ("Queen", "Under Pressure (feat. David Bowie)"), True),
        (("Halo", "Beyoncé"), ("Beyoncé", "Halo"), True),
        (("", "Halo"), ("Beyoncé", "Halo"), True),
        (("Adele", "Hello"), ("Lionel Richie", "Hello"), False),
        (("Queen", "Radio Ga Ga"), ("Queen", "Radio Ga Ga (Live)"), False),
        (("", "???"), ("", "!!!"), False),
    ],
)
def test_same_names(a, b, same):
    tracks = [{"id": i, "artist": artist, "title": title} for i, (artist, title) in enumerate((a, b))]
    assert bool(check._same_names(tracks)) == same


def test_title_without_artist_does_not_link_two_different_songs():
    tracks = [("Adele", "Hello"), ("Lionel Richie", "Hello"), ("", "Hello")]
    assert check._same_names([{"id": i, "artist": a, "title": t} for i, (a, t) in enumerate(tracks)]) == set()


@pytest.mark.parametrize(
    ("artist", "title", "expected"),
    [
        ("", "Band - Lied (Official Video)", ("Band", "Lied")),
        ("Band", "Band – Lied [HD]", ("Band", "Lied")),
        ("Band", "Teil 1 - Der Anfang", ("Band", "Teil 1 - Der Anfang")),
        ("Band", "Lied (Live)", ("Band", "Lied (Live)")),
        ("Band", "(Video)", ("Band", "(Video)")),
    ],
)
def test_tidy(artist, title, expected):
    assert names.tidy(artist, title) == expected


def test_suggests_the_best_copy_and_leaves_other_recordings_alone(store, run_check):
    weak = store(1, "Lied", "Band", "mp3", "-b:a", "48k")
    best = store(1, "Band - Lied (Official Video)", "", "flac")
    live = store(2, "Lied", "Band")
    store(3, "Etwas anderes", "Band")
    c = run_check()
    assert (c.done, c.total) == (4, 4)
    result = c.status()
    (group,) = result["groups"]
    assert ids(group)[0] == best and set(ids(group)) == {weak, best, live}
    assert {t["id"]: t["keep"] for t in group["tracks"]} == {best: True, weak: False, live: True}
    assert group["kind"] == "name"
    assert [(n["id"], n["artist"], n["title"]) for n in result["names"]] == [(best, "Band", "Lied")]
    assert (run_check().total, result["tracks"]) == (0, 4)  # beim zweiten Mal ist nichts mehr zu lesen


def test_cleaning_up_keeps_sets_plans_and_queue_intact(store, run_check, add_track):
    keep, drop, other = store(1, "Lied"), store(1, "Lied (Audio)", "Band", "ogg"), store(2, "Lied", "Band")
    spots = [add_track("jingle"), add_track("jingle")]
    with db.connect() as con:
        con.execute("UPDATE tracks SET enabled = 0 WHERE id = ?", (keep,))
        con.execute("UPDATE tracks SET last_played = 77 WHERE id = ?", (drop,))
        con.execute("INSERT INTO queue (track_id) VALUES (?)", (drop,))
        con.executemany("INSERT INTO sets (id, name, mode, shuffle) VALUES (?, 'S', 'next', 0)", [(1,), (2,)])
        con.executemany(
            "INSERT INTO set_tracks (set_id, track_id, position) VALUES (?, ?, ?)",
            [(1, other, 0), (1, drop, 1), (2, keep, 0), (2, drop, 1)],
        )
        con.executemany(
            "INSERT INTO schedules (track_id, rule, song_id) VALUES (?, ?, ?)",
            [
                (spots[0], "before", keep),
                (spots[0], "before", drop),
                (spots[0], "after", drop),
                (spots[1], "before", drop),
            ],
        )
        file = con.execute("SELECT file FROM tracks WHERE id = ?", (drop,)).fetchone()["file"]
    assert run_check().status()["groups"]

    for wrong in (([], {drop: keep}), ([keep], {drop: other}), ([keep], {keep: keep}), ([keep], {999: keep})):
        with pytest.raises(check.CheckError):
            check.resolve(*wrong)
    check.resolve([keep, other], {drop: keep})

    with db.connect() as con:
        t = dict(con.execute("SELECT * FROM tracks WHERE id = ?", (keep,)).fetchone())
        assert (t["artist"], t["title"], t["enabled"], t["last_played"]) == ("Band", "Lied (Audio)", 1, 77)
        assert not con.execute("SELECT 1 FROM tracks WHERE id = ?", (drop,)).fetchone()
        assert [r["track_id"] for r in con.execute("SELECT track_id FROM queue")] == [keep]
        rows = con.execute("SELECT set_id, track_id FROM set_tracks ORDER BY set_id, position").fetchall()
        assert [tuple(r) for r in rows] == [(1, other), (1, keep), (2, keep)]
        rows = con.execute("SELECT track_id, rule, song_id FROM schedules ORDER BY track_id, rule").fetchall()
        assert [tuple(r) for r in rows] == [
            (spots[0], "after", keep),
            (spots[0], "before", keep),
            (spots[1], "before", keep),
        ]
    assert not (config.MEDIA_DIR / file).exists()
    assert run_check().status()["groups"] == []  # „Lied“ gibt es jetzt zweimal, aber das ist so gewollt


def test_new_upload_points_out_that_the_song_exists(melody, store, run_check, server):
    store(1, "Lied", "Band", "flac")
    run_check()
    intake, seen = Ingest(), []
    for seed, name in ((1, "Unbekannt.mp3"), (2, "Band - Lied.mp3"), (3, "Neu.mp3")):
        upload = config.TMP_DIR / f"up-{name}"
        melody(seed, name).rename(upload)
        job = intake.add_file(1, upload, name, "music")
        while job.state not in ("done", "error"):
            time.sleep(0.02)
        seen.append((job.state, job.note))
    assert seen[0] == ("done", "Klingt wie „Band – Lied“, das schon im Pool ist.")
    assert seen[1] == ("done", "Das Lied gibt es schon in einer anderen Aufnahme: „Band – Lied“.")
    assert seen[2] == ("done", "")


def test_api(login, store, add_track):
    admin = login("admin")
    a, b = store(1, "Eins (Official Video)", "Band"), store(1, "Zwei", "Band")
    broken = add_track(title="Ohne Datei")
    assert admin.get("/api/check").json()["state"] == "idle"
    assert admin.post("/api/check").status_code == 202
    while (status := admin.get("/api/check").json())["state"] == "running":
        time.sleep(0.05)
    assert status["state"] == "done" and status["total"] == 3
    (group,) = status["groups"]
    assert group["kind"] == "same" and ids(group) == [a, b]
    assert [n["title"] for n in status["names"]] == ["Eins"]

    assert admin.post(f"/api/check/names/{a}/fine").status_code == 204
    r = admin.post("/api/check/resolve", json=[{"keep": [a], "drop": {b: broken}}])
    assert r.status_code == 409 and "bleiben" in r.text
    assert admin.post("/api/check/resolve", json=[{"keep": [a], "drop": {b: a}}]).status_code == 204
    status = admin.get("/api/check").json()
    assert status["groups"] == status["names"] == [] and status["tracks"] == 2
    assert login("dj").post("/api/check").status_code == 403
    assert login("dj").post("/api/check/resolve", json=[]).status_code == 403
