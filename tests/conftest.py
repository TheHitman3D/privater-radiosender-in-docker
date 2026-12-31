import subprocess
import time

import pytest
from fastapi.testclient import TestClient

from app import auth, config, db, settings
from app.main import app

PW = "geheim123"


@pytest.fixture(autouse=True)
def data_dir(tmp_path, monkeypatch):
    data = tmp_path / "data"
    monkeypatch.setattr(config, "DATA_DIR", data)
    monkeypatch.setattr(config, "MEDIA_DIR", data / "media")
    monkeypatch.setattr(config, "TMP_DIR", data / "tmp")
    monkeypatch.setattr(config, "CA_DIR", data / "ca")
    monkeypatch.setattr(config, "CA_PUBLIC_DIR", tmp_path)
    monkeypatch.setattr(config, "YTDLP_AUTO_UPDATE", False)
    monkeypatch.setattr(settings, "_current", None)
    db.init()
    return data


@pytest.fixture
def configure():
    def change(**values):
        settings.save(settings.load().model_copy(update=values))

    return change


@pytest.fixture
def tone(tmp_path):
    """Erzeugt eine Audiodatei aus einem Sinuston, auf Wunsch mit Stille am Rand."""

    def make(name="ton.mp3", seconds=5.0, freq=440, pad=0.0, volume=0.5, rate=44100, tags=()):
        path = tmp_path / name
        wave = f"{volume}*sin(2*PI*{freq}*t)"
        meta = [x for k, v in tags for x in ("-metadata", f"{k}={v}")]
        subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-f", "lavfi",
             "-i", f"aevalsrc={wave}|{wave}:s={rate}:d={seconds}",
             "-af", f"adelay={int(pad * 1000)}:all=1,apad=pad_dur={pad}", *meta, str(path)],
            check=True,
        )  # fmt: skip
        return path

    return make


@pytest.fixture
def add_track(tone):
    """Legt einen Titel direkt in den Pool, ohne den Weg über die Aufnahme."""
    count = iter(range(1, 10_000))

    def add(kind="music", title=None, artist="", seconds=5.0, freq=440, real=False, enabled=1):
        n = next(count)
        file = f"{n}.wav"
        if real:
            tone(file, seconds, freq).rename(config.MEDIA_DIR / file)
        with db.connect() as con:
            return con.execute(
                "INSERT INTO tracks (kind, title, artist, file, source, duration, cue_in, cue_out, gain_db, "
                "enabled, added_at) VALUES (?, ?, ?, ?, ?, ?, 0, ?, 0, ?, ?)",
                (
                    kind,
                    title or f"Titel {n}",
                    artist,
                    file,
                    f"test:{n}",
                    seconds,
                    seconds,
                    enabled,
                    time.time(),
                ),
            ).lastrowid

    return add


@pytest.fixture
def server(monkeypatch):
    monkeypatch.setenv("ADMIN_PASSWORD", PW)
    with TestClient(app) as client:
        auth.create_user("dj", PW, "dj")
        auth.create_user("oma", PW, "listener")
        yield client


@pytest.fixture
def login(server):
    def as_user(name, password=PW):
        client = TestClient(app, client=(name, 1))
        r = client.post("/api/login", json={"name": name, "password": password})
        assert r.status_code == 200, r.text
        return client

    return as_user
