"""Audio engine: clip model, streaming TTS fetcher, and WSOLA time-stretch player."""

from __future__ import annotations

import json
import re
import tempfile
import threading
import time
import urllib.request
import wave
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import sounddevice as sd

SAMPLE_RATE = 44100  # playback rate; Drama 3's native output rate, so no resampling


# --------------------------------------------------------------------------- text


_ABBREVIATIONS = {
    "mr", "mrs", "ms", "dr", "prof", "sr", "jr", "st", "mt", "vs", "etc", "eg", "ie",
    "e.g", "i.e", "fig", "no", "vol", "approx", "inc", "ltd", "co", "corp", "dept",
    "jan", "feb", "mar", "apr", "jun", "jul", "aug", "sep", "sept", "oct", "nov", "dec",
    "u.s", "u.k", "a.m", "p.m", "ph.d", "cf", "al", "op", "ca",
}
# Sentence end: terminal punctuation, optional closing quotes/brackets, then whitespace.
_SENT_END = re.compile(r"[.!?…]+[\"'”’)\]]*(?=\s)")
_LIST_ITEM = re.compile(r"\s*(?:[-*•‣▪◦]|\d+[.)]|[a-zA-Z][.)])\s+")


def _paragraphs(text: str) -> list[str]:
    """Group lines into paragraphs. Hard-wrapped lines are joined back together;
    blank lines, list items and headings (lines without terminal punctuation
    followed by a new block) start a new paragraph."""
    paras: list[str] = []
    cur: list[str] = []
    for line in text.split("\n"):
        line = line.strip()
        if not line:
            if cur:
                paras.append(" ".join(cur))
                cur = []
            continue
        if cur and _LIST_ITEM.match(line):
            paras.append(" ".join(cur))
            cur = []
        cur.append(line)
    if cur:
        paras.append(" ".join(cur))
    return paras


def _sentences(para: str) -> list[str]:
    out: list[str] = []
    start = 0
    for m in _SENT_END.finditer(para):
        end = m.end()
        nxt = para[end:].lstrip()[:1]
        # next word starts lowercase -> mid-sentence ("here… then", unknown abbreviations)
        if nxt.islower():
            continue
        before = para[start:m.start()]
        if m.group().startswith(".") and len(m.group().rstrip("\"'”’)]")) == 1 and before.strip():
            word = before.rsplit(None, 1)[-1].lower().lstrip("(\"'“‘")
            # abbreviation ("Dr.", "e.g."), single initial ("J. Smith"),
            # or a leading list number ("1. First item") -> not a boundary
            if (
                word in _ABBREVIATIONS
                or (len(word) == 1 and word.isalpha())
                or (word.isdigit() and not before.strip()[len(word):].strip())
            ):
                continue
        s = para[start:end].strip()
        if s:
            out.append(s)
        start = end
    tail = para[start:].strip()
    if tail:
        out.append(tail)
    return out


def _split_long(s: str, max_chars: int) -> list[str]:
    """Last resort for a single sentence too long for the model: split at clause
    punctuation (; : , —), then whitespace."""
    out: list[str] = []
    while len(s) > max_chars:
        cut = -1
        for pat in (r"[;:]\s", r"[,—–]\s", r"\s"):
            cands = [m.start() + 1 for m in re.finditer(pat, s[:max_chars])]
            cands = [c for c in cands if c >= max_chars // 3]
            if cands:
                cut = cands[-1]
                break
        if cut < 0:
            cut = max_chars
        out.append(s[:cut].strip())
        s = s[cut:].strip()
    if s:
        out.append(s)
    return out


def split_text(text: str, max_chars: int = 800) -> list[str]:
    """Split text into whole sentences. Only sentences longer than max_chars
    (rare; protects the model's context limit) are split further."""
    text = re.sub(r"[ \t ]+", " ", text.replace("\r\n", "\n").replace("\r", "\n"))
    out: list[str] = []
    for para in _paragraphs(text):
        for s in _sentences(para):
            out.extend(_split_long(s, max_chars) if len(s) > max_chars else [s])
    return out


# --------------------------------------------------------------------------- clip


@dataclass
class Segment:
    text: str
    start: int | None = None  # sample offset into clip audio
    end: int | None = None
    error: str | None = None


@dataclass
class Clip:
    text: str
    segments: list[Segment]
    created: float = field(default_factory=time.time)
    _buf: np.ndarray = field(default_factory=lambda: np.zeros(SAMPLE_RATE * 10, np.float32))
    length: int = 0  # valid samples in _buf
    next_seg: int = 0  # next segment to synthesize
    done: bool = False
    # (ref_audio, ref_text), frozen when synthesis starts, so switching the
    # voice mid-session never mixes two voices inside one clip. None: not started.
    voice: tuple[str | None, str | None] | None = None
    lock: threading.Lock = field(default_factory=threading.Lock)

    @classmethod
    def from_text(cls, text: str) -> "Clip":
        segs = [Segment(s) for s in split_text(text)]
        return cls(text=text, segments=segs, done=not segs)

    def append(self, samples: np.ndarray) -> None:
        with self.lock:
            need = self.length + len(samples)
            if need > len(self._buf):
                new = np.zeros(max(need, len(self._buf) * 2), np.float32)
                new[: self.length] = self._buf[: self.length]
                self._buf = new
            self._buf[self.length : need] = samples
            self.length = need

    def read(self, start: int, n: int) -> np.ndarray:
        """Return up to n samples from start (may be shorter if not yet available)."""
        with self.lock:
            start = max(0, start)
            end = min(self.length, start + n)
            if end <= start:
                return np.zeros(0, np.float32)
            return self._buf[start:end].copy()

    def write_wav(self, path: str | Path) -> None:
        """Write the synthesized audio so far as a 16-bit mono WAV."""
        with wave.open(str(path), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(SAMPLE_RATE)
            pcm = np.clip(self._buf[: self.length], -1.0, 1.0)
            w.writeframes((pcm * 32767).astype("<i2").tobytes())

    def segment_at(self, pos: int) -> int:
        for i, s in enumerate(self.segments):
            if s.start is not None and s.end is not None and s.start <= pos < s.end:
                return i
            if s.start is not None and s.end is None and pos >= s.start:
                return i
        return -1

    @property
    def title(self) -> str:
        t = " ".join(self.text.split())
        return t[:60] + ("…" if len(t) > 60 else "")


# --------------------------------------------------------------------------- tts


@dataclass
class TTSConfig:
    url: str = "http://127.0.0.1:8000/v1/audio/speech"
    model: str = "mlx-community/fish-audio-drama-3-4bit"
    voice: str = "default"
    # Local path of a WAV to clone; the server reads it from disk.
    ref_audio: str | None = None
    # Exact transcript of the reference; Drama 3 requires one alongside ref_audio.
    ref_text: str | None = None
    # Trim any reference to its first N seconds (faster time to first audio).
    ref_seconds: float | None = None
    # Caps the frames of one generation chunk (mlx-audio calls it max_tokens).
    max_tokens: int = 4000
    # Sent as a Bearer token when set.
    api_key: str | None = None
    # PCM rate assumed when the server sends no x-audio-sample-rate header.
    sample_rate: int = 44100
    # Audio seconds per streamed chunk. The mlx-audio server defaults to 2.0,
    # which is far too coarse for live playback; the model itself wants ~0.32.
    streaming_interval: float = 0.32


def _request(cfg: TTSConfig, body: dict) -> urllib.request.Request:
    req = urllib.request.Request(
        cfg.url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"}
    )
    if cfg.api_key:
        req.add_header("Authorization", f"Bearer {cfg.api_key}")
    return req


def ref_path(path: Path, seconds: float | None = None) -> str:
    """Return the ref_audio the local server takes: a WAV file path.

    The server reads the file from disk, so no upload happens — unless `seconds`
    trims it (16-bit PCM only) into a temp file, because the model's time to
    first audio grows with the length of the reference."""
    if not seconds:
        return str(path)
    with wave.open(str(path), "rb") as w:
        rate, channels, width = w.getframerate(), w.getnchannels(), w.getsampwidth()
        if width != 2:
            raise ValueError(f"{path}: trimming needs a 16-bit PCM WAV")
        total = w.getnframes()
        keep = min(total, int(seconds * rate))
        x = np.frombuffer(w.readframes(keep), dtype="<i2").reshape(-1, channels).astype(np.float32)
    if keep < total:
        fade = min(keep, int(0.05 * rate))  # avoid a click at the cut
        x[keep - fade:] *= np.linspace(1, 0, fade, dtype=np.float32)[:, None]
    trimmed = tempfile.NamedTemporaryFile(prefix="read-clipboard-ref-", suffix=".wav", delete=False)
    with wave.open(trimmed.name, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(x.astype("<i2").tobytes())
    trimmed.close()
    return trimmed.name


class Synthesizer(threading.Thread):
    """Background worker: streams PCM for the segments of whichever clip needs it most."""

    def __init__(self, cfg: TTSConfig, pick_clip, on_update):
        super().__init__(daemon=True)
        self.cfg = cfg
        self.pick_clip = pick_clip  # () -> Clip | None
        self.on_update = on_update  # () -> None
        self.wake = threading.Event()
        self.stop = False
        self.error: str | None = None
        # Sticky count of failed segments; .error only shows the latest one.
        self.failures = 0

    def run(self) -> None:
        while not self.stop:
            clip = self.pick_clip()
            if clip is None:
                self.wake.wait(0.5)
                self.wake.clear()
                continue
            self._synth_next(clip)

    def _synth_next(self, clip: Clip) -> None:
        idx = clip.next_seg
        seg = clip.segments[idx]
        seg.start = clip.length
        # Freeze the clip's voice at first synthesis: later config changes (the
        # TUI voice picker) only affect clips that have not started yet.
        if clip.voice is None:
            clip.voice = (self.cfg.ref_audio, self.cfg.ref_text)
        body = {
            "model": self.cfg.model,
            "input": seg.text,
            "voice": self.cfg.voice,
            "response_format": "pcm",
            "stream": True,
            "streaming_interval": self.cfg.streaming_interval,
            "max_tokens": self.cfg.max_tokens,
        }
        if clip.voice[0]:
            body["ref_audio"] = clip.voice[0]
        if clip.voice[1]:
            body["ref_text"] = clip.voice[1]
        req = _request(self.cfg, body)
        try:
            # Generous timeout: a cold server loads the ~22 GB model on the first request.
            with urllib.request.urlopen(req, timeout=300) as r:
                rate = int(r.headers.get("x-audio-sample-rate", self.cfg.sample_rate))
                leftover = b""
                while True:
                    chunk = r.read1(16384)
                    if not chunk:
                        break
                    chunk = leftover + chunk
                    usable = len(chunk) - (len(chunk) % 2)
                    leftover = chunk[usable:]
                    pcm = np.frombuffer(chunk[:usable], dtype="<i2").astype(np.float32) / 32768.0
                    if rate != SAMPLE_RATE:
                        pcm = _resample(pcm, rate, SAMPLE_RATE)
                    clip.append(pcm)
                    self.on_update()
            # small breath between sentences
            clip.append(np.zeros(int(SAMPLE_RATE * 0.12), np.float32))
            self.error = None
        except Exception as e:  # network / server failure: mark & move on
            seg.error = str(e)
            self.error = f"TTS error: {e}"
            self.failures += 1
        seg.end = clip.length
        clip.next_seg = idx + 1
        if clip.next_seg >= len(clip.segments):
            clip.done = True
        self.on_update()


def _resample(x: np.ndarray, src: int, dst: int) -> np.ndarray:
    n = int(round(len(x) * dst / src))
    return np.interp(np.linspace(0, len(x) - 1, n), np.arange(len(x)), x).astype(np.float32)


# --------------------------------------------------------------------------- player


class Player:
    """Plays a Clip through sounddevice with pitch-preserving speed (WSOLA)."""

    N = 2048  # frame size (~46ms)
    HS = N // 2  # synthesis hop
    TOL = 512  # search tolerance (samples)

    def __init__(self, on_finish):
        self.on_finish = on_finish
        self.clip: Clip | None = None
        self.pos = 0.0  # analysis position (samples into clip)
        self.speed = 1.0
        self.paused = False
        self.buffering = False
        self.volume = 1.0
        self.win = np.hanning(self.N + 1)[:-1].astype(np.float32)
        self.lock = threading.RLock()
        self._reset_dsp()
        self.stream = sd.OutputStream(
            samplerate=SAMPLE_RATE, channels=1, dtype="float32", blocksize=1024, callback=self._cb
        )
        self.stream.start()

    # ---- control ----
    def load(self, clip: Clip | None, pos: float = 0.0) -> None:
        with self.lock:
            self.clip = clip
            self.pos = pos
            self._reset_dsp()

    def seek(self, pos: float) -> None:
        with self.lock:
            if self.clip is None:
                return
            limit = self.clip.length if self.clip.done else max(self.clip.length, 0)
            self.pos = float(min(max(0.0, pos), limit))
            self._reset_dsp()

    def seek_rel(self, seconds: float) -> None:
        self.seek(self.pos + seconds * SAMPLE_RATE)

    def set_speed(self, speed: float) -> None:
        with self.lock:
            self.speed = float(min(4.0, max(0.25, round(speed, 2))))

    def close(self) -> None:
        self.stream.stop()
        self.stream.close()

    # ---- dsp ----
    def _reset_dsp(self) -> None:
        self.ola = np.zeros(self.N, np.float32)
        self.prev = -1  # last frame start used, -1 => none
        self.fifo = np.zeros(0, np.float32)

    def _step(self) -> bool:
        """Produce HS output samples into fifo. Returns False if starved."""
        clip = self.clip
        N, HS, TOL = self.N, self.HS, self.TOL
        p = int(self.pos)
        if self.speed == 1.0 or self.prev < 0:
            best = p
        else:
            nat = clip.read(self.prev + HS, N)
            lo = max(0, p - TOL)
            region = clip.read(lo, p + TOL + N - lo)
            if len(nat) < N or len(region) < N + 1:
                best = p
            else:
                c = np.correlate(region[::4], nat[::4], "valid")
                best = lo + int(np.argmax(c)) * 4
        frame = clip.read(best, N)
        if len(frame) < N:
            if not clip.done:
                return False
            frame = np.pad(frame, (0, N - len(frame)))
        self.ola += frame * self.win
        self.fifo = np.concatenate([self.fifo, self.ola[:HS]])
        self.ola = np.concatenate([self.ola[HS:], np.zeros(HS, np.float32)])
        self.prev = best
        self.pos += HS * self.speed
        return True

    def _cb(self, outdata, frames, _time, _status) -> None:
        out = np.zeros(frames, np.float32)
        finished = False
        with self.lock:
            clip = self.clip
            if clip is not None and not self.paused:
                starved = False
                while len(self.fifo) < frames:
                    if clip.done and self.pos >= clip.length:
                        finished = True
                        break
                    if not self._step():
                        starved = True
                        break
                self.buffering = starved and len(self.fifo) < frames
                n = min(frames, len(self.fifo))
                if not self.buffering or finished:
                    out[:n] = self.fifo[:n]
                    self.fifo = self.fifo[n:]
                if finished and len(self.fifo) == 0:
                    self.clip = None
            else:
                self.buffering = False
        outdata[:, 0] = np.clip(out * self.volume, -1, 1)
        if finished and self.clip is None:
            self.on_finish(clip)
