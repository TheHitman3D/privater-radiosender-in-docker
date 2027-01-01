import base64
import re
import time

import pytest
from conftest import PW
from cryptography.hazmat.primitives.serialization import pkcs12

from app import config, db, ingest, media, settings
from app.main import STATIC, app


def wait_done(client):
    for _ in range(500):
        jobs = client.get("/api/jobs").json()
        if all(j["state"] in ("done", "error") for j in jobs):
            return jobs
        time.sleep(0.02)
    raise AssertionError(jobs)


def test_everything_needs_a_login(server):
    public = {"/api/login", "/api/logout", "/login", "/healthz", "/api/station", "/static",
              "/einladung", "/api/login/link", "/api/login/link/check"}  # fmt: skip
    for route in app.routes:
        if route.path in public:
            continue
        path = route.path.replace("{mode}", "now")
        for name in (
            "track_id",
            "queue_id",
            "user_id",
            "serial",
            "plan_id",
            "wish_id",
            "invite_id",
            "device_id",
        ):
            path = path.replace(f"{{{name}}}", "1")
        for method in route.methods:
            r = server.request(method, path, follow_redirects=False)
            if path in ("/", "/admin"):
                assert r.status_code == 303 and r.headers["location"].startswith("/login")
            else:
                assert r.status_code == 401, f"{method} {path}: {r.status_code}"


def test_updates_reach_the_browser(server):
    r = server.get("/static/listen.js")
    assert r.headers["cache-control"] == "no-cache"
    assert server.get("/static/listen.js", headers={"if-none-match": r.headers["etag"]}).status_code == 304


def test_listener_cannot_administrate(login):
    oma = login("oma")
    assert oma.get("/").status_code == 200
    assert oma.get("/api/now").status_code == 200
    assert oma.get("/admin", follow_redirects=False).headers["location"] == "/"
    assert oma.get("/static/admin.html").status_code == oma.get("/static/x/../admin.html").status_code == 404
    assert oma.get("/api/me").json()["stream_key"] is None
    for method, path in [("GET", "/api/tracks"), ("POST", "/api/live/skip"), ("GET", "/api/users"),
                         ("POST", "/api/upload?filename=a.mp3"), ("GET", "/api/settings")]:  # fmt: skip
        assert oma.request(method, path).status_code == 403


def test_dj_adds_music_but_nothing_else(login, tone, add_track):
    dj = login("dj")
    data = tone("Band - Lied.mp3").read_bytes()
    assert dj.post("/api/upload?filename=Band - Lied.mp3", content=data).status_code == 202
    assert wait_done(dj)[0]["state"] == "done"
    (mine,) = dj.get("/api/tracks").json()
    assert mine["title"] == "Lied" and mine["added_by_name"] == "dj"
    assert dj.patch(f"/api/tracks/{mine['id']}", json={"title": "Neu"}).status_code == 204
    assert dj.post(f"/api/queue/{mine['id']}").status_code == 204
    assert dj.get("/api/live").json()["queue"][0]["title"] == "Neu"
    assert dj.get(f"/api/tracks/{mine['id']}/audio").content == data

    other, spot = add_track(), add_track("ad")
    assert dj.post("/api/upload?filename=a.mp3&kind=ad", content=data).status_code == 403
    assert dj.delete(f"/api/tracks/{other}").status_code == 403
    assert dj.post(f"/api/queue/{spot}").status_code == 403
    assert dj.get(f"/api/tracks/{spot}/audio").status_code == 403
    assert spot not in [t["id"] for t in dj.get("/api/tracks").json()]
    assert dj.put("/api/settings", json={"max_music_seconds": 9999}).status_code == 403

    file = next(config.MEDIA_DIR.iterdir())
    assert dj.delete(f"/api/tracks/{mine['id']}").status_code == 204
    assert not file.exists() and dj.get("/api/live").json()["queue"] == []


def test_songs_can_be_shortened_and_restored(login, tone, add_track, tmp_path):
    dj, admin = login("dj"), login("admin")
    data = tone("Band - Lied.mp3", seconds=12, pad=1).read_bytes()
    dj.post("/api/upload?filename=Band - Lied.mp3", content=data)
    wait_done(dj)
    (song,) = dj.get("/api/tracks").json()
    url = f"/api/tracks/{song['id']}"
    before = dj.get(f"{url}/waveform").json()
    assert before["duration"] == pytest.approx(14, abs=0.1) and before["ends"] == before["whole"]
    assert before["ends"] == pytest.approx([1, 13], abs=0.3)
    bars = before["bars"]
    assert len(bars) == 400 and max(bars) == 100 and max(bars[:20]) < 5 < 90 < min(bars[60:340])

    assert dj.put(f"{url}/cut", json={"start": 3, "end": 9.5}).status_code == 204
    (cut,) = dj.get("/api/tracks").json()
    assert cut["cut"] == [3, 9.5] and cut["length"] == 6.5 and song["cut"] is None
    assert admin.put(f"{url}/cut", json={"start": 2, "end": 9.5}).status_code == 204  # noch einmal
    after = dj.get(f"{url}/waveform").json()
    assert after["ends"] == [2, 9.5] and after["whole"] == before["whole"] and after["bars"] == bars
    assert dj.get(f"{url}/audio").content == data  # die Datei bleibt ganz

    for start, end in ((-1, 5), (5, 5.5), (9, 3), (3, 99)):
        assert dj.put(f"{url}/cut", json={"start": start, "end": end}).status_code == 422
    for bad in ("NaN", "Infinity"):
        body = f'{{"start": 3, "end": {bad}}}'
        assert dj.put(
            f"{url}/cut", content=body, headers={"Content-Type": "application/json"}
        ).is_client_error
    start, end = (round(x, 1) for x in before["whole"])  # so genau rechnet die Oberfläche
    assert dj.put(f"{url}/cut", json={"start": start, "end": end}).status_code == 204
    assert dj.get("/api/tracks").json() == [song]

    other = add_track(real=True)
    for method, path in (("PUT", "cut"), ("GET", "waveform"), ("GET", "excerpt?at=0&start=0&end=3")):
        body = {"start": 1, "end": 3} if method == "PUT" else None
        assert dj.request(method, f"/api/tracks/{other}/{path}", json=body).status_code == 403
        assert login("oma").request(method, f"{url}/{path}", json=body).status_code == 403


def test_excerpt_sounds_like_on_air(login, add_track, tmp_path):
    admin, song = login("admin"), add_track(real=True, seconds=40)
    gone = add_track()

    def hear(at, start, end):
        r = admin.get(f"/api/tracks/{song}/excerpt", params={"at": at, "start": start, "end": end})
        assert r.status_code == 200 and r.headers["content-type"] == "audio/mpeg"
        file = tmp_path / "probe.mp3"
        file.write_bytes(r.content)
        a = ingest.analyse(file, 100)
        bars = media.waveform(file, 10)
        return round(a.duration), bars[-1] < 50  # Länge, am Ende ausgeblendet?

    assert hear(5, 5, 12) == (7, True)
    assert hear(8, 5, 12) == (4, True)
    assert hear(5, 5, 40) == (30, False)
    assert hear(20, 5, 12) == (20, False)  # hinter dem Schnitt: das, was wegfällt
    assert list(config.TMP_DIR.iterdir()) == []
    part = admin.get(f"/api/tracks/{song}/excerpt?at=0&start=0&end=9", headers={"Range": "bytes=0-1"})
    assert part.status_code == 206 and len(part.content) == 2
    for query in (
        "at=-1&start=0&end=9",
        "at=99&start=0&end=9",
        "at=nan&start=0&end=9",
        "at=0&start=nan&end=9",
    ):
        assert admin.get(f"/api/tracks/{song}/excerpt?{query}").status_code == 422
    assert admin.get(f"/api/tracks/{gone}/waveform").status_code == 422
    assert admin.get(f"/api/tracks/{gone}/excerpt?at=0&start=0&end=5").status_code == 422


def test_upload_limits(login, configure):
    configure(max_upload_mb=1)
    dj = login("dj")
    r = dj.post("/api/upload?filename=gross.mp3", content=b"x" * (1024 * 1024 + 1))
    assert r.status_code == 413 and "1 MB" in r.json()["detail"]
    assert dj.post("/api/upload?filename=virus.exe", content=b"x").status_code == 415
    assert dj.post("/api/upload?filename=leer.mp3", content=b"").status_code == 422
    assert list(config.TMP_DIR.iterdir()) == []


def test_settings_are_validated_and_persisted(login):
    admin = login("admin")
    cfg = admin.get("/api/settings").json()
    assert admin.put(
        "/api/settings", json={**cfg, "max_music_seconds": 240, "station_name": "Radio X"}
    ).is_success
    assert admin.put("/api/settings", json={**cfg, "crossfade_seconds": 99}).status_code == 422
    assert admin.get("/api/station").json()["name"] == "Radio X"
    assert admin.get("/api/settings").json()["max_music_seconds"] == 240
    # Was nicht mitgeschickt wird, bleibt: etwa aus einer Seite, die vor einem Update geöffnet wurde
    assert admin.put("/api/settings", json={"design": "kassette"}).is_success
    assert admin.put("/api/settings", json={"tagline": "Hallo"}).json()["design"] == "kassette"
    after = admin.get("/api/settings").json()
    assert (after["station_name"], after["max_music_seconds"], after["tagline"]) == ("Radio X", 240, "Hallo")


def test_djs_and_listeners_see_only_what_they_need(login, add_track):
    admin, dj, oma = login("admin"), login("dj"), login("oma")
    song = add_track(real=True, seconds=1)
    with db.connect() as con:
        con.execute("UPDATE tracks SET added_by = (SELECT id FROM users WHERE name = 'admin')")
    admin.post(f"/api/queue/{song}")
    dj.post(f"/api/queue/{song}")
    live = dj.get("/api/live").json()
    assert [q["added_by_name"] for q in live["queue"]] == [None, "dj"]
    assert not {"listeners", "listener_names"} & set(live)
    assert [q["added_by_name"] for q in admin.get("/api/live").json()["queue"]] == ["admin", "dj"]
    (track,) = dj.get("/api/tracks").json()
    assert track["added_by"] is track["added_by_name"] is None and "size" not in track
    assert set(dj.get("/api/settings").json()) == {"max_music_seconds", "max_upload_mb"}
    assert dj.get("/api/storage").status_code == 403
    assert [c.get("/api/me").json()["manages"] for c in (admin, dj, oma)] == [True, True, False]
    assert set(oma.get("/api/now").json()) == {
        "name", "tagline", "design", "track", "position", "overlay", "recent"}  # fmt: skip


def test_login_throttle(server):
    for _ in range(8):
        assert server.post("/api/login", json={"name": "admin", "password": "falsch"}).status_code == 401
    assert server.post("/api/login", json={"name": "admin", "password": PW}).status_code == 429


def test_password_change_ends_sessions_and_stream_key(login, configure):
    configure(stream_links=True)
    admin, oma = login("admin"), login("oma")
    with db.connect() as con:
        me = con.execute("SELECT id, stream_key FROM users WHERE name = 'oma'").fetchone()
    assert oma.head(f"/stream.mp3?key={me['stream_key']}").status_code == 200
    assert admin.patch(f"/api/users/{me['id']}", json={"password": "neues-pw-1"}).status_code == 204
    assert oma.get("/api/me").status_code == 401
    assert oma.head(f"/stream.mp3?key={me['stream_key']}").status_code == 401
    login("oma", "neues-pw-1")


def test_logout(login):
    oma = login("oma")
    token = oma.cookies["radio_session"]
    assert oma.post("/api/logout").status_code == 204
    assert oma.get("/api/me", headers={"cookie": f"radio_session={token}"}).status_code == 401


def test_last_admin_stays(login):
    admin = login("admin")
    me = admin.get("/api/me").json()["id"]
    assert admin.delete(f"/api/users/{me}").status_code == 409
    assert admin.patch(f"/api/users/{me}", json={"role": "listener"}).status_code == 409
    assert admin.post("/api/users", json={"name": "ADMIN", "role": "dj", "password": PW}).status_code == 409


def test_on_demand_playback(login, add_track):
    admin = login("admin")
    for _ in range(3):
        add_track(real=True, seconds=30)
    spot = add_track("jingle", title="Station-ID", real=True, seconds=2)

    def wait_for(check):
        for _ in range(100):
            if check(admin.get("/api/live").json()):
                return
            time.sleep(0.1)
        raise AssertionError(admin.get("/api/live").json())

    wait_for(lambda s: s["track"])
    assert admin.post(f"/api/live/over/{spot}").status_code == 204
    wait_for(
        lambda s: s["overlay"] and s["overlay"]["title"] == "Station-ID" and s["track"]["kind"] == "music"
    )
    wait_for(lambda s: not s["overlay"])
    assert admin.post(f"/api/live/now/{spot}").status_code == 204
    wait_for(lambda s: s["track"]["title"] == "Station-ID")
    assert admin.post("/api/live/skip").status_code == 204
    wait_for(lambda s: s["track"]["kind"] == "music")


def test_client_certificates(login, server, monkeypatch):
    admin = login("admin")
    dj_id = next(u["id"] for u in admin.get("/api/users").json() if u["name"] == "dj")
    assert admin.post(f"/api/users/{dj_id}/certs", json={"label": "Handy"}).status_code == 409

    monkeypatch.setattr(config, "CERT_AUTH", True)
    from app import certs

    certs.ensure_ca()
    r = admin.post(f"/api/users/{dj_id}/certs", json={"label": "Handy"}).json()
    _, cert, _ = pkcs12.load_key_and_certificates(base64.b64decode(r["data"]), r["password"].encode())
    headers = {"x-client-cert-serial": str(cert.serial_number)}

    me = server.get("/api/me", headers=headers).json()
    assert (me["name"], me["role"], me["via"], me["manages"]) == ("dj", "listener", "cert", True)
    r = server.get("/admin", headers=headers, follow_redirects=False)
    assert r.headers["location"] == "/login?weiter=admin"  # mit dem Passwort geht es weiter
    assert server.get("/api/tracks", headers=headers).status_code == 403
    assert server.get("/api/me", headers={"x-client-cert-serial": "12345"}).status_code == 401

    assert admin.delete(f"/api/certs/{cert.serial_number}").status_code == 204
    assert server.get("/api/me", headers=headers).status_code == 401

    monkeypatch.setattr(config, "CERT_AUTH", False)
    with db.connect() as con:
        con.execute("INSERT INTO certs VALUES ('77', ?, 'x', 0, 0)", (dj_id,))
    assert server.get("/api/me", headers={"x-client-cert-serial": "77"}).status_code == 401


def test_schedule_api(login, add_track):
    admin, dj = login("admin"), login("dj")
    song, spot = add_track(title="Lied", artist="Band"), add_track("jingle", title="Mitternacht")
    good = {"track_id": spot, "rule": "time", "time": "23:59", "days": [6, 0], "mode": "over"}
    assert dj.post("/api/schedules", json=good).status_code == 403
    plan = admin.post("/api/schedules", json=good).json()["id"]
    for rule in ("before", "after"):
        body = {"track_id": spot, "rule": rule, "song_id": song}
        assert admin.post("/api/schedules", json=body).status_code == 201
    entries = admin.get("/api/schedules").json()["entries"]
    assert (entries[0]["days"], entries[0]["next_run"][11:]) == ([0, 6], "23:59")
    assert [(e["rule"], e["song_title"], e["next_run"]) for e in entries[1:]] == [
        ("before", "Lied", None),
        ("after", "Lied", None),
    ]

    once = {"track_id": spot, "rule": "time", "time": "00:00", "date": "2099-01-01", "mode": "now"}
    assert admin.put(f"/api/schedules/{plan}", json=once).status_code == 204
    assert admin.get("/api/schedules").json()["entries"][0]["next_run"] == "2099-01-01T00:00"
    assert admin.put("/api/schedules/999", json=once).status_code == 404

    for change in [{"time": "24:00"}, {"time": None}, {"date": "2020-01-01"}, {"date": None}, {"track_id": song},
                   {"mode": "laut"}, {"rule": "after"}, {"rule": "before", "song_id": spot}]:  # fmt: skip
        assert admin.post("/api/schedules", json={**once, **change}).status_code == 422, change

    assert admin.delete(f"/api/tracks/{song}").status_code == 204
    assert len(admin.get("/api/schedules").json()["entries"]) == 1
    assert admin.delete(f"/api/schedules/{plan}").status_code == 204
    assert admin.get("/api/schedules").json()["entries"] == []


def test_design_can_be_chosen_and_previewed(login, server):
    admin = login("admin")
    assert "/designs/auge/style.css" in server.get("/login").text
    cfg = admin.get("/api/settings").json()
    assert admin.put("/api/settings", json={**cfg, "design": "../../etc"}).status_code == 422
    assert admin.put("/api/settings", json={**cfg, "design": "kassette"}).status_code == 200
    for path in ("/", "/login", "/einladung"):
        text = admin.get(path).text
        assert "/designs/kassette/style.css" in text and "/designs/auge/" not in text
    # Vorschau ändert nichts, unbekannte Namen zählen nicht
    assert "/designs/anzeigetafel/" in admin.get("/?design=anzeigetafel").text
    for bad in ("quatsch", '"><script>'):
        text = admin.get("/", params={"design": bad}).text
        assert "/designs/kassette/" in text and "quatsch" not in text and '"><script>' not in text


def test_everyone_has_their_own_design(login, server):
    admin, oma, phone, opa = login("admin"), login("oma"), login("oma"), login("dj")

    def seen(client):
        design = client.get("/api/now").json()["design"]
        assert f"/designs/{design}/style.css" in client.get("/").text
        return design

    assert oma.put("/api/me/design", json={"design": "kassette"}).status_code == 204
    assert [seen(c) for c in (oma, phone, admin, opa)] == ["kassette", "kassette", "auge", "auge"]
    # Der Standard gilt nur, wo nichts gewählt ist
    assert admin.put("/api/settings", json={"design": "plattencover"}).is_success
    assert [seen(c) for c in (oma, admin, opa)] == ["kassette", "plattencover", "plattencover"]
    assert admin.put("/api/me/design", json={"design": "auge"}).status_code == 204
    assert (seen(admin), admin.get("/api/settings").json()["design"]) == ("auge", "plattencover")
    assert "/designs/plattencover/" in server.get("/login").text

    assert oma.put("/api/me/design", json={"design": "../../etc"}).status_code == 422
    assert server.put("/api/me/design", json={"design": "auge"}).status_code == 401
    with db.connect() as con:  # ein Design, das es nicht mehr gibt
        con.execute("UPDATE users SET design = 'weg' WHERE name = 'oma'")
    assert seen(oma) == "plattencover"


@pytest.mark.parametrize("design", settings.DESIGNS)
def test_every_design_is_complete(server, design):
    css = server.get(f"/static/designs/{design}/style.css").text
    for file in {"cover.png", "preview.png", *re.findall(r"url\(([^)]+)\)", css)}:
        assert server.get(f"/static/designs/{design}/{file}").status_code == 200, file
    assert f' {design}: "' in (STATIC / "common.js").read_text()  # steht zur Auswahl


def test_storage_per_song_and_in_total(login, add_track):
    admin, dj, oma = login("admin"), login("dj"), login("oma")
    song, spot = add_track(real=True, seconds=2), add_track("ad", real=True, seconds=1)
    gone = add_track()  # die Datei fehlt
    files = {int(p.stem): p.stat().st_size for p in config.MEDIA_DIR.iterdir()}
    sizes = {t["id"]: t["size"] for t in admin.get("/api/tracks").json()}
    assert sizes == {song: files[1], spot: files[2], gone: 0} and files[1] > files[2] > 0
    s = admin.get("/api/storage").json()
    assert (s["music"], s["spots"]) == (files[1], files[2])
    assert 0 < s["free"] < s["total"] and s["reserve"] == config.MIN_FREE_DISK_MB * 1024 * 1024
    assert "file" not in admin.get("/api/tracks").json()[0]
    admin.delete(f"/api/tracks/{song}")
    assert admin.get("/api/storage").json()["music"] == 0
    assert dj.get("/api/storage").status_code == oma.get("/api/storage").status_code == 403
