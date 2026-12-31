import json
import sys
import time

import pytest

from app import db, ingest, wishes

VIDEO = "dQw4w9WgXcQ"
SONG = {"artist": "Marlene Voss", "title": "Drei Uhr früh"}


def queue():
    with db.connect() as con:
        return [tuple(r) for r in con.execute("SELECT track_id, added_by FROM queue ORDER BY id")]


@pytest.fixture
def youtube(monkeypatch, tone):
    """Statt YouTube liefert eine lokale Datei den Ton; ohne Datei scheitert der Download."""
    files = {}

    def download(self, job, video):
        if video not in files:
            raise ingest.IngestError("YouTube-Download fehlgeschlagen: Video unavailable")
        path = tone(f"{video}.mp3", seconds=2)
        self._store(job, path, f"yt:{video}", SONG["artist"], SONG["title"])

    monkeypatch.setattr(ingest.Ingest, "_from_youtube", download)
    return files


def settled(admin, wish):
    """Wartet, bis der Download durch ist, und liefert den Wunsch, falls er noch offen ist."""
    for _ in range(500):
        found = next((w for w in admin.get("/api/wishes").json() if w["id"] == wish), None)
        if not found or found["state"] != "loading":
            return found
        time.sleep(0.02)
    raise AssertionError("Download hängt")


def test_wish_from_pool_is_accepted_with_one_click(login, add_track):
    admin, oma = login("admin"), login("oma")
    track = add_track(title="Drei Uhr früh (Official Video)", artist="Marlene Voss, Trio")
    wish = oma.post("/api/wishes", json={"artist": " marlene voss ", "title": "drei uhr FRÜH"}).json()["id"]
    (listed,) = admin.get("/api/wishes").json()
    assert (listed["user_name"], listed["track"]["id"]) == ("oma", track)
    assert oma.get("/api/wishes/mine").json()[0]["state"] == "open"
    assert admin.post(f"/api/wishes/{wish}/accept").json() == {"state": "accepted"}
    assert queue() == [(track, oma.get("/api/me").json()["id"])]
    assert oma.get("/api/wishes/mine").json()[0]["state"] == "accepted"
    assert admin.get("/api/wishes").json() == []
    assert admin.post(f"/api/wishes/{wish}/accept").status_code == 409  # Doppelklick
    assert len(queue()) == 1


def test_wish_with_link_is_downloaded_and_played(login, youtube):
    youtube[VIDEO] = True
    admin, oma = login("admin"), login("oma")
    url = f"https://youtu.be/{VIDEO}?si=abc"
    wish = oma.post("/api/wishes", json={**SONG, "url": url}).json()["id"]
    assert admin.post(f"/api/wishes/{wish}/accept").json() == {"state": "loading"}
    assert settled(admin, wish) is None
    assert oma.get("/api/wishes/mine").json()[0]["state"] == "accepted"
    ((track, by),) = queue()
    assert by == oma.get("/api/me").json()["id"]
    # Derselbe Wunsch noch einmal: jetzt aus dem Pool, ohne neuen Download
    again = oma.post("/api/wishes", json={"artist": "x", "title": "y", "url": url}).json()["id"]
    assert admin.post(f"/api/wishes/{again}/accept").json() == {"state": "accepted"}
    assert [t for t, _ in queue()] == [track, track]


def test_accepted_wish_can_play_next(login, add_track, youtube):
    youtube[VIDEO] = True
    admin, oma, dj = login("admin"), login("oma"), login("dj")
    pool = [add_track(title=t) for t in ("Eins", "Zwei", "Drei")]
    for track in pool[:2]:
        dj.post(f"/api/queue/{track}")

    def order():
        return [q["title"] for q in admin.get("/api/live").json()["queue"]]

    wish = oma.post("/api/wishes", json={"artist": "x", "title": "Drei", "url": ""}).json()["id"]
    loaded = oma.post("/api/wishes", json={**SONG, "url": f"https://youtu.be/{VIDEO}"}).json()["id"]
    assert admin.post(f"/api/wishes/{loaded}/accept", json={"first": True}).json() == {"state": "loading"}
    assert settled(admin, loaded) is None
    assert order() == [SONG["title"], "Eins", "Zwei"]
    url = f"https://youtu.be/{VIDEO}"
    assert (
        admin.post(f"/api/wishes/{wish}/accept", json={"url": url, "first": False}).json()["state"]
        == "accepted"
    )
    assert order() == [SONG["title"], "Eins", "Zwei", SONG["title"]]

    # Auch von Hand: aus dem Pool und innerhalb der Warteschlange, aber nur als Admin
    assert dj.post(f"/api/queue/{pool[2]}?first=true").status_code == 403
    assert admin.post(f"/api/queue/{pool[2]}?first=true").status_code == 204
    zwei = next(q["id"] for q in admin.get("/api/live").json()["queue"] if q["title"] == "Zwei")
    assert dj.post(f"/api/queue/{zwei}/first").status_code == 403
    assert admin.post(f"/api/queue/{zwei}/first").status_code == 204
    assert order() == ["Zwei", "Drei", SONG["title"], "Eins", SONG["title"]]
    assert admin.post("/api/queue/9999/first").status_code == 404


def test_failed_download_reopens_the_wish(login, youtube):
    admin, oma = login("admin"), login("oma")
    wish = oma.post("/api/wishes", json={**SONG, "url": f"https://youtu.be/{VIDEO}"}).json()["id"]
    admin.post(f"/api/wishes/{wish}/accept")
    reopened = settled(admin, wish)
    assert reopened["state"] == "open" and "Video unavailable" in reopened["error"]
    assert queue() == []
    youtube["AAAAAAAAAAA"] = True  # der Admin sucht eine andere Aufnahme aus
    r = admin.post(f"/api/wishes/{wish}/accept", json={"url": "https://www.youtube.com/watch?v=AAAAAAAAAAA"})
    assert r.json() == {"state": "loading"}
    assert settled(admin, wish) is None and len(queue()) == 1


def test_wish_without_link_needs_a_choice(login, monkeypatch, configure):
    configure(max_music_seconds=600)
    admin, oma = login("admin"), login("oma")
    wish = oma.post("/api/wishes", json=SONG).json()["id"]
    assert admin.post(f"/api/wishes/{wish}/accept").status_code == 409
    assert admin.post(f"/api/wishes/{wish}/accept", json={"url": "https://example.com"}).status_code == 422
    found = {"entries": [
        {"id": VIDEO, "title": "Drei Uhr früh", "channel": "Marlene Voss", "duration": 200.0},
        {"id": "AAAAAAAAAAA", "title": "10 Stunden", "uploader": "x", "duration": 36000},
        {"id": "BBBBBBBBBBB", "title": "Live", "live_status": "is_live"},
        {"id": "UCkanal", "title": "Kanal"},
    ]}  # fmt: skip
    asked = []

    def fake(*args):
        asked.append(args[-1])
        return [sys.executable, "-c", f"print({json.dumps(found)!r})"]

    monkeypatch.setattr(ingest, "_ytdlp", fake)
    hits = admin.get(f"/api/wishes/{wish}/search").json()
    assert asked == ["ytsearch6:Marlene Voss Drei Uhr früh"]
    assert [(h["video"], h["channel"], h["too_long"]) for h in hits] == [
        (VIDEO, "Marlene Voss", False),
        ("AAAAAAAAAAA", "x", True),
    ]
    monkeypatch.setattr(
        ingest, "_ytdlp", lambda *_: [sys.executable, "-c", "raise SystemExit('ERROR: Bot?')"]
    )
    r = admin.get(f"/api/wishes/{wish}/search")
    assert r.status_code == 422 and r.text == "YouTube-Suche fehlgeschlagen: Bot?"


def test_limits_decline_and_withdraw(login):
    admin, oma, dj = login("admin"), login("oma"), login("dj")
    ids = [oma.post("/api/wishes", json=SONG).json()["id"] for _ in range(wishes.MAX_OPEN)]
    r = oma.post("/api/wishes", json=SONG)
    assert r.status_code == 409 and "offene Wünsche" in r.text
    assert admin.post(f"/api/wishes/{ids[0]}/decline").status_code == 204
    dj.delete(f"/api/wishes/{ids[1]}")  # fremde Wünsche bleiben
    assert len(admin.get("/api/wishes").json()) == wishes.MAX_OPEN - 1
    oma.delete(f"/api/wishes/{ids[1]}")
    assert len(admin.get("/api/wishes").json()) == wishes.MAX_OPEN - 2
    states = {w["id"]: w["state"] for w in oma.get("/api/wishes/mine").json()}
    assert states[ids[0]] == "declined" and ids[1] not in states
    assert dj.get("/api/wishes/mine").json() == []
    for path in ("/api/wishes", f"/api/wishes/{ids[2]}/search"):
        assert oma.get(path).status_code == dj.get(path).status_code == 403
    for action in ("accept", "decline"):
        assert oma.post(f"/api/wishes/{ids[2]}/{action}").status_code == 403


def test_bad_wishes_are_refused(login):
    oma = login("oma")
    for change in ({"artist": ""}, {"title": "   "}, {"title": "x" * 121}):
        assert oma.post("/api/wishes", json={**SONG, **change}).status_code == 422
    r = oma.post("/api/wishes", json={**SONG, "url": "https://example.com/lied.mp3"})
    assert r.status_code == 422 and "YouTube" in r.text
    assert oma.get("/api/wishes/mine").json() == []


def test_interrupted_download_is_open_again_after_restart(login):
    wish = login("oma").post("/api/wishes", json=SONG).json()["id"]
    with db.connect() as con:
        con.execute("UPDATE wishes SET state = 'loading'")
    wishes.reopen_interrupted()
    assert login("admin").get("/api/wishes").json()[0]["id"] == wish
    assert wishes.get_open(wish)


@pytest.mark.parametrize(
    ("artist", "title", "found"),
    [
        ("Beyonce", "halo", True),
        ("BEYONCÉ", "Halo!", True),
        ("Beyoncé feat. X", "Halo", True),
        ("Bey", "Halo", False),
        ("Beyoncé", "Halo (Remix)", False),
        ("Jemand", "Halo", False),
    ],
)
def test_finding_songs_in_the_pool(login, add_track, artist, title, found):
    login("admin")
    add_track(title="Halo", artist="Beyoncé")
    login("oma").post("/api/wishes", json={"artist": artist, "title": title})
    assert bool(wishes.pending()[0]["track"]) is found
