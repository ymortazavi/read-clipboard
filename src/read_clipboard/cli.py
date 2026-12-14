"""Shared CLI plumbing: .env loading and the TTS endpoint/voice flags."""

from __future__ import annotations

import argparse
import os
from pathlib import Path

from .engine import TTSConfig, ref_path
from .voices import DEFAULT_NAME, NO_REFERENCE, lookup, suggestions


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
    ap.add_argument("--voice", default=DEFAULT_NAME,
                    help="who reads: a bundled name from --list-voices; 'none' for a "
                         "random voice per sentence")
    ap.add_argument("--list-voices", action="store_true",
                    help="print the bundled voices and exit")
    ap.add_argument("--ref-audio", default=None,
                    help="override the voice's reference with this WAV ('' for none); "
                         "a sibling .txt is used as its transcript (Drama 3 requires one)")
    ap.add_argument("--ref-seconds", type=float, default=None,
                    help="use only the first N seconds of the reference (faster start)")
    ap.add_argument("--ref-text", default=None,
                    help="exact transcript of the reference (default: the reference's "
                         "sibling .txt, else the voice's own)")
    ap.add_argument("--max-tokens", type=int, default=d.max_tokens,
                    help="audio frame cap per generation chunk")
    ap.add_argument("--api-key", default=os.environ.get("TTS_API_KEY"),
                    help="Bearer token (default: $TTS_API_KEY)")
    ap.add_argument("--sample-rate", type=int, default=d.sample_rate,
                    help="PCM rate assumed when the server does not report one")


def tts_config(a: argparse.Namespace) -> TTSConfig:
    cfg = TTSConfig(url=a.url, model=a.model, voice=a.voice, max_tokens=a.max_tokens,
                    api_key=a.api_key or None, sample_rate=a.sample_rate,
                    ref_seconds=a.ref_seconds)
    if a.ref_audio is not None:
        # An explicit --ref-audio wins over the named voice's reference.
        ref = Path(a.ref_audio).expanduser()
        if ref.is_file():
            cfg.ref_audio = ref_path(ref, a.ref_seconds)
            # Drama 3 needs the reference's transcript; a sibling .txt provides it.
            if a.ref_text is None:
                transcript = ref.with_suffix(".txt")
                cfg.ref_text = transcript.read_text().strip() if transcript.is_file() else None
            else:
                cfg.ref_text = a.ref_text or None
            cfg.voice = "custom"
        else:
            cfg.ref_audio = a.ref_audio or None
            cfg.ref_text = a.ref_text or None
            cfg.voice = "none" if not cfg.ref_audio else "custom"
        return cfg
    if a.voice.lower() in NO_REFERENCE:
        cfg.voice = "none"
        return cfg  # no reference: the model invents a voice per sentence
    voice = lookup(a.voice)
    if voice is None:
        near = suggestions(a.voice)
        hint = f" (did you mean {' or '.join(near)}?)" if near else ""
        raise SystemExit(f"unknown voice {a.voice!r}{hint}; see --list-voices")
    cfg.ref_audio = ref_path(voice.ref_audio, a.ref_seconds)
    cfg.ref_text = a.ref_text or voice.ref_text
    cfg.voice = voice.name
    return cfg