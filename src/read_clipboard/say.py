"""`say` — read text aloud through the streaming TTS pipeline and block until done."""

from __future__ import annotations

import argparse
import sys
import threading
import time
from pathlib import Path

from .cli import add_tts_args, load_dotenv, tts_config
from .engine import SAMPLE_RATE, Clip, Player, Synthesizer, TTSConfig
from .voices import listing


def _synthesize(clip: Clip, cfg: TTSConfig) -> Synthesizer:
    syn = Synthesizer(cfg, lambda: None if clip.done else clip, lambda: None)
    syn.start()
    return syn


def _wait_for_synthesis(clip: Clip, syn: Synthesizer) -> None:
    """Block until every segment is synthesized, then stop the worker."""
    while not clip.done and syn.is_alive():
        time.sleep(0.05)
    syn.stop = True
    syn.wake.set()
    syn.join()
    if not clip.done:
        raise RuntimeError("synthesis thread died")


def _fail(syn: Synthesizer) -> None:
    print(f"say: {syn.error or 'synthesis failed'}", file=sys.stderr)
    sys.exit(1)


def _to_file(clip: Clip, cfg: TTSConfig, out: Path) -> None:
    syn = _synthesize(clip, cfg)
    try:
        _wait_for_synthesis(clip, syn)
    except KeyboardInterrupt:
        sys.exit(130)
    except RuntimeError as e:
        print(f"say: {e}", file=sys.stderr)
        sys.exit(1)
    if syn.failures or syn.error:
        _fail(syn)
    try:
        clip.write_wav(out)
    except OSError as e:
        print(f"say: cannot write {out}: {e}", file=sys.stderr)
        sys.exit(1)
    print(f"say: wrote {out} ({clip.length / SAMPLE_RATE:.1f}s)", file=sys.stderr)


def main() -> None:
    load_dotenv()
    ap = argparse.ArgumentParser(
        prog="say",
        description="Read text aloud through the streaming TTS server; blocks until playback finishes.",
    )
    ap.add_argument("text", nargs="*", help="text to read (default: stdin)")
    add_tts_args(ap)
    ap.add_argument("--speed", type=float, default=None,
                    help="playback speed, 0.25-4x, pitch preserved (default: 1.0)")
    ap.add_argument("--output", metavar="FILE.WAV",
                    help="render to a WAV file instead of playing (native speed)")
    a = ap.parse_args()
    if a.list_voices:
        print(listing())
        return

    text = " ".join(a.text) if a.text else ("" if sys.stdin.isatty() else sys.stdin.read())
    clip = Clip.from_text(text)
    if clip.done:  # no sentences
        ap.error("no text to read")
    cfg = tts_config(a)

    if a.output:
        if a.speed is not None:
            ap.error("--speed applies to playback; --output renders the native-speed take")
        _to_file(clip, cfg, Path(a.output).expanduser())
        return

    finished = threading.Event()
    interrupted = False
    syn = _synthesize(clip, cfg)
    player = Player(lambda _clip: finished.set())
    player.load(clip)
    player.set_speed(a.speed if a.speed is not None else 1.0)
    try:
        finished.wait()
    except KeyboardInterrupt:
        interrupted = True
    finally:
        player.close()

    if interrupted:
        sys.exit(130)
    if syn.failures or syn.error:
        _fail(syn)


if __name__ == "__main__":
    main()