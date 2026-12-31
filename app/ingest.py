"""Aufnahme neuer Titel: Datei oder YouTube-Link -> prüfen -> einmessen -> in den Pool."""

import contextlib
import hashlib
import itertools
import json
import logging
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import uuid
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import check, config, db, lineup, settings
from .media import SAFE_INPUT
from .names import split_title, title_from_filename

log = logging.getLogger("radio.ingest")

TARGET_LUFS = -16.0
PEAK_CEILING_DB = -1.0
SILENCE_PAD = 0.15


class IngestError(Exception):
    """Fehler mit einer Meldung, die dem Benutzer gezeigt wird."""

    def __init__(self, message: str, track_id: int | None = None):
        super().__init__(message)
        self.track_id = track_id  # der Titel, den es schon gibt


@dataclass
class Job:
    id: int
    user_id: int
    label: str
    kind: str
    state: str = "waiting"  # waiting, downloading, analysing, done, error
    progress: float | None = None
    error: str = ""
    note: str = ""  # Hinweis auf ein doppeltes Lied
    track_id: int | None = None  # der neue Titel, oder der vorhandene, wenn es die Datei schon gab
    first: bool = False  # soll als Nächstes laufen, sobald der Titel da ist
    ended: bool = False


def clock_text(seconds: float) -> str:
    s = round(seconds)
    h, m = s // 3600, s % 3600 // 60
    return f"{h}:{m:02}:{s % 60:02} Std." if h else f"{m}:{s % 60:02} Min."


def check_length(seconds: float, kind: str) -> None:
    limit = settings.load().max_seconds(kind)
    if seconds > limit:
        what = "Musiktitel" if kind == "music" else "Spots und Ansagen"
        raise IngestError(
            f"Zu lang: {clock_text(seconds)} Für {what} sind höchstens {clock_text(limit)} erlaubt."
        )


def check_disk() -> None:
    if shutil.disk_usage(config.DATA_DIR).free < config.MIN_FREE_DISK_MB * 1024 * 1024:
        raise IngestError("Auf dem Server ist kaum noch Speicherplatz frei. Bitte erst Titel löschen.")


# --- Analyse ---------------------------------------------------------------------------------


def probe(path: Path) -> tuple[float, dict[str, str]]:
    """Prüft das Format; liefert die im Dateikopf angegebene Länge und die Tags in Kleinschreibung."""
    r = subprocess.run(
        ["ffprobe", "-v", "error", *SAFE_INPUT, "-of", "json", "-show_streams", "-show_format", str(path)],
        capture_output=True, timeout=60,
    )  # fmt: skip
    info = json.loads(r.stdout or b"{}") if r.returncode == 0 else {}
    audio = [s for s in info.get("streams", []) if s.get("codec_type") == "audio"]
    if not audio:
        raise IngestError("Das ist keine lesbare Audiodatei.")
    # Bei Ogg/Opus stehen die Tags am Stream statt am Container.
    tags = {**audio[0].get("tags", {}), **info["format"].get("tags", {})}
    return float(info["format"].get("duration", 0)), {k.lower(): v.strip() for k, v in tags.items()}


@dataclass(frozen=True)
class Analysis:
    duration: float
    cue_in: float
    cue_out: float
    gain_db: float


def analyse(path: Path, limit: float) -> Analysis:
    """Dekodiert den Titel einmal komplett: echte Länge, Stille am Rand, Lautheit nach EBU R128.

    Hinter `limit` wird abgebrochen, damit falsche Längenangaben im Dateikopf keine Rolle spielen.
    """
    r = subprocess.run(
        ["ffmpeg", "-nostdin", "-hide_banner", "-nostats", "-progress", "pipe:1", *SAFE_INPUT,
         "-t", str(limit + 1), "-i", str(path), "-map", "0:a:0",
         "-af", "silencedetect=noise=-50dB:duration=0.4,ebur128=peak=true:framelog=quiet",
         "-f", "null", "-"],
        capture_output=True, text=True, errors="replace", timeout=900,
    )  # fmt: skip
    times = re.findall(r"out_time_us=(\d+)", r.stdout)
    duration = int(times[-1]) / 1e6 if times else 0
    if r.returncode != 0 or duration <= 0:
        raise IngestError("Die Datei ist beschädigt und lässt sich nicht abspielen.")

    summary = r.stderr[r.stderr.rfind("Summary:") :]
    loudness = re.search(r"I:\s+(-?[\d.]+) LUFS", summary)
    peak = re.search(r"Peak:\s+(-?[\d.]+) dBFS", summary)  # „-inf“ passt bewusst nicht
    if not loudness or not peak:
        raise IngestError("Die Datei enthält nur Stille.")

    starts = [float(x) for x in re.findall(r"silence_start: (-?[\d.]+)", r.stderr)]
    ends = [float(x) for x in re.findall(r"silence_end: (-?[\d.]+)", r.stderr)]
    cue_in, cue_out = 0.0, duration
    if starts and starts[0] <= 0.05 and ends and ends[0] < duration - 0.2:
        cue_in = max(0, ends[0] - SILENCE_PAD)
    if starts and starts[-1] > cue_in and (len(ends) < len(starts) or ends[-1] >= duration - 0.2):
        cue_out = min(duration, starts[-1] + SILENCE_PAD)

    # Sehr kurze Dateien (< 0,4 s) meldet ebur128 als -70 LUFS; dann zählt nur der Spitzenpegel.
    gain = min(TARGET_LUFS - float(loudness[1]), PEAK_CEILING_DB - float(peak[1]))
    return Analysis(duration, cue_in, cue_out, round(max(-30.0, min(20.0, gain)), 2))


# --- YouTube ---------------------------------------------------------------------------------

_YT_HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com"}
_YT_ID = re.compile(r"[A-Za-z0-9_-]{11}")


def youtube_id(url: str) -> str:
    """Nur die Video-ID wird weiterverwendet, nie die eingegebene Adresse selbst."""
    url = url.strip()
    u = urlparse(url if "://" in url else f"https://{url}")
    host = (u.hostname or "").lower()
    parts = [p for p in u.path.split("/") if p]
    video = ""
    if host == "youtu.be" and parts:
        video = parts[0]
    elif host in _YT_HOSTS:
        if u.path == "/watch":
            video = parse_qs(u.query).get("v", [""])[0]
        elif len(parts) == 2 and parts[0] in ("shorts", "live", "embed"):
            video = parts[1]
        elif u.path == "/playlist":
            raise IngestError("Playlists gehen nicht. Bitte den Link zu einem einzelnen Video verwenden.")
    if not _YT_ID.fullmatch(video):
        raise IngestError("Das ist kein Link zu einem YouTube-Video.")
    return video


def youtube_url(video: str) -> str:
    return f"https://www.youtube.com/watch?v={video}"


def _ytdlp(*args: str) -> list[str]:
    cmd = [sys.executable, "-m", "yt_dlp", "--ignore-config", "--no-playlist", "--no-warnings", *args]
    cookies = config.DATA_DIR / "cookies.txt"
    if cookies.exists():
        cmd[3:3] = ["--cookies", str(cookies)]
    return cmd


def _ytdlp_error(stderr: str, what: str = "YouTube-Download") -> IngestError:
    lines = [x for x in stderr.splitlines() if x.startswith("ERROR:")]
    detail = re.sub(r"^ERROR:\s*(\[[^\]]+\]\s*)?", "", lines[-1]) if lines else "unbekannter Fehler"
    log.warning("yt-dlp: %s", stderr.strip()[-2000:])
    return IngestError(f"{what} fehlgeschlagen: {detail[:300]}")


def search_youtube(text: str, count: int = 6) -> list[dict]:
    """Treffer der YouTube-Suche, ohne etwas herunterzuladen."""
    r = subprocess.run(
        _ytdlp("--flat-playlist", "--dump-single-json", "--", f"ytsearch{count}:{text}"),
        capture_output=True, text=True, timeout=60,
    )  # fmt: skip
    if r.returncode:
        raise _ytdlp_error(r.stderr, "YouTube-Suche")
    limit = settings.load().max_seconds("music")
    return [
        {
            "video": e["id"],
            "title": e.get("title") or e["id"],
            "channel": e.get("channel") or e.get("uploader") or "",
            "length": e.get("duration"),
            "too_long": (e.get("duration") or 0) > limit,
        }
        for e in json.loads(r.stdout).get("entries") or []
        if _YT_ID.fullmatch(e.get("id") or "") and e.get("live_status") not in ("is_live", "is_upcoming")
    ]


def update_ytdlp_forever() -> None:
    """YouTube ändert sich ständig; ein altes yt-dlp funktioniert nach ein paar Wochen nicht mehr."""
    while True:
        r = subprocess.run(
            [sys.executable, "-m", "pip", "install", "--quiet", "--disable-pip-version-check",
             "--upgrade", "yt-dlp[default,deno]"],
            capture_output=True, text=True,
        )  # fmt: skip
        if r.returncode:
            log.warning("yt-dlp konnte nicht aktualisiert werden: %s", r.stderr.strip()[-500:])
        time.sleep(86400)


# --- Warteschlange ---------------------------------------------------------------------------


class Ingest:
    KEEP = 100

    def __init__(self):
        self.jobs: OrderedDict[int, Job] = OrderedDict()
        self._ids = itertools.count(1)
        self._lock = threading.Lock()
        self._pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="ingest")
        for leftover in config.TMP_DIR.iterdir():
            leftover.unlink()

    def list(self, user_id: int | None = None) -> list[dict]:
        with self._lock:
            jobs = list(self.jobs.values())
        return [asdict(j) for j in reversed(jobs) if user_id in (None, j.user_id)]

    def clear_finished(self, user_id: int | None = None) -> None:
        with self._lock:
            for j in list(self.jobs.values()):
                if j.state in ("done", "error") and user_id in (None, j.user_id):
                    del self.jobs[j.id]

    def add_file(self, user_id: int, path: Path, filename: str, kind: str) -> Job:
        return self._submit(user_id, filename, kind, self._from_file, path, filename)

    def add_youtube(self, user_id: int, url: str, kind: str, after=None) -> Job:
        """`after(job)` wird aufgerufen, wenn die Aufnahme fertig oder gescheitert ist."""
        video = youtube_id(url)
        check_disk()
        self._check_duplicate(f"yt:{video}")
        return self._submit(user_id, f"YouTube {video}", kind, self._from_youtube, video, after=after)

    def play_first(self, job_id: int, user_id: int) -> bool:
        """Der Titel läuft als Nächstes; ist er noch nicht fertig, sobald er da ist."""
        with self._lock:
            job = self.jobs.get(job_id)
            if not job or (job.ended and not job.track_id):
                return False
            job.first = True
            if job.ended:
                self._put_first(job, user_id)
        return True

    @staticmethod
    def _put_first(job: Job, user_id: int) -> None:
        with db.connect() as con:
            if con.execute("SELECT 1 FROM tracks WHERE id = ?", (job.track_id,)).fetchone():
                lineup.add(con, job.track_id, user_id, first=True)

    def _submit(self, user_id, label, kind, work, *args, after=None) -> Job:
        job = Job(next(self._ids), user_id, label, kind)
        with self._lock:
            self.jobs[job.id] = job
            while len(self.jobs) > self.KEEP:
                self.jobs.popitem(last=False)
        self._pool.submit(self._run, job, after, work, *args)
        return job

    def _run(self, job: Job, after, work, *args) -> None:
        try:
            work(job, *args)
            job.state = "done"
        except IngestError as e:
            job.state, job.error, job.track_id = "error", str(e), e.track_id
        except subprocess.TimeoutExpired:
            job.state, job.error = "error", "Die Verarbeitung hat zu lange gedauert und wurde abgebrochen."
        except Exception:
            log.exception("Aufnahme fehlgeschlagen: %s", job.label)
            job.state, job.error = "error", "Unerwarteter Fehler. Details stehen im Container-Log."
        if after:
            try:
                after(job)
            except Exception:
                log.exception("Nacharbeit fehlgeschlagen: %s", job.label)
        with self._lock:
            job.ended = True
            if job.first and job.track_id:
                self._put_first(job, job.user_id)

    @staticmethod
    def _check_duplicate(source: str) -> None:
        with db.connect() as con:
            row = con.execute("SELECT id, title FROM tracks WHERE source = ?", (source,)).fetchone()
        if row:
            raise IngestError(f"Schon vorhanden: „{row['title']}“", row["id"])

    def _from_file(self, job: Job, path: Path, filename: str) -> None:
        try:
            with path.open("rb") as f:
                source = "sha256:" + hashlib.file_digest(f, "sha256").hexdigest()
            self._check_duplicate(source)
            job.state = "analysing"
            duration, tags = probe(path)
            check_length(duration, job.kind)
            artist, title = title_from_filename(filename)
            if tags.get("title"):
                artist, title = tags.get("artist", ""), tags["title"]
            self._store(job, path, source, artist, title)
        finally:
            path.unlink(missing_ok=True)

    def _from_youtube(self, job: Job, video: str) -> None:
        job.state = "downloading"
        r = subprocess.run(
            _ytdlp("--dump-single-json", "--", youtube_url(video)),
            capture_output=True,
            text=True,
            timeout=180,
        )
        if r.returncode:
            raise _ytdlp_error(r.stderr)
        info = json.loads(r.stdout)
        artist, title = split_title(info.get("title") or video)
        if info.get("track"):
            artist, title = info.get("artist") or artist, info["track"]
        job.label = f"{artist} – {title}" if artist else title
        if info.get("is_live") or info.get("live_status") in ("is_live", "is_upcoming"):
            raise IngestError("Livestreams lassen sich nicht übernehmen.")
        if info.get("duration"):
            check_length(info["duration"], job.kind)

        stem = f"yt-{uuid.uuid4().hex}"
        max_mb = settings.load().max_upload_mb
        try:
            self._download(job, video, stem, max_mb)
            files = [p for p in config.TMP_DIR.glob(f"{stem}.*") if p.suffix != ".part"]
            if not files:
                raise IngestError(f"Die Datei ist größer als die erlaubten {max_mb} MB.")
            job.state = "analysing"
            probe(files[0])
            self._store(job, files[0], f"yt:{video}", artist, title)
        finally:
            for p in config.TMP_DIR.glob(f"{stem}.*"):
                p.unlink()

    def _download(self, job: Job, video: str, stem: str, max_mb: int) -> None:
        proc = subprocess.Popen(
            _ytdlp(
                "--format", "bestaudio/best", "--max-filesize", f"{max_mb}M", "--no-mtime",
                "--quiet", "--progress", "--newline", "--progress-template", "download:%(progress._percent)s",
                "--output", str(config.TMP_DIR / f"{stem}.%(ext)s"), "--", youtube_url(video),
            ),
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )  # fmt: skip
        timer = threading.Timer(1800, proc.kill)
        timer.start()
        try:
            for line in proc.stdout:
                with contextlib.suppress(ValueError):
                    job.progress = float(line)
            stderr = proc.stderr.read()
            if proc.wait():
                raise _ytdlp_error(stderr)
        finally:
            timer.cancel()
            job.progress = None

    def _store(self, job: Job, path: Path, source: str, artist: str, title: str) -> None:
        limit = settings.load().max_seconds(job.kind)
        a = analyse(path, limit)
        if a.duration > limit + 0.5:
            raise IngestError(f"Zu lang: Erlaubt sind höchstens {clock_text(limit)}")
        name = f"{uuid.uuid4().hex}{path.suffix.lower()}"
        target = config.MEDIA_DIR / name
        os.replace(path, target)
        try:
            with db.connect() as con:
                job.track_id = con.execute(
                    "INSERT INTO tracks (kind, title, artist, file, source, duration, cue_in, cue_out, "
                    "gain_db, added_by, added_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (job.kind, title[:200], artist[:200], name, source, a.duration, a.cue_in, a.cue_out,
                     a.gain_db, job.user_id, time.time()),
                ).lastrowid  # fmt: skip
        except Exception as e:
            target.unlink()
            if isinstance(e, sqlite3.IntegrityError) and "tracks.source" in str(e):
                raise IngestError("Schon vorhanden.") from None
            raise
        job.label = f"{artist} – {title}" if artist else title
        if job.kind == "music":
            check.remember(job.track_id, target)
            job.note = check.twin_note(job.track_id)
