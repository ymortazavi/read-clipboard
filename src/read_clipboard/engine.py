"""Audio engine: clip model, streaming TTS fetcher, and WSOLA time-stretch player."""

from __future__ import annotations

import json
import re
import threading
import time
import urllib.request
from dataclasses import dataclass, field

import numpy as np
import sounddevice as sd

SAMPLE_RATE = 44100


# --------------------------------------------------------------------------- text


def split_text(text: str, max_chars: int = 280) -> list[str]:
    """Split text into sentence-ish segments no longer than max_chars."""
    text = re.sub(r"[ \t]+", " ", text.replace("\r", "")).strip()
    out: list[str] = []
    for para in re.split(r"\n\s*\n|\n", text):
        para = para.strip()
        if not para:
            continue
        sentences = re.split(r"(?<=[.!?;:…])[\"')\]]*\s+", para)
        for s in sentences:
            s = s.strip()
            while len(s) > max_chars:
                cut = s.rfind(",", 0, max_chars)
                if cut < max_chars // 3:
                    cut = s.rfind(" ", 0, max_chars)
                if cut < max_chars // 3:
                    cut = max_chars
                out.append(s[: cut + 1].strip())
                s = s[cut + 1 :].strip()
            if s:
                out.append(s)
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
    url: str = "http://192.0.2.1:4300/v1/audio/speech"
    model: str = "fishaudio/drama-3"
    voice: str = "default"
    ref_audio: str | None = "file:///voices/ltr_4446.wav"
    ref_text: str | None = "<transcript of ltr_4446.wav>"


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
        body = {
            "model": self.cfg.model,
            "input": seg.text,
            "voice": self.cfg.voice,
            "response_format": "pcm",
            "stream": True,
            "stream_format": "audio",
        }
        if self.cfg.ref_audio:
            body["ref_audio"] = self.cfg.ref_audio
        if self.cfg.ref_text:
            body["ref_text"] = self.cfg.ref_text
        req = urllib.request.Request(
            self.cfg.url,
            data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                rate = int(r.headers.get("x-audio-sample-rate", SAMPLE_RATE))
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
