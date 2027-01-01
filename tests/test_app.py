"""Anmeldung der Android-App, abgeschaltete Stream-Adressen und Bilder zu den Liedern."""

import subprocess
import time

import pytest
from conftest import PW
from fastapi.testclient import TestClient

from app import config, covers, db
from app.engine import Broadcaster
from app.main import app


def key_of(name):
    with db.connect() as con:
        return con.execute("SELECT stream_key FROM users WHERE name = ?", (name,)).fetchone()[0]


@pytest.fixture
def phone(server):
    """Die App schickt nur ihr Cookie und den Namen des Telefons."""

    def signed_in(name="dj"):
        client = TestClient(app, headers={"user-agent": "Privatradio-App"})
        r = client.post("/api/login", json={"name": name, "password": PW, "app": "Pixel 9"})
        assert r.json() == {"role": "listener"}
        assert f"max-age={config.DEVICE_DAYS * 86400}" in r.headers["set-cookie"].lower()
        return client

    return signed_in


def test_app_may_only_listen_and_can_be_locked_out(login, phone):
    admin, client = login("admin"), phone("admin")
    me = client.get("/api/me").json()
    assert (me["name"], me["role"], me["via"], me["stream_key"]) == ("admin", "listener", "app", None)
    assert client.head("/stream.mp3").status_code == client.get("/api/now").status_code == 200
    for path in ("/api/tracks", "/api/users", "/api/live", "/api/settings"):
        assert client.get(path).status_code == 403
    (device,) = next(u for u in admin.get("/api/users").json() if u["name"] == "admin")["devices"]
    assert device["device"] == "App auf Pixel 9"
    assert admin.delete(f"/api/devices/{device['id']}").status_code == 204
    assert client.get("/api/now").status_code == client.head("/stream.mp3").status_code == 401


def test_invite_can_be_redeemed_in_the_app(login, server):
    admin = login("admin")
    token = admin.post("/api/invites", json={"name": "Anna"}).json()["path"].split("#")[1]
    client = TestClient(app)
    assert client.post("/api/login/link", json={"token": token, "app": "Pixel 9"}).status_code == 204
    assert client.get("/api/me").json()["via"] == "app"
    anna = next(u for u in admin.get("/api/users").json() if u["name"] == "Anna")
    assert [d["device"] for d in anna["devices"]] == ["App auf Pixel 9"] and not anna["invites"]
    assert TestClient(app).post("/api/login/link", json={"token": token, "app": "x"}).status_code == 410


def test_stream_address_works_only_if_allowed(login, server):
    admin, dj = login("admin"), login("dj")
    address = f"/stream.mp3?key={key_of('dj')}"
    assert dj.get("/api/me").json()["stream_key"] is None
    assert server.head(address).status_code == 401

    assert admin.put("/api/settings", json={"stream_links": True}).is_success
    assert dj.get("/api/me").json()["stream_key"] == key_of("dj")
    assert server.head(address).status_code == 200
    assert server.head("/stream.mp3?key=falsch").status_code == 401
    # Hörer bekommen keine, und eine früher kopierte gilt nicht mehr
    assert login("oma").get("/api/me").json()["stream_key"] is None
    assert server.head(f"/stream.mp3?key={key_of('oma')}").status_code == 401

    assert admin.put("/api/settings", json={"stream_links": False}).is_success
    assert server.head(address).status_code == 401


def test_stream_address_plays_on_one_device_at_a_time():
    b = Broadcaster()
    website, first, other = b.subscribe(1, "dj"), b.subscribe(1, "dj", by_key=True), b.subscribe(2, "x", True)
    second = b.subscribe(1, "dj", by_key=True)
    assert b.listeners == {website, other, second}
    assert first.queue.get_nowait() is None  # Ende der Übertragung
    b.kick_keys()
    assert b.listeners == {website}


def test_app_tells_its_own_delay(phone):
    client = phone()
    assert client.get("/api/now?delay=12.5").status_code == 200
    assert client.get("/api/now?delay=-1").status_code == client.get("/api/now?delay=999").status_code == 422


def size_of(jpeg):
    r = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "stream=codec_name,width,height", "-of", "csv=p=0", "-"],
        input=jpeg, capture_output=True, text=False,
    )  # fmt: skip
    return r.stdout.decode().strip()


@pytest.fixture
def picture(tmp_path):
    path = tmp_path / "bild.jpg"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=s=640x360", "-frames:v", "1", str(path)],
        check=True,
    )
    return path


def insert(file, source, kind="music"):
    with db.connect() as con:
        return con.execute(
            "INSERT INTO tracks (kind, title, file, source, duration, cue_in, cue_out, gain_db, added_at) "
            "VALUES (?, 'x', ?, ?, 1, 0, 1, 0, ?)",
            (kind, file, source, time.time()),
        ).lastrowid


def test_cover_from_the_file(login, phone, tone, picture):
    song = config.MEDIA_DIR / "mit.mp3"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(tone("a.mp3", 1)), "-i", str(picture), "-map", "0:a", "-map", "1:v",
         "-c", "copy", "-disposition:v", "attached_pic", str(song)],
        check=True,
    )  # fmt: skip
    tone("b.mp3", 1).rename(config.MEDIA_DIR / "ohne.mp3")
    with_cover, without, spot = insert("mit.mp3", "1"), insert("ohne.mp3", "2"), insert("mit.mp3", "3", "ad")
    client = phone()
    r = client.get(f"/api/tracks/{with_cover}/cover")
    assert r.headers["content-type"] == "image/jpeg" and size_of(r.content) == "mjpeg,512,512"
    for other in (without, spot, 999):
        assert client.get(f"/api/tracks/{other}/cover").status_code == 404
    assert TestClient(app).get(f"/api/tracks/{with_cover}/cover").status_code == 401
    assert login("admin").delete(f"/api/tracks/{with_cover}").status_code == 204
    assert not (config.DATA_DIR / "covers" / "mit.jpg").exists()


def test_cover_from_youtube(phone, picture, monkeypatch):
    asked, online = [], False

    def urlopen(url, timeout):
        asked.append(url)
        if not online:
            raise covers.urllib.error.URLError("kein Netz")
        if "hq720" in url:
            raise covers.urllib.error.HTTPError(url, 404, "", {}, None)
        return picture.open("rb")

    monkeypatch.setattr(covers.urllib.request, "urlopen", urlopen)
    song = insert("yt.webm", "yt:abcdefghijk")
    client = phone()
    assert client.get(f"/api/tracks/{song}/cover").status_code == 404
    online = True  # ein Netzfehler wird nicht als „hat kein Bild“ gemerkt
    for _ in range(2):
        assert size_of(client.get(f"/api/tracks/{song}/cover").content) == "mjpeg,512,512"
    assert asked == ["https://i.ytimg.com/vi/abcdefghijk/hq720.jpg"] * 2 + [
        "https://i.ytimg.com/vi/abcdefghijk/mqdefault.jpg"
    ]


def test_broken_picture_is_harmless(phone, monkeypatch):
    class Junk:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def read(self, _):
            return b"#EXTM3U\nfile:///etc/passwd"

    monkeypatch.setattr(covers.urllib.request, "urlopen", lambda *_, **__: Junk())
    song = insert("yt.webm", "yt:abcdefghijk")
    assert phone().get(f"/api/tracks/{song}/cover").status_code == 404
