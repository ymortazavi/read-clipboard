"""Shared CLI plumbing: .env loading and the TTS endpoint/voice flags."""

from __future__ import annotations

import argparse
import os
from pathlib import Path

from .engine import DEFAULT_VOICE, TTSConfig, ref_path


def load_dotenv() -> None:
    """Fill os.environ from .env (cwd, then project root); real env vars win."""
    for path in (Path.cwd() / ".env", Path(__file__).resolve().parents[2] / ".env"):
        if not path.is_file():
            continue
        for line in path.read_text().splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.removeprefix("export ").partition("=")
            os.environ.setdefault(key.strip(), value.strip().strip("'\""))


def add_tts_args(ap: argparse.ArgumentParser) -> None:
    """Add the endpoint/voice flags every command shares."""
    d = TTSConfig()
    ap.add_argument("--url", default=d.url)
    ap.add_argument("--model", default=d.model)
    ap.add_argument("--voice", default=d.voice)
    ap.add_argument("--ref-audio", default=str(DEFAULT_VOICE),
                    help="WAV file to clone the voice from; '' for a random voice per sentence. "
                         "A sibling .txt is used as its transcript (Drama 3 requires one)")
    ap.add_argument("--ref-seconds", type=float, default=None,
                    help="use only the first N seconds of the reference file (faster start)")
    ap.add_argument("--ref-text", default=None,
                    help="exact transcript of the reference ('' to send none; "
                         "default: the reference's sibling .txt)")
    ap.add_argument("--max-tokens", type=int, default=d.max_tokens,
                    help="audio frame cap per generation chunk")
    ap.add_argument("--api-key", default=os.environ.get("TTS_API_KEY"),
                    help="Bearer token (default: $TTS_API_KEY)")
    ap.add_argument("--sample-rate", type=int, default=d.sample_rate,
                    help="PCM rate assumed when the server does not report one")


def tts_config(a: argparse.Namespace) -> TTSConfig:
    cfg = TTSConfig(url=a.url, model=a.model, voice=a.voice, max_tokens=a.max_tokens,
                    api_key=a.api_key or None, sample_rate=a.sample_rate)
    ref = Path(a.ref_audio).expanduser() if a.ref_audio else None
    if ref is not None and ref.is_file():
        cfg.ref_audio = ref_path(ref, a.ref_seconds)
        # Drama 3 needs the reference's transcript; a sibling .txt provides it.
        if a.ref_text is None:
            transcript = ref.with_suffix(".txt")
            cfg.ref_text = transcript.read_text().strip() if transcript.is_file() else None
        else:
            cfg.ref_text = a.ref_text or None
    else:
        cfg.ref_audio = a.ref_audio or None
        cfg.ref_text = a.ref_text or None
    return cfg