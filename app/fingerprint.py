"""Erkennt gleiche Aufnahmen am Klang, egal in welchem Format und unter welchem Namen.

Chromaprint (in ffmpeg enthalten) macht aus einem Titel rund acht 32-Bit-Werte je Sekunde. Dieselbe Aufnahme
liefert auch als MP3, von YouTube oder leiser fast dieselben Werte, nur manchmal um ein paar Sekunden versetzt.
"""

import subprocess
from dataclasses import dataclass
from itertools import groupby
from pathlib import Path

import numpy as np

from .media import SAFE_INPUT

PER_SECOND = 11025 / 1365  # Werte je Sekunde
MAX_SECONDS = 900
RUN = 24  # rund 3 Sekunden; so lange müssen die Werte im Schnitt übereinstimmen
SIMILAR_BITS = 7  # von 32; Lieder mit gleichen Akkorden und gleichem Tempo kommen auf 9 und mehr


class Unreadable(Exception):
    pass


def compute(path: Path) -> np.ndarray:
    """Mit niedriger Priorität, damit die laufende Sendung immer vorgeht. Unter 3 Sekunden ist er leer."""
    r = subprocess.run(
        ["nice", "-n", "19", "ffmpeg", "-nostdin", "-v", "error", "-threads", "1", *SAFE_INPUT,
         "-t", str(MAX_SECONDS), "-i", str(path), "-map", "0:a:0", "-ac", "1", "-ar", "11025",
         "-f", "chromaprint", "-fp_format", "raw", "pipe:1"],
        capture_output=True, timeout=300,
    )  # fmt: skip
    if r.returncode:
        raise Unreadable(r.stderr.decode(errors="replace")[-300:])
    return np.frombuffer(r.stdout[: len(r.stdout) // 4 * 4], dtype="<u4")


@dataclass(frozen=True)
class Match:
    a: int
    b: int
    share: float  # Anteil des kürzeren Titels, der im anderen vorkommt
    share_long: float  # Anteil des längeren Titels

    @property
    def same(self) -> bool:
        """Praktisch deckungsgleich. Sonst ist es eher eine gekürzte Fassung oder ein Mitschnitt."""
        return self.share >= 0.9 and self.share_long >= 0.8


def _agreement(a: np.ndarray, b: np.ndarray, offset: int) -> int:
    """Wie viele Werte übereinstimmen, wenn b um `offset` verschoben daneben liegt."""
    start, end = max(0, offset), min(len(a), len(b) + offset)
    if end - start < RUN:
        return 0
    kernel = np.ones(RUN) / RUN
    best = np.full(end - start, 32.0)
    for shift in range(-2, 3):  # gleicht kleine Tempounterschiede aus
        lo, hi = max(start, offset + shift), min(end, len(b) + offset + shift)
        if hi - lo < RUN:
            continue
        bits = np.bitwise_count(a[lo:hi] ^ b[lo - offset - shift : hi - offset - shift])
        part = best[lo - start : hi - start]
        np.minimum(part, np.convolve(bits, kernel, "same"), out=part)
    return int((best <= SIMILAR_BITS).sum())


def matches(prints: dict[int, np.ndarray], only: int | None = None) -> list[Match]:
    """Alle Paare gleicher Aufnahmen, mit `only` nur die Paare dieses Titels."""
    ids = [i for i, p in prints.items() if len(p) >= RUN]
    if len(ids) < 2:
        return []
    # Jeder Wert nur einmal je Titel: Lang gehaltene Töne und Stille würden sonst alles überdecken.
    firsts = [np.unique(prints[i], return_index=True) for i in ids]
    values = np.concatenate([v for v, _ in firsts])
    owner = np.repeat(np.arange(len(ids)), [len(v) for v, _ in firsts])
    place = np.concatenate([p for _, p in firsts])
    order = np.argsort(values, kind="stable")
    values, owner, place = values[order], owner[order], place[order]
    # Was in sehr vielen Titeln vorkommt, sagt nichts aus.
    _, start, count = np.unique(values, return_index=True, return_counts=True)
    common = max(20, len(ids) // 10)
    keep = np.repeat(count <= common, count)
    values, owner, place = values[keep], owner[keep], place[keep]

    span = 1 << 20
    votes = []
    for step in range(1, common):
        hit = np.flatnonzero(values[step:] == values[:-step])
        if not len(hit):
            break
        a, b = owner[hit], owner[hit + step]
        if only is not None:
            mine = (a == ids.index(only)) | (b == ids.index(only))
            hit, a, b = hit[mine], a[mine], b[mine]
        offset = place[hit] - place[hit + step]
        votes.append((a * len(ids) + b) * span + (offset + span // 2) // 4)
    if not votes:
        return []
    keys, counts = np.unique(np.concatenate(votes), return_counts=True)
    result = []
    strong = counts >= 4
    for pair, group in groupby(zip(keys[strong], counts[strong], strict=True), key=lambda kc: kc[0] // span):
        a, b = ids[pair // len(ids)], ids[pair % len(ids)]
        best = sorted(group, key=lambda kc: -kc[1])[:3]
        agree = max(_agreement(prints[a], prints[b], int(k % span) * 4 - span // 2 + 2) for k, _ in best)
        short, long = sorted((len(prints[a]), len(prints[b])))
        if agree >= 0.4 * short and agree >= 5 * PER_SECOND:
            result.append(Match(a, b, min(1, agree / short), min(1, agree / long)))
    return result
