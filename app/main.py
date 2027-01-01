"""HTTP-Schnittstelle: Seiten, Stream und Verwaltung."""

import asyncio
import base64
import datetime as dt
import logging
import re
import shutil
import sqlite3
import subprocess
import threading
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Literal

from fastapi import Body, Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from starlette.background import BackgroundTask

from . import auth, certs, check, config, covers, db, ingest, lineup, media, schedule, sets, settings, wishes
from .auth import User
from .engine import LEAD, LISTENER_DELAY, Broadcaster, Engine, Mixer
from .rotation import Rotation, cut, cut_item, get_item

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

STATIC = Path(__file__).parent / "static"
COOKIE = "radio_session"
Kind = Literal["music", "ad", "jingle"]
Text = Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)]
Password = Annotated[str, StringConstraints(min_length=8, max_length=200)]


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init()
    auth.ensure_admin()
    wishes.reopen_interrupted()
    if config.CERT_AUTH:
        certs.ensure_ca()
    if config.YTDLP_AUTO_UPDATE:
        threading.Thread(target=ingest.update_ytdlp_forever, daemon=True, name="yt-dlp-update").start()
    app.state.throttle = auth.LoginThrottle()
    app.state.ingest = ingest.Ingest()
    app.state.check = check.Check()
    app.state.broadcaster = Broadcaster()
    app.state.mixer = Mixer(Rotation())
    app.state.engine = Engine(app.state.mixer, asyncio.get_running_loop(), app.state.broadcaster)
    app.state.engine.start()
    yield
    app.state.engine.stopping.set()


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


class SecurityHeaders:
    HEADERS = [
        (b"content-security-policy", b"default-src 'self'; style-src 'self' 'unsafe-inline'; "
                                     b"frame-ancestors 'none'; base-uri 'none'; form-action 'self'"),
        (b"x-content-type-options", b"nosniff"),
        (b"referrer-policy", b"same-origin"),
    ]  # fmt: skip

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                message["headers"] = [*message["headers"], *self.HEADERS]
            await send(message)

        await self.app(scope, receive, send_with_headers if scope["type"] == "http" else send)


app.add_middleware(SecurityHeaders)


@app.exception_handler(ingest.IngestError)
def ingest_error(_: Request, e: ingest.IngestError):
    return Response(str(e), status_code=422, media_type="text/plain")


@app.exception_handler(wishes.WishError)
@app.exception_handler(check.CheckError)
def conflict(_: Request, e: Exception):
    return Response(str(e), status_code=409, media_type="text/plain")


# --- Anmeldung -------------------------------------------------------------------------------


def find_user(request: Request) -> User | None:
    if (token := request.cookies.get(COOKIE)) and (user := auth.by_session(token)):
        return user
    if config.CERT_AUTH and (serial := request.headers.get("x-client-cert-serial")):
        return auth.by_cert(serial)
    return None


def require(role: str):
    def check(request: Request) -> User:
        user = find_user(request)
        if not user:
            raise HTTPException(401, "Bitte anmelden.")
        if not user.can(role):
            raise HTTPException(403, "Dafür fehlt die Berechtigung.")
        return user

    return check


AsListener = Annotated[User, Depends(require("listener"))]
AsDj = Annotated[User, Depends(require("dj"))]
AsAdmin = Annotated[User, Depends(require("admin"))]


def set_session(request: Request, response: Response, token: str, days: int) -> None:
    response.set_cookie(
        COOKIE, token, max_age=days * 86400,
        httponly=True, samesite="lax", secure=request.url.scheme == "https",
    )  # fmt: skip


# Die Android-App nennt hier das Telefon. Sie bleibt angemeldet, darf aber nur hören.
AppDevice = Annotated[str, StringConstraints(strip_whitespace=True, max_length=60)]


class Login(BaseModel):
    name: str = Field(max_length=100)
    password: str = Field(max_length=200)
    app: AppDevice = ""


@app.post("/api/login")
def login(body: Login, request: Request, response: Response):
    throttle: auth.LoginThrottle = request.app.state.throttle
    ip = request.client.host
    if throttle.blocked(ip):
        raise HTTPException(429, "Zu viele Fehlversuche. Bitte in fünf Minuten noch einmal versuchen.")
    user = auth.check_login(body.name.strip(), body.password)
    if not user:
        throttle.failed(ip)
        raise HTTPException(401, "Name oder Passwort stimmt nicht.")
    throttle.succeeded(ip)
    if body.app:
        set_session(request, response, auth.open_app(user, f"App auf {body.app}"), config.DEVICE_DAYS)
        return {"role": "listener"}
    set_session(request, response, auth.open_session(user), config.SESSION_DAYS)
    return {"role": user.role}


LinkToken = Annotated[str, Body(embed=True, max_length=100)]
LINK_GONE = "Dieser Link ist abgelaufen oder wurde schon benutzt. Bitte frag nach einem neuen."


@app.post("/api/login/link/check")
def check_link(token: LinkToken, request: Request):
    """Zeigt nur, für wen der Link ist. Verbraucht wird er erst auf Knopfdruck, denn Messenger rufen
    Links für ihre Vorschau schon beim Verschicken auf.
    """
    if not (name := auth.invited_name(token)):
        raise HTTPException(410, LINK_GONE)
    user = find_user(request)
    return {"name": name, "signed_in_as": user.name if user else None}


@app.post("/api/login/link", status_code=204)
def redeem_link(
    token: LinkToken, request: Request, response: Response, app: Annotated[AppDevice, Body()] = ""
):
    device = f"App auf {app}" if app else auth.device_name(request.headers.get("user-agent", ""))
    if not (session := auth.redeem_invite(token, device, app=bool(app))):
        raise HTTPException(410, LINK_GONE)
    set_session(request, response, session, config.DEVICE_DAYS)


@app.post("/api/logout", status_code=204)
def logout(request: Request, response: Response):
    if token := request.cookies.get(COOKIE):
        auth.close_session(token)
    response.delete_cookie(COOKIE)


@app.get("/api/me")
def me(user: AsListener):
    allowed = manages(user)
    return {
        "id": user.id, "name": user.name, "role": user.role, "via": user.via, "cert_auth": config.CERT_AUTH,
        "manages": allowed,
        "stream_key": user.stream_key
        if allowed and user.via in ("session", "cert") and settings.load().stream_links
        else None,
    }  # fmt: skip


@app.put("/api/me/design", status_code=204)
def choose_design(design: Annotated[settings.Design, Body(embed=True)], user: AsListener):
    """Gilt für dieses Konto auf allen Geräten. Das Standard-Design für alle steht in den Einstellungen."""
    with db.connect() as con:
        con.execute("UPDATE users SET design = ? WHERE id = ?", (design, user.id))


# --- Seiten ----------------------------------------------------------------------------------


def page(name: str) -> FileResponse:
    return FileResponse(STATIC / name, headers={"Cache-Control": "no-cache"})


def design_for(user: User | None) -> str:
    """Das selbst gewählte Design, sonst der Standard."""
    return user.design if user and user.design in settings.DESIGNS else settings.load().design


def styled_page(name: str, request: Request, user: User | None = None) -> HTMLResponse:
    """Setzt das Design ein. Mit ?design=… lässt sich jedes vorab ansehen."""
    design = request.query_params.get("design")
    if design not in settings.DESIGNS:
        design = design_for(user)
    html = (STATIC / name).read_text("utf-8").replace("/designs/auge/", f"/designs/{design}/")
    return HTMLResponse(html, headers={"Cache-Control": "no-cache"})


@app.get("/")
def listen_page(request: Request):
    user = find_user(request)
    if not user:
        return RedirectResponse("/login", 303)
    response = styled_page("listen.html", request, user)
    if user.via == "link":
        set_session(request, response, request.cookies[COOKIE], config.DEVICE_DAYS)
    return response


@app.get("/einladung")
def invite_page(request: Request):
    return styled_page("invite.html", request)


@app.get("/login")
def login_page(request: Request):
    return styled_page("login.html", request)


def manages(user: User) -> bool:
    """Ob das Konto in die Verwaltung darf. Mit Zertifikat angemeldet ist die Rolle immer nur „hören“."""
    with db.connect() as con:
        account = con.execute("SELECT role FROM users WHERE id = ?", (user.id,)).fetchone()
    return bool(account) and account["role"] != "listener"


@app.get("/admin")
def admin_page(request: Request):
    user = find_user(request)
    if user and user.can("dj"):
        return page("admin.html")
    # Wer nur hören darf, kommt zurück zum Radio. Mit Zertifikat fehlt vielleicht nur noch das Passwort.
    return RedirectResponse("/" if user and not manages(user) else "/login?weiter=admin", 303)


@app.get("/api/station")
def station():
    """Öffentlich, weil die Anmeldeseite den Namen anzeigt."""
    cfg = settings.load()
    return {"name": cfg.station_name, "tagline": cfg.tagline, "design": cfg.design}


@app.get("/healthz")
def healthz(request: Request):
    if not request.app.state.engine.healthy:
        raise HTTPException(503, "Kein Signal")
    return {"ok": True}


# --- Hören -----------------------------------------------------------------------------------


@app.api_route("/stream.mp3", methods=["GET", "HEAD"])
async def stream(request: Request, key: str = ""):
    by_key = key and settings.load().stream_links
    user = await asyncio.to_thread(
        lambda: find_user(request) or (auth.by_stream_key(key) if by_key else None)
    )
    if not user:
        raise HTTPException(401, "Bitte anmelden.")
    headers = {"Cache-Control": "no-store", "X-Accel-Buffering": "no"}
    if request.method == "HEAD":
        return Response(media_type="audio/mpeg", headers=headers)

    broadcaster: Broadcaster = request.app.state.broadcaster

    async def chunks():
        listener = broadcaster.subscribe(user.id, user.name, by_key=user.via == "key")
        try:
            while (chunk := await listener.queue.get()) is not None:
                yield chunk
        finally:
            broadcaster.drop(listener)

    return StreamingResponse(chunks(), media_type="audio/mpeg", headers=headers)


def on_air_json(request: Request, delay: float) -> dict:
    mixer: Mixer = request.app.state.mixer
    state = mixer.on_air(delay)

    def show(item):
        return item and {
            "id": item.track_id, "kind": item.kind, "title": item.title, "artist": item.artist,
            "length": round(item.length, 1),
        }  # fmt: skip

    return {
        "track": show(state.item),
        "position": round(max(0, time.time() - delay - state.started_at), 1) if state.item else 0,
        "overlay": show(state.overlay),
    }


@app.get("/api/now")
def now(request: Request, user: AsListener, delay: Annotated[float, Query(ge=0, le=120)] = LISTENER_DELAY):
    """`delay` ist der Verzug des Hörers in Sekunden. Die App kennt ihren genau, der Browser nicht."""
    with db.connect() as con:
        recent = con.execute(
            "SELECT title, artist, started_at FROM plays WHERE kind = 'music' AND started_at <= ? "
            "ORDER BY id DESC LIMIT 11",
            (time.time() - delay,),
        ).fetchall()
    return {
        **station(), "design": design_for(user),
        **on_air_json(request, delay), "recent": [dict(r) for r in recent],
    }  # fmt: skip


@app.get("/api/tracks/{track_id}/cover")
def cover(track_id: int, _: AsListener):
    """Das Bild zum Lied, falls es eines gibt. Sonst zeigt die App das Bild des Designs."""
    with db.connect() as con:
        row = con.execute(
            "SELECT file, source FROM tracks WHERE id = ? AND kind = 'music'", (track_id,)
        ).fetchone()
    if not row or not (path := covers.find(row["file"], row["source"])):
        raise HTTPException(404, "Zu diesem Titel gibt es kein Bild.")
    return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=86400"})


# --- Musikpool -------------------------------------------------------------------------------


def track_for(user: User, track_id: int) -> sqlite3.Row:
    """Liefert den Titel, wenn der Benutzer ihn bearbeiten darf: Admins alles, DJs ihre eigene Musik."""
    with db.connect() as con:
        row = con.execute("SELECT * FROM tracks WHERE id = ?", (track_id,)).fetchone()
    if not row:
        raise HTTPException(404, "Diesen Titel gibt es nicht mehr.")
    if not user.can("admin") and (row["kind"] != "music" or row["added_by"] != user.id):
        raise HTTPException(403, "Du kannst nur deine eigenen Titel ändern.")
    return row


def check_kind(user: User, kind: str) -> None:
    if kind != "music" and not user.can("admin"):
        raise HTTPException(403, "Werbung und Ansagen kann nur ein Admin verwalten.")


@app.get("/api/tracks")
def tracks(user: AsDj):
    with db.connect() as con:
        rows = con.execute(
            "SELECT t.id, t.kind, t.file, t.title, t.artist, t.cue_out - t.cue_in AS length, t.enabled, t.added_by, "
            "t.added_at, t.last_played, t.play_count, t.cue_in, t.cue_out, t.full_in, u.name AS added_by_name "
            "FROM tracks t LEFT JOIN users u ON u.id = t.added_by "
            "WHERE t.kind = 'music' OR ? ORDER BY t.added_at DESC",
            (user.can("admin"),),
        ).fetchall()
    found = [dict(r) for r in rows]
    for t in found:
        file = t.pop("file")
        ends = [t.pop("cue_in"), t.pop("cue_out")]
        t["cut"] = ends if t.pop("full_in") is not None else None
        if user.can("admin"):
            t["size"] = media.size(file)
        elif t["added_by"] != user.id:
            t["added_by"] = t["added_by_name"] = None
    return found


@app.get("/api/storage")
def storage(_: AsAdmin):
    """Speicherplatz in Bytes. Unter `reserve` freien Bytes nimmt das Radio nichts Neues mehr an."""
    with db.connect() as con:
        rows = con.execute("SELECT kind, file FROM tracks").fetchall()
    used = {"music": 0, "spots": 0}
    for r in rows:
        used["music" if r["kind"] == "music" else "spots"] += media.size(r["file"])
    disk = shutil.disk_usage(config.DATA_DIR)
    return {**used, "free": disk.free, "total": disk.total, "reserve": config.MIN_FREE_DISK_MB * 1024 * 1024}


class TrackPatch(BaseModel):
    title: Annotated[Text, Field(min_length=1)] | None = None
    artist: Text | None = None
    enabled: bool | None = None


@app.patch("/api/tracks/{track_id}", status_code=204)
def edit_track(track_id: int, body: TrackPatch, user: AsDj):
    row = track_for(user, track_id)
    new = {**dict(row), **body.model_dump(exclude_none=True)}
    with db.connect() as con:
        con.execute(
            "UPDATE tracks SET title = ?, artist = ?, enabled = ? WHERE id = ?",
            (new["title"], new["artist"], new["enabled"], track_id),
        )


@app.delete("/api/tracks/{track_id}", status_code=204)
def delete_track(track_id: int, user: AsDj):
    row = track_for(user, track_id)
    with db.connect() as con:
        con.execute("DELETE FROM tracks WHERE id = ?", (track_id,))
    (config.MEDIA_DIR / row["file"]).unlink(missing_ok=True)
    covers.forget(row["file"])


@app.get("/api/tracks/{track_id}/audio")
def preview(track_id: int, user: AsDj):
    item = get_item(track_id)
    if not item:
        raise HTTPException(404, "Diesen Titel gibt es nicht mehr.")
    check_kind(user, item.kind)
    return FileResponse(item.path)


class Cut(BaseModel):
    start: float
    end: float


@app.put("/api/tracks/{track_id}/cut", status_code=204)
def cut_track(track_id: int, body: Cut, user: AsDj):
    """Kürzt einen Titel. Mit seinen ursprünglichen Rändern läuft er wieder ganz."""
    try:
        new = cut(track_for(user, track_id), body.start, body.end)
    except ValueError as e:
        raise HTTPException(422, str(e)) from None
    with db.connect() as con:
        con.execute(
            "UPDATE tracks SET cue_in = :cue_in, cue_out = :cue_out, full_in = :full_in, full_out = :full_out "
            "WHERE id = :id",
            {**new, "id": track_id},
        )


@app.get("/api/tracks/{track_id}/waveform")
def waveform(track_id: int, user: AsDj):
    """Was man zum Kürzen sehen muss: den Verlauf der ganzen Datei und die jetzigen Ränder."""
    row = track_for(user, track_id)
    ends = [row["cue_in"], row["cue_out"]]
    whole = ends if row["full_in"] is None else [row["full_in"], row["full_out"]]
    try:
        bars = media.waveform(config.MEDIA_DIR / row["file"], 400)
    except (media.Unreadable, subprocess.TimeoutExpired):
        raise HTTPException(422, "Die Datei lässt sich nicht lesen.") from None
    return {"duration": row["duration"], "ends": ends, "whole": whole, "bars": bars}


@app.get("/api/tracks/{track_id}/excerpt")
def excerpt(track_id: int, at: float, start: float, end: float, user: AsDj):
    """Bis zu 30 Sekunden ab `at`, genau so geschnitten und geblendet wie auf Sendung.

    Browser springen in MP3s mit wechselnder Bitrate nur ungefähr, deshalb schneidet der Server.
    """
    row = track_for(user, track_id)
    try:
        item = cut_item(row, start, end)
        if not 0 <= at < row["duration"]:
            raise ValueError("Diese Stelle gibt es im Titel nicht.")
    except ValueError as e:
        raise HTTPException(422, str(e)) from None
    steps = [f"atrim=start={at}:end={at + 30}", f"volume={item.gain_db}dB"]
    if item.cue_in <= at < item.cue_out:  # sonst will man hören, was wegfällt
        steps.insert(0, item.audio_filter)
    try:
        sound = media.excerpt(item.path, ",".join(steps))
    except (media.Unreadable, subprocess.TimeoutExpired):
        raise HTTPException(422, "Diese Stelle lässt sich nicht abspielen.") from None
    path = config.TMP_DIR / f"cut-{uuid.uuid4().hex}.mp3"
    path.write_bytes(sound)
    return FileResponse(path, media_type="audio/mpeg", background=BackgroundTask(path.unlink))


@app.post("/api/upload", status_code=202)
async def upload(request: Request, user: AsDj, filename: str, kind: Kind = "music"):
    """Die Datei kommt als roher Request-Body, damit die Größengrenze schon beim Empfang greift."""
    check_kind(user, kind)
    suffix = Path(filename).suffix.lower()
    if suffix not in media.EXTENSIONS:
        raise HTTPException(415, f"Das Format {suffix or 'ohne Endung'} wird nicht unterstützt.")
    ingest.check_disk()
    max_mb = settings.load().max_upload_mb
    path = config.TMP_DIR / f"up-{uuid.uuid4().hex}{suffix}"
    size = 0
    try:
        with path.open("wb") as f:
            async for chunk in request.stream():
                size += len(chunk)
                if size > max_mb * 1024 * 1024:
                    raise HTTPException(413, f"Die Datei ist größer als die erlaubten {max_mb} MB.")
                await asyncio.to_thread(f.write, chunk)
        if not size:
            raise HTTPException(422, "Die Datei ist leer.")
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    return {"job": request.app.state.ingest.add_file(user.id, path, Path(filename).name, kind).id}


class YoutubeLink(BaseModel):
    url: str = Field(max_length=500)
    kind: Kind = "music"


@app.post("/api/youtube", status_code=202)
def add_youtube(body: YoutubeLink, request: Request, user: AsDj):
    check_kind(user, body.kind)
    return {"job": request.app.state.ingest.add_youtube(user.id, body.url, body.kind).id}


@app.get("/api/jobs")
def jobs(request: Request, user: AsDj):
    return request.app.state.ingest.list(None if user.can("admin") else user.id)


@app.delete("/api/jobs", status_code=204)
def clear_jobs(request: Request, user: AsDj):
    request.app.state.ingest.clear_finished(None if user.can("admin") else user.id)


@app.post("/api/jobs/{job_id}/first", status_code=204)
def play_job_first(job_id: int, request: Request, user: AsAdmin):
    if not request.app.state.ingest.play_first(job_id, user.id):
        raise HTTPException(409, "Dieser Titel ist nicht angekommen.")


# --- Musikprüfung ----------------------------------------------------------------------------


@app.post("/api/check", status_code=202)
def start_check(request: Request, _: AsAdmin):
    request.app.state.check.start()


@app.get("/api/check")
def check_status(request: Request, _: AsAdmin):
    return request.app.state.check.status()


class Decision(BaseModel):
    keep: list[int] = Field(min_length=1)
    drop: dict[int, int] = {}  # gelöschter Titel -> welcher ihn ersetzt


@app.post("/api/check/resolve", status_code=204)
def resolve_duplicates(body: Annotated[list[Decision], Field(max_length=5000)], _: AsAdmin):
    for decision in body:
        check.resolve(decision.keep, decision.drop)


@app.post("/api/check/names/{track_id}/fine", status_code=204)
def name_is_fine(track_id: int, _: AsAdmin):
    check.name_is_fine(track_id)


# --- Sendung ---------------------------------------------------------------------------------


@app.get("/api/live")
def live(request: Request, user: AsDj):
    with db.connect() as con:
        queue = con.execute(
            "SELECT q.id, q.added_by, q.planned, q.front, t.id AS track_id, t.kind, t.title, t.artist, "
            "t.cue_out - t.cue_in AS length, u.name AS added_by_name "
            "FROM queue q JOIN tracks t ON t.id = q.track_id LEFT JOIN users u ON u.id = q.added_by "
            f"ORDER BY {lineup.ORDER}"
        ).fetchall()
    listeners = list(request.app.state.broadcaster.listeners)
    waiting = [dict(r) for r in queue]
    if not user.can("admin"):
        # Wer sich was gewünscht hat und wer gerade zuhört, geht nur den Admin etwas an.
        for q in waiting:
            if q["added_by"] != user.id:
                q["added_by"] = q["added_by_name"] = None
        return {**station(), **on_air_json(request, LEAD), "set": None, "queue": waiting}
    return {
        **station(),
        **on_air_json(request, LEAD),
        "set": sets.on_air(),
        "queue": waiting,
        "listeners": len(listeners),
        "listener_names": sorted({x.name for x in listeners}),
    }


@app.post("/api/queue/{track_id}", status_code=204)
def enqueue(track_id: int, user: AsDj, first: bool = False):
    if first and not user.can("admin"):
        raise HTTPException(403, "Vordrängeln darf nur der Admin.")
    item = get_item(track_id)
    if not item:
        raise HTTPException(404, "Diesen Titel gibt es nicht mehr.")
    check_kind(user, item.kind)
    with db.connect() as con:
        if con.execute("SELECT count(*) FROM queue").fetchone()[0] >= 100:
            raise HTTPException(409, "Die Warteschlange ist voll.")
        lineup.add(con, track_id, user.id, first)


@app.post("/api/queue/{queue_id}/first", status_code=204)
def move_first(queue_id: int, _: AsAdmin):
    with db.connect() as con:
        if not lineup.move_first(con, queue_id):
            raise HTTPException(404, "Der Titel ist nicht mehr in der Warteschlange.")


@app.delete("/api/queue/{queue_id}", status_code=204)
def dequeue(queue_id: int, user: AsDj):
    with db.connect() as con:
        con.execute(
            "DELETE FROM queue WHERE id = ? AND (added_by = ? OR ?)", (queue_id, user.id, user.can("admin"))
        )


# --- Liedwünsche -----------------------------------------------------------------------------

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
Url = Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)]


class Wish(BaseModel):
    artist: Name
    title: Name
    url: Url = ""


@app.post("/api/wishes", status_code=201)
def add_wish(body: Wish, user: AsListener):
    return {"id": wishes.add(user.id, body.artist, body.title, body.url)}


@app.get("/api/wishes/mine")
def my_wishes(user: AsListener):
    return wishes.mine(user.id)


@app.delete("/api/wishes/{wish_id}", status_code=204)
def withdraw_wish(wish_id: int, user: AsListener):
    wishes.withdraw(user.id, wish_id)


@app.get("/api/wishes")
def pending_wishes(_: AsAdmin):
    return wishes.pending()


@app.get("/api/wishes/{wish_id}/search")
def search_wish(wish_id: int, _: AsAdmin):
    wish = wishes.get_open(wish_id)
    return ingest.search_youtube(f"{wish['artist']} {wish['title']}")


@app.post("/api/wishes/{wish_id}/accept")
def accept_wish(
    wish_id: int,
    request: Request,
    user: AsAdmin,
    url: Annotated[Url, Body()] = "",
    first: Annotated[bool, Body()] = False,
):
    return {"state": wishes.accept(request.app.state.ingest, user.id, wish_id, url, first)}


@app.post("/api/wishes/{wish_id}/decline", status_code=204)
def decline_wish(wish_id: int, _: AsAdmin):
    wishes.decline(wish_id)


# --- Eingriffe -------------------------------------------------------------------------------


@app.post("/api/live/skip", status_code=204)
def skip(request: Request, _: AsAdmin):
    request.app.state.mixer.skip()


@app.post("/api/live/{mode}/{track_id}", status_code=204)
def play(mode: Literal["now", "over"], track_id: int, request: Request, _: AsAdmin):
    item = get_item(track_id)
    if not item:
        raise HTTPException(404, "Diesen Titel gibt es nicht mehr.")
    mixer: Mixer = request.app.state.mixer
    if mode == "now":
        mixer.play_now(item)
    elif item.kind == "music":
        raise HTTPException(422, "Nur Spots und Ansagen lassen sich über die Musik legen.")
    else:
        mixer.play_over(item)


# --- Sendeplan -------------------------------------------------------------------------------


ClockTime = Annotated[str, Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")]


class Times(BaseModel):
    """Eine Uhrzeit an Wochentagen oder an einem Datum."""

    model_config = ConfigDict(extra="forbid")
    time: ClockTime | None = None
    days: list[Annotated[int, Field(ge=0, le=6)]] | None = None
    date: dt.date | None = None

    def columns(self, end_of=lambda start: None) -> dict:
        """Prüft die Angaben und liefert die Spalten für die Datenbank. `end_of` kennt das Ende eines Zeitraums."""
        if not self.time:
            raise HTTPException(422, "Bitte eine Uhrzeit angeben.")
        row = {"time": self.time, "days": None, "date": None}
        if self.date:
            row["date"] = self.date.isoformat()
            now = time.time()
            begun = schedule.last_run(row, now)
            if begun and (end_of(begun) or 0) <= now:
                raise HTTPException(422, "Dieser Zeitpunkt ist schon vorbei.")
        elif self.days:
            row["days"] = "".join(str(d) for d in sorted(set(self.days)))
        else:
            raise HTTPException(422, "Bitte mindestens einen Wochentag oder ein Datum auswählen.")
        return row


class Plan(Times):
    """Entweder zu einer Uhrzeit oder immer vor oder nach einem Lied."""

    track_id: int
    rule: Literal["time", "before", "after"]
    mode: Literal["over", "now", "next"] = "over"
    song_id: int | None = None

    def row(self) -> dict:
        """Prüft den Plan und liefert die Spalten für die Datenbank."""
        kinds = {i: item.kind for i in (self.track_id, self.song_id) if i and (item := get_item(i))}
        if kinds.get(self.track_id, "music") == "music":
            raise HTTPException(422, "Bitte eine Ansage oder Werbung auswählen.")
        row = dict.fromkeys(("time", "days", "date", "mode", "song_id"))
        row |= {"track_id": self.track_id, "rule": self.rule}
        if self.rule != "time":
            if kinds.get(self.song_id) != "music":
                raise HTTPException(422, "Bitte das Lied auswählen, zu dem die Ansage gehört.")
            return row | {"song_id": self.song_id}
        return row | self.columns() | {"mode": self.mode}


def local_time(at: float | None) -> str | None:
    """Als fertiger Text, denn es gilt die Zeitzone des Servers und nicht die des Browsers."""
    return at and dt.datetime.fromtimestamp(at).isoformat(timespec="minutes")


@app.get("/api/schedules")
def schedules(_: AsAdmin):
    now = time.time()
    with db.connect() as con:
        rows = con.execute(
            "SELECT s.*, t.title, m.title AS song_title, m.artist AS song_artist FROM schedules s "
            "JOIN tracks t ON t.id = s.track_id LEFT JOIN tracks m ON m.id = s.song_id "
            "ORDER BY s.rule DESC, s.time, s.id"
        ).fetchall()
    entries = []
    for r in rows:
        upcoming = schedule.next_run(r, now) if r["rule"] == "time" else None
        days = [int(d) for d in r["days"] or ""]
        entries.append({**dict(r), "days": days, "next_run": local_time(upcoming)})
    return {"server_time": local_time(now), "entries": entries}


@app.post("/api/schedules", status_code=201)
def add_schedule(body: Plan, _: AsAdmin):
    with db.connect() as con:
        cur = con.execute(
            "INSERT INTO schedules (track_id, rule, time, days, date, mode, song_id) "
            "VALUES (:track_id, :rule, :time, :days, :date, :mode, :song_id)",
            body.row(),
        )
    return {"id": cur.lastrowid}


@app.put("/api/schedules/{plan_id}", status_code=204)
def edit_schedule(plan_id: int, body: Plan, _: AsAdmin):
    with db.connect() as con:
        cur = con.execute(
            "UPDATE schedules SET track_id = :track_id, rule = :rule, time = :time, days = :days, "
            "date = :date, mode = :mode, song_id = :song_id WHERE id = :id",
            {**body.row(), "id": plan_id},
        )
    if not cur.rowcount:
        raise HTTPException(404, "Diesen Eintrag gibt es nicht mehr.")


@app.delete("/api/schedules/{plan_id}", status_code=204)
def delete_schedule(plan_id: int, _: AsAdmin):
    with db.connect() as con:
        con.execute("DELETE FROM schedules WHERE id = ?", (plan_id,))


# --- Sets ------------------------------------------------------------------------------------


class SetBody(Times):
    """Lieder in fester Folge. Ohne Uhrzeit läuft das Set nur auf Knopfdruck."""

    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)]
    track_ids: list[int] = Field(max_length=2000)
    until: ClockTime | None = None
    minutes: int | None = None
    mode: Literal["now", "next"] = "next"
    shuffle: bool = False
    intro_id: int | None = None
    pure: bool = False

    def row(self) -> dict:
        songs = set(self.track_ids)
        if not songs:
            raise HTTPException(422, "Bitte mindestens ein Lied auswählen.")
        with db.connect() as con:
            music = {r["id"] for r in con.execute("SELECT id FROM tracks WHERE kind = 'music'")}
        if len(songs) < len(self.track_ids) or not songs <= music:
            raise HTTPException(422, "Eines der Lieder gibt es nicht mehr. Bitte die Auswahl prüfen.")
        if self.minutes is not None and not 1 <= self.minutes <= 24 * 60:
            raise HTTPException(422, "Die Dauer muss zwischen 1 Minute und 24 Stunden liegen.")
        if self.minutes and self.until:
            raise HTTPException(422, "Bitte entweder eine Dauer oder eine Endzeit angeben.")
        if self.intro_id and ((intro := get_item(self.intro_id)) is None or intro.kind == "music"):
            raise HTTPException(422, "Diese Ansage gibt es nicht mehr.")
        row = self.model_dump(include={"name", "mode", "shuffle", "intro_id", "pure", "minutes"})
        if self.time or self.days or self.date:
            row["until"] = self.until
            return row | self.columns(lambda start: sets.end_of(row, start))
        return row | {"time": None, "days": None, "date": None, "until": None}


def gone() -> HTTPException:
    return HTTPException(404, "Dieses Set gibt es nicht mehr.")


@app.get("/api/sets")
def list_sets(_: AsAdmin):
    now = time.time()
    entries = [
        {
            **s,
            "days": [int(d) for d in s["days"] or ""],
            "next_run": local_time(s["next_run"]),
            "ends_at": local_time(s["ends_at"]),
        }
        for s in sets.overview(now)
    ]
    return {"server_time": local_time(now), "entries": entries}


@app.post("/api/sets", status_code=201)
def add_set(body: SetBody, _: AsAdmin):
    return {"id": sets.save(body.row(), body.track_ids, time.time())}


@app.put("/api/sets/{set_id}", status_code=204)
def edit_set(set_id: int, body: SetBody, _: AsAdmin):
    if not sets.save(body.row(), body.track_ids, time.time(), set_id):
        raise gone()


@app.delete("/api/sets/{set_id}", status_code=204)
def delete_set(set_id: int, _: AsAdmin):
    sets.delete(set_id)


@app.post("/api/sets/{set_id}/start", status_code=204)
def start_set(set_id: int, _: AsAdmin):
    if not sets.start(set_id, time.time()):
        raise HTTPException(409, "In diesem Set sind keine Lieder mehr.")


@app.post("/api/sets/{set_id}/stop", status_code=204)
def stop_set(set_id: int, _: AsAdmin):
    sets.stop(set_id)


# --- Einstellungen und Zugänge -----------------------------------------------------------------


@app.get("/api/settings")
def get_settings(user: AsDj):
    cfg = settings.load()
    return cfg if user.can("admin") else cfg.model_dump(include={"max_music_seconds", "max_upload_mb"})


@app.put("/api/settings")
async def put_settings(body: settings.Settings, request: Request, _: AsAdmin):
    """Ändert nur, was mitgeschickt wird."""
    new = settings.load().model_copy(update={k: getattr(body, k) for k in body.model_fields_set})
    await asyncio.to_thread(settings.save, new)
    if not new.stream_links:
        request.app.state.broadcaster.kick_keys()
    return new


@app.get("/api/users")
def users(_: AsAdmin):
    with db.connect() as con:
        rows = con.execute(
            "SELECT id, name, role, created_at, pw_hash != '' AS has_password FROM users ORDER BY name"
        ).fetchall()
        devices = con.execute(
            "SELECT token_hash AS id, user_id, device, last_seen FROM sessions "
            "WHERE device IS NOT NULL AND expires_at > ? ORDER BY last_seen DESC",
            (time.time(),),
        ).fetchall()
        links = con.execute(
            "SELECT token_hash AS id, user_id, expires_at FROM invites WHERE expires_at > ? ORDER BY expires_at",
            (time.time(),),
        ).fetchall()
        issued = con.execute(
            "SELECT serial, user_id, label, created_at, expires_at FROM certs ORDER BY created_at"
        ).fetchall()

    def of(user, entries):
        return [dict(e) for e in entries if e["user_id"] == user["id"]]

    return [
        {**dict(r), "certs": of(r, issued), "devices": of(r, devices), "invites": of(r, links)} for r in rows
    ]


Role = Literal["listener", "dj", "admin"]


class NewUser(BaseModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=40)]
    role: Role
    password: Password


@app.post("/api/users", status_code=201)
def add_user(body: NewUser, _: AsAdmin):
    try:
        return {"id": auth.create_user(body.name, body.password, body.role)}
    except sqlite3.IntegrityError:
        raise HTTPException(409, f"Den Namen „{body.name}“ gibt es schon.") from None


def new_link(user_id: int) -> dict:
    token, expires_at = auth.create_invite(user_id)
    return {"path": f"/einladung#{token}", "expires_at": expires_at}


@app.post("/api/invites", status_code=201)
def invite(name: Annotated[Name, Body(embed=True, max_length=40)], _: AsAdmin):
    """Neue Person, die nur hören darf und sich ohne Passwort über den Link anmeldet."""
    try:
        return new_link(auth.create_user(name, None, "listener"))
    except sqlite3.IntegrityError:
        raise HTTPException(
            409, f"„{name}“ gibt es schon. Für ein weiteres Gerät klick in der Liste auf „Neuer Geräte-Link“."
        ) from None


@app.post("/api/users/{user_id}/invites", status_code=201)
def invite_device(user_id: int, _: AsAdmin):
    with db.connect() as con:
        if user_or_404(con, user_id)["role"] == "admin":
            raise HTTPException(409, "Admins melden sich mit ihrem Passwort an.")
    return new_link(user_id)


@app.delete("/api/invites/{invite_id}", status_code=204)
def revoke_invite(invite_id: str, _: AsAdmin):
    with db.connect() as con:
        con.execute("DELETE FROM invites WHERE token_hash = ?", (invite_id,))


@app.delete("/api/devices/{device_id}", status_code=204)
async def revoke_device(device_id: str, request: Request, _: AsAdmin):
    def revoke():
        with db.connect() as con:
            row = con.execute(
                "DELETE FROM sessions WHERE token_hash = ? AND device IS NOT NULL RETURNING user_id",
                (device_id,),
            ).fetchone()
            return row and row["user_id"]

    if user_id := await asyncio.to_thread(revoke):
        request.app.state.broadcaster.kick_user(user_id)


class UserPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: Role | None = None
    password: Password | None = None


def user_or_404(con, user_id: int) -> sqlite3.Row:
    row = con.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    if not row:
        raise HTTPException(404, "Dieses Konto gibt es nicht mehr.")
    return row


def protect_last_admin(con, row: sqlite3.Row) -> None:
    admins = con.execute("SELECT count(*) FROM users WHERE role = 'admin'").fetchone()[0]
    if row["role"] == "admin" and admins == 1:
        raise HTTPException(409, "Das ist das letzte Admin-Konto. Es muss mindestens eines geben.")


@app.patch("/api/users/{user_id}", status_code=204)
async def edit_user(user_id: int, body: UserPatch, request: Request, _: AsAdmin):
    def change():
        with db.connect() as con:
            row = user_or_404(con, user_id)
            if body.role and body.role != row["role"]:
                protect_last_admin(con, row)
                con.execute("UPDATE users SET role = ? WHERE id = ?", (body.role, user_id))
        if body.password:
            auth.set_password(user_id, body.password)

    await asyncio.to_thread(change)
    if body.password:
        request.app.state.broadcaster.kick_user(user_id)
    elif body.role == "listener":
        request.app.state.broadcaster.kick_keys(user_id)


@app.delete("/api/users/{user_id}", status_code=204)
async def delete_user(user_id: int, request: Request, _: AsAdmin):
    def delete():
        with db.connect() as con:
            protect_last_admin(con, user_or_404(con, user_id))
            con.execute("DELETE FROM users WHERE id = ?", (user_id,))

    await asyncio.to_thread(delete)
    request.app.state.broadcaster.kick_user(user_id)


@app.post("/api/users/{user_id}/certs", status_code=201)
def add_cert(user_id: int, _: AsAdmin, label: Annotated[str, Body(embed=True, min_length=1, max_length=40)]):
    if not config.CERT_AUTH:
        raise HTTPException(409, "Zertifikate sind in dieser Installation nicht aktiviert.")
    with db.connect() as con:
        name = user_or_404(con, user_id)["name"]
    bundle, password = certs.issue(user_id, name, label.strip())
    slug = re.sub(r"\W+", "-", f"{name}-{label}").strip("-").lower()
    return {"file": f"{slug}.p12", "password": password, "data": base64.b64encode(bundle).decode()}


@app.delete("/api/certs/{serial}", status_code=204)
async def revoke_cert(serial: str, request: Request, _: AsAdmin):
    def revoke():
        with db.connect() as con:
            row = con.execute("DELETE FROM certs WHERE serial = ? RETURNING user_id", (serial,)).fetchone()
            return row and row["user_id"]

    if user_id := await asyncio.to_thread(revoke):
        request.app.state.broadcaster.kick_user(user_id)


class Static(StaticFiles):
    """Der Browser fragt immer nach, ob es eine neue Version gibt, damit Updates sofort ankommen."""

    async def get_response(self, path: str, scope):
        if path.endswith(".html"):  # Seiten gibt es nur über ihre Adresse, denn die prüft die Anmeldung
            raise HTTPException(404)
        return await super().get_response(path, scope)

    def file_response(self, *args, **kwargs):
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = "no-cache"
        return response


app.mount("/static", Static(directory=STATIC), name="static")
