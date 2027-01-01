import http.server
import threading
import time

import pytest

from app import auth, check, config, db, ingest
from app.ingest import Ingest, IngestError, youtube_id
from app.names import split_title, title_from_filename


@pytest.fixture
def user():
    return auth.create_user("test", "geheim123", "dj")


@pytest.fixture
def intake(user):
    queue = Ingest()

    def wait(job):
        deadline = time.time() + 60
        while job.state not in ("done", "error"):
            assert time.time() < deadline
            time.sleep(0.02)
        return job

    def file(path, kind="music", name=None):
        upload = config.TMP_DIR / f"up-{path.name}"
        upload.write_bytes(path.read_bytes())
        return wait(queue.add_file(user, upload, name or path.name, kind))

    queue.file, queue.wait = file, wait
    return queue


def tracks():
    with db.connect() as con:
        return [dict(r) for r in con.execute("SELECT * FROM tracks ORDER BY id")]


def leftovers():
    return [p.name for d in (config.TMP_DIR, config.MEDIA_DIR) for p in d.iterdir()]


@pytest.mark.parametrize("ext", ["mp3", "m4a", "aac", "flac", "wav", "ogg", "opus", "webm", "wma", "aiff"])
def test_common_formats(intake, tone, ext):
    job = intake.file(tone(f"Band - Lied.{ext}"))
    assert (job.state, job.error) == ("done", "")
    (t,) = tracks()
    assert (t["artist"], t["title"]) == ("Band", "Lied")
    assert t["duration"] == pytest.approx(5, abs=0.15)


def test_tags_win_over_filename(intake, tone):
    intake.file(tone("01.mp3", tags=[("title", "Der Titel"), ("artist", "Die Band")]))
    assert (tracks()[0]["artist"], tracks()[0]["title"]) == ("Die Band", "Der Titel")


def test_length_limits_per_kind(intake, tone, configure):
    configure(max_music_seconds=30, max_spot_seconds=5)
    assert intake.file(tone(seconds=20)).state == "done"
    job = intake.file(tone("spot.mp3", seconds=10), kind="ad")
    assert "Zu lang: 0:10 Min." in job.error and "höchstens 0:05 Min." in job.error
    job = intake.file(tone("lang.wav", seconds=3700, rate=8000))
    assert "Zu lang: 1:01:40 Std." in job.error
    assert len(tracks()) == 1 and len(leftovers()) == 1


def test_length_limit_ignores_wrong_header(intake, tone, configure, monkeypatch):
    configure(max_music_seconds=30)
    monkeypatch.setattr(ingest, "probe", lambda path: (3.0, {}))
    assert "Zu lang" in intake.file(tone(seconds=60)).error
    assert leftovers() == []


def test_duplicate_is_refused(intake, tone):
    path = tone("Band - Lied.mp3")
    intake.file(path)
    assert "Schon vorhanden: „Lied“" in intake.file(path, name="anders.mp3").error
    assert len(leftovers()) == 1


def test_silence_is_trimmed_and_loudness_measured(intake, tone):
    intake.file(tone("leise.wav", seconds=5, pad=2, volume=0.02, freq=1000))
    (t,) = tracks()
    assert t["cue_in"] == pytest.approx(1.85, abs=0.05)
    assert t["cue_out"] == pytest.approx(7.15, abs=0.05)
    assert t["gain_db"] > 15


def test_playlist_disguised_as_audio_is_refused(intake, tone, tmp_path):
    secret = tone("geheim.mp3")
    for name, text in {
        "hls.mp3": f"#EXTM3U\n#EXT-X-TARGETDURATION:5\n#EXTINF:5,\n{secret}\n#EXT-X-ENDLIST\n",
        "concat.mp3": f"ffconcat version 1.0\nfile '{secret}'\n",
    }.items():
        path = tmp_path / name
        path.write_text(text)
        assert intake.file(path).error == "Das ist keine lesbare Audiodatei."


@pytest.mark.parametrize("content", [b"", b"kein audio" * 1000])
def test_garbage_is_refused(intake, tmp_path, content):
    path = tmp_path / "x.mp3"
    path.write_bytes(content)
    assert intake.file(path).error == "Das ist keine lesbare Audiodatei."
    assert leftovers() == []


def test_pure_silence_is_refused(intake, tone):
    assert intake.file(tone("still.wav", volume=0)).error == "Die Datei enthält nur Stille."


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Band - Lied (Official Video)", ("Band", "Lied")),
        ("Band – Lied [Lyric Video] (Live)", ("Band", "Lied (Live)")),
        ("A-ha - Take On Me", ("A-ha", "Take On Me")),
        ("Nur ein Titel", ("", "Nur ein Titel")),
        ("(Official Audio)", ("", "(Official Audio)")),
    ],
)
def test_split_title(text, expected):
    assert split_title(text) == expected


def test_title_from_filename():
    assert title_from_filename("03 - Band - Lied_mit_Strich.mp3") == ("Band", "Lied mit Strich")
    assert title_from_filename("99 Luftballons.mp3") == ("", "99 Luftballons")


ID = "dQw4w9WgXcQ"


@pytest.mark.parametrize(
    "url",
    [
        f"https://www.youtube.com/watch?v={ID}",
        f"https://www.youtube.com/watch?v={ID}&list=PLabc&index=2",
        f"youtu.be/{ID}?si=abc",
        f" https://music.youtube.com/watch?v={ID} ",
        f"https://m.youtube.com/shorts/{ID}",
    ],
)
def test_youtube_links(url):
    assert youtube_id(url) == ID


@pytest.mark.parametrize(
    "url",
    [
        "", "https://example.com/watch?v=" + ID, "file:///etc/passwd", "http://localhost:8080/" + ID,
        "https://youtube.com.evil.de/watch?v=" + ID, "https://www.youtube.com/playlist?list=PLabc",
        "https://www.youtube.com/watch?v=--exec", "https://www.youtube.com/@kanal",
    ],
)  # fmt: skip
def test_other_links_are_refused(url):
    with pytest.raises(IngestError):
        youtube_id(url)


@pytest.fixture
def fake_youtube(tmp_path, monkeypatch):
    """Echtes yt-dlp, aber statt YouTube antwortet ein lokaler Webserver."""

    class Quiet(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *a):
            super().__init__(*a, directory=str(tmp_path))

        def log_message(self, *_):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Quiet)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    monkeypatch.setattr(ingest, "youtube_url", lambda video: f"{base}/{video}.mp3")
    yield
    server.shutdown()


def test_youtube_download_through_real_ytdlp(intake, user, tone, fake_youtube):
    tone(f"{ID}.mp3")
    job = intake.wait(intake.add_youtube(user, f"https://youtu.be/{ID}", "music"))
    assert (job.state, job.error) == ("done", "")
    assert tracks()[0]["source"] == f"yt:{ID}"
    assert len(leftovers()) == 1
    with pytest.raises(IngestError, match="Schon vorhanden"):
        intake.add_youtube(user, f"https://youtu.be/{ID}", "music")


def test_youtube_limits(intake, user, tone, fake_youtube, configure):
    configure(max_upload_mb=1)
    tone(f"{ID}.mp3", seconds=200)
    job = intake.wait(intake.add_youtube(user, f"https://youtu.be/{ID}", "music"))
    assert job.error == "Die Datei ist größer als die erlaubten 1 MB."
    configure(max_upload_mb=100, max_music_seconds=60)
    job = intake.wait(intake.add_youtube(user, f"https://youtu.be/{ID}", "music"))
    assert "Zu lang" in job.error
    assert tracks() == leftovers() == []


def test_youtube_error_is_reported(intake, user, fake_youtube):
    job = intake.wait(intake.add_youtube(user, f"https://youtu.be/{ID}", "music"))
    assert job.error.startswith("YouTube-Download fehlgeschlagen:") and "404" in job.error


def test_new_song_plays_next_once_it_is_ready(intake, user, tone, monkeypatch):
    def queued():
        with db.connect() as con:
            return [tuple(r) for r in con.execute("SELECT track_id, front FROM queue ORDER BY front DESC")]

    def ended(job):
        intake.wait(job)
        while not job.ended:
            time.sleep(0.01)
        with intake._lock:  # „Als Nächstes“ reiht im selben Schritt noch ein
            return job

    hold = threading.Event()
    monkeypatch.setattr(check, "twin_note", lambda _: hold.wait(30) and "")
    path = tone("Band - Lied.mp3", seconds=1)
    upload = config.TMP_DIR / "up-lied.mp3"
    upload.write_bytes(path.read_bytes())
    job = intake.add_file(user, upload, path.name, "music")
    assert intake.play_first(job.id, user) and queued() == []
    hold.set()
    ended(job)
    assert queued() == [(job.track_id, 1)]
    # Nach der Aufnahme geht es auch noch, und bei einer schon vorhandenen Datei mit dem alten Titel
    other = ended(intake.file(tone("Band - Zwei.mp3", seconds=1, freq=600)))
    assert intake.play_first(other.id, user)
    again = ended(intake.file(path))
    assert again.state == "error" and intake.play_first(again.id, user)
    assert queued() == [(job.track_id, 3), (other.track_id, 2)]
    broken = config.TMP_DIR / "kaputt.mp3"
    broken.write_bytes(b"kein Ton")
    assert not intake.play_first(ended(intake.file(broken)).id, user)
    assert not intake.play_first(999, user)
