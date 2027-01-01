import threading
import time

import pytest
from conftest import PW
from fastapi.testclient import TestClient

from app import auth, config, db
from app.main import app

PHONE = (
    "Mozilla/5.0 (Linux; Android 15) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0 Mobile Safari/537.36"
)


def token_of(response):
    assert response.status_code == 201, response.text
    path, token = response.json()["path"].split("#")
    assert path == "/einladung"
    return token


@pytest.fixture
def device(server):
    def new(token=None, agent=PHONE):
        client = TestClient(app, headers={"user-agent": agent})
        if token:
            assert client.post("/api/login/link", json={"token": token}).status_code == 204
        return client

    return new


def test_link_unlocks_exactly_one_device(login, device):
    admin = login("admin")
    token = token_of(admin.post("/api/invites", json={"name": "Anna"}))

    phone = device()
    for _ in range(3):  # Nachsehen, etwa durch eine Link-Vorschau, verbraucht nichts
        assert phone.get("/einladung").status_code == 200
        r = phone.post("/api/login/link/check", json={"token": token})
        assert r.json() == {"name": "Anna", "signed_in_as": None}
    assert phone.get("/api/me").status_code == 401

    r = phone.post("/api/login/link", json={"token": token})
    assert r.status_code == 204
    assert f"max-age={config.DEVICE_DAYS * 86400}" in r.headers["set-cookie"].lower()
    me = phone.get("/api/me").json()
    assert (me["name"], me["role"], me["via"]) == ("Anna", "listener", "link")
    assert me["stream_key"] is None  # sie würde auf beliebig vielen Geräten funktionieren
    assert phone.head("/stream.mp3").status_code == 200
    assert phone.get("/api/tracks").status_code == 403

    other = device()
    for path in ("/api/login/link/check", "/api/login/link"):
        r = other.post(path, json={"token": token})
        assert r.status_code == 410 and "schon benutzt" in r.json()["detail"]
    assert other.get("/api/me").status_code == 401


def test_second_device_needs_its_own_link(login, device):
    admin = login("admin")
    phone = device(token_of(admin.post("/api/invites", json={"name": "Anna"})))
    anna = next(u for u in admin.get("/api/users").json() if u["name"] == "Anna")
    assert not anna["has_password"]
    laptop = device(
        token_of(admin.post(f"/api/users/{anna['id']}/invites")), "Mozilla/5.0 (Windows) Firefox/140"
    )
    anna = next(u for u in admin.get("/api/users").json() if u["name"] == "Anna")
    assert sorted(d["device"] for d in anna["devices"]) == ["Android, Chrome", "Windows, Firefox"]
    assert anna["invites"] == []

    lost = next(d["id"] for d in anna["devices"] if "Android" in d["device"])
    assert admin.delete(f"/api/devices/{lost}").status_code == 204
    assert phone.get("/api/me").status_code == 401
    assert laptop.get("/api/me").status_code == 200


def test_two_clicks_at_the_same_time_unlock_only_one(login):
    login("admin")
    token, _ = auth.create_invite(auth.create_user("Anna", None, "listener"))
    results = []
    start = threading.Barrier(8)

    def click():
        start.wait()
        results.append(auth.redeem_invite(token, "Handy"))

    threads = [threading.Thread(target=click) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(results) == 8 and sum(r is not None for r in results) == 1


def test_device_stays_signed_in_as_long_as_it_is_used(login, device, monkeypatch):
    phone = device(token_of(login("admin").post("/api/invites", json={"name": "Anna"})))
    now = time.time()
    for days in range(100, 1500, 100):
        monkeypatch.setattr(time, "time", lambda days=days: now + days * 86400)
        page = phone.get("/")
        assert page.url.path == "/" and "set-cookie" in page.headers
    monkeypatch.setattr(time, "time", lambda: now + 2000 * 86400)
    assert phone.get("/").url.path == "/login"


def test_unused_links_expire_and_can_be_withdrawn(login, device, monkeypatch):
    admin = login("admin")
    withdrawn = token_of(admin.post("/api/invites", json={"name": "Anna"}))
    anna = next(u for u in admin.get("/api/users").json() if u["name"] == "Anna")
    assert admin.delete(f"/api/invites/{anna['invites'][0]['id']}").status_code == 204
    expired = token_of(admin.post(f"/api/users/{anna['id']}/invites"))
    assert device().post("/api/login/link", json={"token": withdrawn}).status_code == 410
    later = time.time() + (config.INVITE_DAYS + 1) * 86400
    monkeypatch.setattr(time, "time", lambda: later)
    assert device().post("/api/login/link", json={"token": expired}).status_code == 410


def test_who_may_invite_whom(login):
    admin, dj, oma = login("admin"), login("dj"), login("oma")
    for client in (dj, oma):
        assert client.post("/api/invites", json={"name": "Anna"}).status_code == 403
    assert admin.post("/api/invites", json={"name": "oma"}).status_code == 409
    assert admin.post("/api/invites", json={"name": "  "}).status_code == 422
    me = admin.get("/api/me").json()["id"]
    assert admin.post(f"/api/users/{me}/invites").status_code == 409


def test_link_account_has_no_usable_password(login, server):
    admin = login("admin")
    token_of(admin.post("/api/invites", json={"name": "Anna"}))
    for password in ("", "$", "anna"):
        assert server.post("/api/login", json={"name": "Anna", "password": password}).status_code == 401
    anna = next(u for u in admin.get("/api/users").json() if u["name"] == "Anna")
    assert admin.patch(f"/api/users/{anna['id']}", json={"password": PW}).status_code == 204
    assert login("Anna").get("/api/me").json()["via"] == "session"


def test_new_password_and_deletion_lock_out_everything(login, device):
    admin = login("admin")
    phone = device(token_of(admin.post("/api/invites", json={"name": "Anna"})))
    uid = phone.get("/api/me").json()["id"]
    open_link = token_of(admin.post(f"/api/users/{uid}/invites"))
    admin.patch(f"/api/users/{uid}", json={"password": PW})
    assert phone.get("/api/me").status_code == 401
    assert device().post("/api/login/link", json={"token": open_link}).status_code == 410
    admin.delete(f"/api/users/{uid}")
    with db.connect() as con:
        assert con.execute("SELECT count(*) FROM sessions WHERE user_id = ?", (uid,)).fetchone()[0] == 0


@pytest.mark.parametrize(
    ("agent", "name"),
    [
        (PHONE, "Android, Chrome"),
        (
            "Mozilla/5.0 (iPhone; CPU iPhone OS 19_0 like Mac OS X) Version/19.0 Mobile Safari/604.1",
            "iPhone, Safari",
        ),
        ("Mozilla/5.0 (Windows NT 10.0) Chrome/140 Safari/537.36 Edg/140", "Windows, Edge"),
        ("curl/8", "Unbekanntes Gerät"),
        ("", "Unbekanntes Gerät"),
    ],
)
def test_device_name(agent, name):
    assert auth.device_name(agent) == name
