"""Sende-Engine: mischt die Titel zu einem endlosen Signal und kodiert es als MP3.

    ffmpeg (je Titel) -> PCM -> Mischer (numpy) -> ffmpeg (MP3) -> Broadcaster -> Hörer

Der Mischer läuft in einem eigenen Thread, getaktet nach der Uhr und immer LEAD Sekunden voraus,
damit kurze Hänger nicht hörbar werden.
"""

import asyncio
import contextlib
import logging
import math
import os
import queue
import select
import subprocess
import threading
import time
from collections import deque
from dataclasses import dataclass, field

import numpy as np

from . import config, sets, settings
from .media import SAFE_INPUT
from .rotation import Item

log = logging.getLogger("radio.engine")

RATE = 44100
BLOCK = RATE // 10  # 100 ms
LEAD = 1.0
DUCK_LEVEL = 0.22  # Musiklautstärke, während eine Ansage darüberliegt
DUCK_SECONDS = 0.5
CUT_SECONDS = 0.8  # Ausblenden bei „Sofort“ und Überspringen
BURST_SECONDS = 4  # Startvorrat für neue Hörer
LISTENER_DELAY = LEAD + BURST_SECONDS  # so weit hängen Hörer hinter dem Mischer
READ_TIMEOUT = 5.0


class Deck:
    """Ein laufender Titel mit eigener Blende."""

    def __init__(self, item: Item, fade_in: float = 0):
        self.item = item
        self.total = int(item.length * RATE)
        self.pos = 0
        self.finished = False
        self.gain = 10 ** (item.gain_db / 20)
        self.level = 0.0 if fade_in else 1.0
        self.slope = 1 / (fade_in * RATE) if fade_in else 0.0
        self._pending = b""
        self._proc = subprocess.Popen(
            ["ffmpeg", "-nostdin", "-v", "error", *SAFE_INPUT, "-i", item.path,
             "-map", "0:a:0", "-af", f"atrim=start={item.cue_in}:end={item.cue_out}",
             "-ac", "2", "-ar", str(RATE), "-f", "f32le", "pipe:1"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        )  # fmt: skip

    @property
    def remaining(self) -> float:
        return max(0, self.total - self.pos) / RATE

    def fade_out(self, seconds: float) -> None:
        if seconds <= 0:
            self.close()
        else:
            self.slope = -1 / (seconds * RATE)

    def _read(self, size: int) -> bytes:
        """Liest genau `size` Bytes; weniger nur am Ende oder wenn der Dekoder hängt."""
        fd = self._proc.stdout.fileno()
        buf = bytearray(self._pending)
        deadline = time.monotonic() + READ_TIMEOUT
        while len(buf) < size:
            ready, _, _ = select.select([fd], [], [], max(0, deadline - time.monotonic()))
            if not ready:
                log.warning("Dekoder hängt, überspringe: %s", self.item.title)
                break
            data = os.read(fd, size - len(buf))
            if not data:
                break
            buf += data
        return bytes(buf)

    def render(self, n: int) -> np.ndarray:
        out = np.zeros((n, 2), dtype=np.float32)
        if self.finished:
            return out
        raw = self._read(n * 8)
        got = len(raw) // 8
        if got:
            out[:got] = np.frombuffer(raw[: got * 8], dtype=np.float32).reshape(-1, 2)
        self.pos += got

        gain = self.gain
        if self.slope:
            ramp = np.clip(self.level + self.slope * np.arange(1, n + 1), 0, 1)
            self.level = float(ramp[-1])
            # Sinus-Kennlinie: zwei gegenläufige Blenden bleiben zusammen gleich laut.
            gain = gain * np.sin(ramp * (math.pi / 2))[:, None]
            if self.level >= 1:
                self.slope = 0.0
        out *= gain

        if got < n or (self.slope < 0 and self.level <= 0):
            if self.pos < min(self.total, RATE) and got < n:
                log.warning("Datei liefert keinen Ton: %s", self.item.path)
            self.close()
        return out

    def close(self) -> None:
        self.finished = True
        if self._proc.poll() is None:
            self._proc.kill()
        self._proc.stdout.close()
        self._proc.wait()


def soft_limit(x: np.ndarray, knee: float = 0.8) -> np.ndarray:
    """Unterhalb von `knee` unverändert, darüber weich gegen 1 statt hart geclippt."""
    over = np.abs(x) > knee
    if over.any():
        head = 1 - knee
        x[over] = np.sign(x[over]) * (knee + head * np.tanh((np.abs(x[over]) - knee) / head))
    return x


@dataclass(frozen=True)
class OnAir:
    since: float  # ab wann dieser Zustand gilt
    item: Item | None = None
    started_at: float = 0  # Start des Titels; bleibt gleich, wenn nur eine Ansage darübergelegt wird
    overlay: Item | None = None


class Mixer:
    """Reine Programmlogik ohne Uhr und Ausgabe: liefert Block für Block das Sendesignal."""

    def __init__(self, rotation, clock=time.time):
        self.rotation = rotation
        self.clock = clock
        self.current: Deck | None = None
        self.upnext: Deck | None = None
        self.fading: list[Deck] = []
        self.overlays: deque[Deck] = deque()
        self.duck = 1.0
        self.commands: queue.SimpleQueue = queue.SimpleQueue()
        self.retry_at = 0.0
        self.next_schedule_check = 0.0
        self.current_started = 0.0
        self.history: deque[OnAir] = deque([OnAir(clock())], maxlen=50)

    # --- Bedienung aus anderen Threads -------------------------------------------------

    def skip(self) -> None:
        self.commands.put(("skip", None))

    def play_now(self, item: Item) -> None:
        self.commands.put(("now", item))

    def play_over(self, item: Item) -> None:
        self.commands.put(("over", item))

    def on_air(self, delay: float = 0) -> OnAir:
        """Was läuft, bzw. was Hörer mit `delay` Sekunden Verzug gerade hören."""
        at = self.clock() - delay
        entries = list(self.history)
        for entry in reversed(entries):
            if entry.since <= at:
                return entry
        # Kurz nach dem Start gibt es noch keinen Verzug: Hörer hören gleich den ersten Titel.
        return next((e for e in entries if e.item), entries[0])

    # --- Ablauf ------------------------------------------------------------------------

    def _announce(self) -> None:
        cur = self.current
        self.history.append(
            OnAir(
                since=self.clock(),
                item=cur.item if cur else None,
                started_at=self.current_started,
                overlay=self.overlays[0].item if self.overlays else None,
            )
        )

    def _pick(self, fade_in: float) -> Deck | None:
        if self.clock() < self.retry_at:
            return None
        try:
            item = self.rotation.next_item()
        except Exception:
            log.exception("Titelauswahl fehlgeschlagen")
            item = None
        if item is None:
            self.retry_at = self.clock() + 2
            return None
        return Deck(item, fade_in=fade_in if item.kind == "music" else 0)

    def _go_live(self, deck: Deck, fade_out: float) -> None:
        if self.current and not self.current.finished:
            self.current.fade_out(fade_out)
            self.fading.append(self.current)
        self.current = deck
        self.current_started = self.clock()
        self._announce()
        self._log_start(deck.item)

    def _log_start(self, item: Item) -> None:
        try:
            self.rotation.started(item)
        except Exception:
            log.exception("Titelstart konnte nicht gespeichert werden")

    def _handle_commands(self) -> None:
        while True:
            try:
                name, item = self.commands.get_nowait()
            except queue.Empty:
                return
            if name == "over":
                self._lay_over(item)
            elif name == "now":
                self._go_live(Deck(item), CUT_SECONDS)
            elif name == "skip" and self.current:
                deck = self.upnext or self._pick(fade_in=0)
                self.upnext = None
                if deck:
                    self._go_live(deck, CUT_SECONDS)

    def _lay_over(self, item: Item) -> None:
        self.overlays.append(Deck(item))
        if len(self.overlays) == 1:
            self._announce()

    def _run_schedule(self) -> None:
        """Startet Sets und Ansagen so viel früher, dass sie bei den Hörern pünktlich ankommen."""
        if self.clock() < self.next_schedule_check:
            return
        self.next_schedule_check = self.clock() + 0.5
        try:
            until = self.clock() + LISTENER_DELAY
            due = self.rotation.scheduled(until)
            if begins := sets.begin_due(until):
                # Eine Ansage zur selben Zeit kommt zuerst, das Set schließt sich an.
                self._open_set(at_once=begins == "now" and not any(mode == "now" for _, mode in due))
            cut = False
            for item, mode in due:
                # Gesprochenes läuft nie gleichzeitig: Fällt es zusammen, kommt eins nach dem anderen.
                cur = self.current
                speaking = cur and not cur.finished and cur.item.kind != "music"
                if mode != "next" and self.overlays:
                    self._lay_over(item)
                elif mode == "now" and not cut:
                    self._go_live(Deck(item), CUT_SECONDS)
                    cut = True
                elif mode == "over" and not speaking:
                    self._lay_over(item)
                else:
                    self.rotation.put_next(item.track_id)
        except Exception:
            log.exception("Sendeplan konnte nicht ausgeführt werden")

    def _open_set(self, at_once: bool) -> None:
        keep = self.rotation.make_room(self.upnext and self.upnext.item)
        if self.upnext and not keep:
            self.upnext.close()
            self.upnext = None
        if at_once and (item := self.rotation.open_set()):
            self._go_live(Deck(item), CUT_SECONDS)

    def _speech_clash(self, deck: Deck) -> bool:
        """Ein Spot soll nicht starten, solange noch eine Ansage über der Musik läuft."""
        return bool(self.overlays) and deck.item.kind != "music"

    def _advance(self) -> None:
        cur = self.current
        if cur is None or cur.finished:
            deck = self.upnext or self._pick(fade_in=0)
            self.upnext = None
            if deck and self._speech_clash(deck):
                self.upnext = deck
            elif deck:
                self._go_live(deck, 0)
            elif cur is not None:
                self.current = None
                self._announce()
            return

        fade = min(settings.load().crossfade_seconds, cur.item.length / 3)
        if self.upnext is None and fade and cur.remaining <= fade:
            # Nur Musik geht in Musik weich über; Sprache startet immer in voller Lautstärke.
            self.upnext = self._pick(fade_in=fade if cur.item.kind == "music" else 0)
        if self.upnext:
            both_music = cur.item.kind == self.upnext.item.kind == "music"
            overlap = fade if both_music else min(fade, 1.0) if cur.item.kind == "music" else 0
            if cur.remaining <= overlap and not self._speech_clash(self.upnext):
                deck, self.upnext = self.upnext, None
                self._go_live(deck, cur.remaining)

    def render(self, n: int = BLOCK) -> np.ndarray:
        self._handle_commands()
        self._run_schedule()
        self._advance()

        decks = [*self.fading, *([self.current] if self.current else [])]
        out = np.zeros((n, 2), dtype=np.float32)
        for deck in decks:
            out += deck.render(n)
        self.fading = [d for d in self.fading if not d.finished]

        self._mix_overlay(out, n)
        return soft_limit(out)

    def _mix_overlay(self, out: np.ndarray, n: int) -> None:
        target = DUCK_LEVEL if self.overlays else 1.0
        if self.duck != target:
            step = (1 - DUCK_LEVEL) / (DUCK_SECONDS * RATE)
            t = np.arange(1, n + 1)
            if target < self.duck:
                ramp = np.maximum(target, self.duck - step * t)
            else:
                ramp = np.minimum(target, self.duck + step * t)
            self.duck = float(ramp[-1])
            out *= ramp[:, None]
        elif target != 1.0:
            out *= target

        if self.overlays and self.duck == DUCK_LEVEL:
            if self.overlays[0].pos == 0:
                self._log_start(self.overlays[0].item)
            out += self.overlays[0].render(n)
            if self.overlays[0].finished:
                self.overlays.popleft()
                self._announce()

    def reset(self) -> None:
        for deck in [self.current, self.upnext, *self.fading, *self.overlays]:
            if deck and not deck.finished:
                deck.close()
        self.current = self.upnext = None
        self.fading = []
        self.overlays.clear()
        self.retry_at = self.clock() + 2
        self._announce()


class Encoder:
    """MP3-Kodierer. Gibt ausschließlich ganze MP3-Frames weiter, damit Hörer sauber einsteigen."""

    def __init__(self, on_frames):
        self.on_frames = on_frames
        self.last_output = time.monotonic()
        self._start()

    def _start(self) -> None:
        self.proc = subprocess.Popen(
            ["ffmpeg", "-nostdin", "-v", "error",
             "-f", "s16le", "-ar", str(RATE), "-ac", "2", "-i", "pipe:0",
             "-c:a", "libmp3lame", "-b:a", f"{config.STREAM_BITRATE}k", "-reservoir", "0",
             "-write_xing", "0", "-id3v2_version", "0", "-flush_packets", "1", "-f", "mp3", "pipe:1"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        )  # fmt: skip
        threading.Thread(target=self._pump, args=(self.proc,), daemon=True, name="encoder").start()

    def _pump(self, proc) -> None:
        base = 144 * config.STREAM_BITRATE * 1000 // RATE
        buf = b""
        while data := proc.stdout.read1(16384):
            buf += data
            end = 0
            while len(buf) - end >= 4:
                size = base + (buf[end + 2] >> 1 & 1)  # Padding-Bit
                if len(buf) - end < size:
                    break
                end += size
            if end:
                self.last_output = time.monotonic()
                self.on_frames(buf[:end])
                buf = buf[end:]

    def write(self, block: np.ndarray) -> None:
        try:
            self.proc.stdin.write((block * 32767).astype("<i2").tobytes())
            self.proc.stdin.flush()
        except OSError:
            log.error("Kodierer beendet, starte neu")
            self.stop()
            self._start()

    def stop(self) -> None:
        self.proc.kill()
        self.proc.wait()


@dataclass(eq=False)
class Listener:
    user_id: int
    name: str
    by_key: bool = False  # über die Stream-Adresse statt angemeldet
    queue: asyncio.Queue = field(default_factory=lambda: asyncio.Queue(maxsize=600))


class Broadcaster:
    """Verteilt den Stream an alle Hörer. Lebt vollständig im asyncio-Loop."""

    def __init__(self):
        self.listeners: set[Listener] = set()
        self.burst: deque[bytes] = deque()
        self.burst_size = 0
        self.burst_limit = config.STREAM_BITRATE * 1000 // 8 * BURST_SECONDS

    def publish(self, chunk: bytes) -> None:
        self.burst.append(chunk)
        self.burst_size += len(chunk)
        while self.burst_size > self.burst_limit:
            self.burst_size -= len(self.burst.popleft())
        for listener in list(self.listeners):
            try:
                listener.queue.put_nowait(chunk)
            except asyncio.QueueFull:
                self.drop(listener)  # Verbindung ist tot oder viel zu langsam

    def subscribe(self, user_id: int, name: str, by_key: bool = False) -> Listener:
        if by_key:
            # Eine weitergegebene Adresse nützt nichts: Es hört immer nur das Gerät, das zuletzt kam.
            self.kick_keys(user_id)
        listener = Listener(user_id, name, by_key)
        listener.queue.put_nowait(b"".join(self.burst))
        self.listeners.add(listener)
        return listener

    def drop(self, listener: Listener) -> None:
        self.listeners.discard(listener)
        while not listener.queue.empty():
            listener.queue.get_nowait()
        listener.queue.put_nowait(None)

    def kick_user(self, user_id: int) -> None:
        for listener in [x for x in self.listeners if x.user_id == user_id]:
            self.drop(listener)

    def kick_keys(self, user_id: int | None = None) -> None:
        for listener in [x for x in self.listeners if x.by_key and user_id in (None, x.user_id)]:
            self.drop(listener)


class Engine(threading.Thread):
    def __init__(self, mixer: Mixer, loop: asyncio.AbstractEventLoop, broadcaster: Broadcaster):
        super().__init__(daemon=True, name="engine")
        self.mixer = mixer
        self.loop = loop
        self.broadcaster = broadcaster
        self.stopping = threading.Event()
        self.encoder: Encoder | None = None

    def _publish(self, chunk: bytes) -> None:
        with contextlib.suppress(RuntimeError):  # Loop ist beim Herunterfahren schon geschlossen
            self.loop.call_soon_threadsafe(self.broadcaster.publish, chunk)

    @property
    def healthy(self) -> bool:
        return self.encoder is not None and time.monotonic() - self.encoder.last_output < 10

    def run(self) -> None:
        self.encoder = Encoder(self._publish)
        threading.Thread(target=self._watchdog, daemon=True, name="watchdog").start()
        due = time.monotonic()
        while not self.stopping.is_set():
            try:
                block = self.mixer.render()
            except Exception:
                log.exception("Mischer-Fehler, setze neu auf")
                self.mixer.reset()
                block = np.zeros((BLOCK, 2), dtype=np.float32)
            self.encoder.write(block)
            due += BLOCK / RATE
            ahead = due - time.monotonic()
            if ahead > LEAD:
                self.stopping.wait(ahead - LEAD)
            elif ahead < -5:
                due = time.monotonic()  # z. B. nach einem angehaltenen Rechner nicht im Zeitraffer aufholen
        self.mixer.reset()
        self.encoder.stop()

    def _watchdog(self) -> None:
        """Letzte Sicherung für den 24/7-Betrieb: Docker startet den Container neu."""
        while not self.stopping.wait(5):
            if time.monotonic() - self.encoder.last_output > 30:
                log.critical("Seit 30 Sekunden kein Signal, beende den Prozess für einen Neustart")
                os._exit(1)
