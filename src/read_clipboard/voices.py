"""Bundled voices: the default maya voice plus the VCTK speaker library."""

from __future__ import annotations

import difflib
import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

VOICES_DIR = Path(__file__).parent / "voices"
DEFAULT_VOICE = VOICES_DIR / "maya.wav"
DEFAULT_NAME = DEFAULT_VOICE.stem
_MANIFEST = VOICES_DIR / "vctk.json"
_VCTK_DIR = VOICES_DIR / "vctk"

# --voice values that mean "clone nobody": the model picks a voice per sentence.
NO_REFERENCE = frozenset({"", "none", "random"})


@dataclass(frozen=True)
class Voice:
    name: str                # "maya", "none", or a VCTK speaker id like "p284"
    ref_audio: Path | None   # WAV to clone from; None = clone nobody
    ref_text: str | None     # its exact transcript; Drama 3 requires one
    summary: str             # one line for --list-voices


# The "clone nobody" choice: the model invents a voice per sentence.
NONE_VOICE = Voice("none", None, None, "random voice per sentence")


@lru_cache(maxsize=1)
def _vctk_speakers() -> dict[str, dict]:
    return json.loads(_MANIFEST.read_text())["speakers"]


def _summary(entry: dict) -> str:
    gender = {"M": "male", "F": "female"}.get(entry["gender"], entry["gender"])
    return f"{gender}, {entry['accent']} accent ({entry['region']})"


def default_voice() -> Voice:
    return Voice(DEFAULT_NAME, DEFAULT_VOICE,
                 DEFAULT_VOICE.with_suffix(".txt").read_text().strip(),
                 "bundled default")


def _vctk_voice(name: str, entry: dict) -> Voice:
    return Voice(name, _VCTK_DIR / f"{name}.wav", entry["text"], _summary(entry))


def lookup(name: str) -> Voice | None:
    """Resolve a --voice name (case-insensitive); None if unknown."""
    name = name.lower()
    if name == DEFAULT_NAME:
        return default_voice()
    entry = _vctk_speakers().get(name)
    if entry is None or not (_VCTK_DIR / f"{name}.wav").is_file():
        return None
    return _vctk_voice(name, entry)


def all_voices() -> list[Voice]:
    """Every selectable voice: the default, then "none", then the VCTK roster."""
    out = [default_voice(), NONE_VOICE]
    for name, entry in _vctk_speakers().items():
        if (_VCTK_DIR / f"{name}.wav").is_file():
            out.append(_vctk_voice(name, entry))
    return out


def suggestions(name: str) -> list[str]:
    """Close bundled-voice names for an unknown --voice value."""
    return difflib.get_close_matches(name, [DEFAULT_NAME, *_vctk_speakers()], n=3, cutoff=0.6)


def listing() -> str:
    lines = [f"{DEFAULT_NAME:<6} {default_voice().summary}"]
    lines += [f"{name:<6} {_summary(entry)}" for name, entry in _vctk_speakers().items()]
    lines.append("")
    lines.append(f"{len(_vctk_speakers())} VCTK speakers + {DEFAULT_NAME}. "
                 "Use --voice NAME; --voice none for a random voice per sentence.")
    return "\n".join(lines)