"""`say` — read text aloud through the streaming TTS pipeline and block until done."""

from __future__ import annotations

import argparse
import sys
import threading

from .cli import add_tts_args, load_dotenv, tts_config
from .engine import Clip, Player, Synthesizer


def main() -> None:
    load_dotenv()
    ap = argparse.ArgumentParser(
        prog="say",
        description="Read text aloud through the streaming TTS server; blocks until playback finishes.",
    )
    ap.add_argument("text", nargs="*", help="text to read (default: stdin)")
    add_tts_args(ap)
    ap.add_argument("--speed", type=float, default=1.0,
                    help="playback speed, 0.25-4x, pitch preserved (default: 1.0)")
    a = ap.parse_args()

    text = " ".join(a.text) if a.text else ("" if sys.stdin.isatty() else sys.stdin.read())
    clip = Clip.from_text(text)
    if clip.done:  # no sentences
        ap.error("no text to read")
    cfg = tts_config(a)

    finished = threading.Event()
    interrupted = False
    syn = Synthesizer(cfg, lambda: None if clip.done else clip, lambda: None)
    syn.start()
    player = Player(lambda _clip: finished.set())
    player.load(clip)
    player.set_speed(a.speed)
    try:
        finished.wait()
    except KeyboardInterrupt:
        interrupted = True
    finally:
        player.close()

    if interrupted:
        sys.exit(130)
    if syn.failures or syn.error:
        print(f"say: {syn.error or 'synthesis failed'}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()