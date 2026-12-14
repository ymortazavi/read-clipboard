"""Textual TUI: watches the clipboard and reads it aloud via streaming TTS."""

from __future__ import annotations

import argparse
import os
import subprocess
import threading
from pathlib import Path

from rich.text import Text
from textual import on, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.events import Click, MouseScrollDown, MouseScrollUp
from textual.reactive import reactive
from textual.widgets import Button, Footer, Header, Label, ListItem, ListView, Static

from .engine import SAMPLE_RATE, Clip, Player, Synthesizer, DEFAULT_VOICE, TTSConfig, ref_path


def fmt(samples: float) -> str:
    s = int(samples / SAMPLE_RATE)
    return f"{s // 60}:{s % 60:02d}"


def read_clipboard() -> str:
    try:
        return subprocess.run(["pbpaste"], capture_output=True, timeout=2).stdout.decode("utf-8", "replace")
    except Exception:
        return ""


class SegmentView(Static):
    """One sentence of the current clip; click to jump there."""

    def __init__(self, index: int, text: str):
        super().__init__(text, classes="seg pending")
        self.index = index

    def on_click(self, event: Click) -> None:
        event.stop()
        self.app.seek_segment(self.index)


class SeekBar(Static):
    """Click anywhere to seek; scroll wheel nudges ±5s."""

    def update_bar(self, pos: float, length: int, done: bool) -> None:
        width = max(1, self.size.width)
        frac = pos / length if length else 0.0
        filled = int(frac * width)
        bar = Text()
        bar.append("━" * filled, style="bold magenta")
        bar.append("●" if filled < width else "", style="bold white")
        rest = width - filled - 1
        if rest > 0:
            bar.append("─" * rest, style="grey50" if done else "grey35")
        self.update(bar)

    def on_click(self, event: Click) -> None:
        event.stop()
        clip = self.app.player.clip or self.app.current_clip
        if clip is None or not clip.length:
            return
        frac = min(1.0, max(0.0, event.x / max(1, self.size.width)))
        self.app.seek_to(frac * clip.length)

    def on_mouse_scroll_up(self, event: MouseScrollUp) -> None:
        event.stop()
        self.app.action_seek(5)

    def on_mouse_scroll_down(self, event: MouseScrollDown) -> None:
        event.stop()
        self.app.action_seek(-5)


class FastButton(Button):
    """Button that registers every click, even rapid repeats."""

    async def _on_click(self, event: Click) -> None:
        event.stop()
        self.press()


class ClipItem(ListItem):
    def __init__(self, clip: Clip):
        super().__init__(Label(clip.title))
        self.clip = clip


class ReaderApp(App):
    TITLE = "Clipboard Reader"
    CSS = """
    #history { width: 34; border-right: solid $panel-lighten-2; }
    #history > ListItem { padding: 0 1; }
    #main { padding: 0 1; }
    #text { height: 1fr; padding: 1 2; }
    .seg { margin-bottom: 1; color: $text; }
    .seg.pending { color: $text-disabled; }
    .seg.current { background: $accent 30%; color: $text; text-style: bold; }
    .seg.error { color: $error; }
    .seg:hover { background: $boost; }
    #seek { height: 1; margin: 0 2; }
    #status { height: 1; margin: 0 2; color: $text-muted; }
    #controls { height: 3; align: center middle; }
    #controls Button { min-width: 6; margin: 0 1; }
    #speed { width: 10; content-align: center middle; height: 3; text-style: bold; }
    #empty { color: $text-muted; margin: 2 4; }
    """
    BINDINGS = [
        Binding("space", "toggle_pause", "Play/Pause"),
        Binding("left", "seek(-5)", "-5s"),
        Binding("right", "seek(5)", "+5s"),
        Binding("shift+left", "seek_sentence(-1)", "Prev sentence", show=False),
        Binding("shift+right", "seek_sentence(1)", "Next sentence", show=False),
        Binding("comma", "seek_sentence(-1)", "Prev sent."),
        Binding("full_stop", "seek_sentence(1)", "Next sent."),
        Binding("minus", "speed(-0.1)", "Slower"),
        Binding("equals_sign,plus", "speed(0.1)", "Faster"),
        Binding("0", "speed_reset", "1x", show=False),
        Binding("p", "clip(-1)", "Prev clip"),
        Binding("n", "clip(1)", "Next clip"),
        Binding("r", "read_now", "Read clipboard"),
        Binding("w", "toggle_watch", "Watch on/off"),
        Binding("i", "toggle_interrupt", "Interrupt/Queue"),
        Binding("q", "quit", "Quit"),
    ]

    watching = reactive(True)
    interrupt = reactive(True)

    def __init__(self, cfg: TTSConfig):
        super().__init__()
        self.cfg = cfg
        self.clips: list[Clip] = []
        self.current_clip: Clip | None = None
        self.last_clip_text = read_clipboard()  # ignore whatever was already copied
        self._shown_clip: Clip | None = None
        self._shown_seg = -2
        self.clip_lock = threading.Lock()

    # ------------------------------------------------------------------ layout
    def compose(self) -> ComposeResult:
        yield Header()
        with Horizontal():
            yield ListView(id="history")
            with Vertical(id="main"):
                yield VerticalScroll(
                    Static("Copy some text… (or press r to read the clipboard now)", id="empty"),
                    id="text",
                )
                yield SeekBar(id="seek")
                yield Static(id="status")
                with Horizontal(id="controls"):
                    yield FastButton("⏮", id="prev_clip", tooltip="Previous clip (p)")
                    yield FastButton("⟲ 5s", id="back", tooltip="Back 5s (←)")
                    yield FastButton("⏯", id="play", variant="primary", tooltip="Play/Pause (space)")
                    yield FastButton("5s ⟳", id="fwd", tooltip="Forward 5s (→)")
                    yield FastButton("⏭", id="next_clip", tooltip="Next clip (n)")
                    yield FastButton("−", id="slower", tooltip="Slower (-)")
                    yield Static("1.00x", id="speed")
                    yield FastButton("+", id="faster", tooltip="Faster (+)")
                    yield FastButton("👁 Watch", id="watch", tooltip="Toggle clipboard watching (w)")
                    yield FastButton("⚡ Interrupt", id="interrupt", tooltip="New copies: play now vs queue (i)")
        yield Footer()

    def on_mount(self) -> None:
        self.player = Player(on_finish=lambda c: self.call_from_thread(self._on_finish, c))
        self.synth = Synthesizer(self.cfg, self._pick_clip, lambda: None)
        self.synth.start()
        self.set_interval(0.7, self._poll_clipboard)
        self.set_interval(0.1, self._refresh_ui)
        self._sync_toggle_buttons()

    def on_unmount(self) -> None:
        self.synth.stop = True
        self.player.close()

    # ------------------------------------------------------------------ clips
    def _pick_clip(self) -> Clip | None:
        """Synth priority: current clip, then the one after it (prefetch)."""
        with self.clip_lock:
            cur = self.current_clip
            if cur is not None and not cur.done:
                return cur
            if cur in self.clips:
                i = self.clips.index(cur)
                for c in self.clips[i + 1 : i + 2]:
                    if not c.done:
                        return c
        return None

    def add_clip(self, text: str) -> None:
        clip = Clip.from_text(text)
        if not clip.segments:
            return
        with self.clip_lock:
            self.clips.append(clip)
        history = self.query_one("#history", ListView)
        history.append(ClipItem(clip))
        if self.interrupt or self.player.clip is None:
            self.play_clip(clip)
        self.synth.wake.set()

    def play_clip(self, clip: Clip) -> None:
        with self.clip_lock:
            self.current_clip = clip
        self.player.load(clip)
        self.player.paused = False
        self.synth.wake.set()
        history = self.query_one("#history", ListView)
        for i, item in enumerate(history.children):
            if isinstance(item, ClipItem) and item.clip is clip:
                history.index = i
                break

    def _on_finish(self, clip: Clip) -> None:
        if clip is not self.current_clip:
            return
        i = self.clips.index(clip)
        if i + 1 < len(self.clips):
            self.play_clip(self.clips[i + 1])

    # ------------------------------------------------------------------ clipboard
    @work(thread=True, exclusive=True, group="clip")
    def _poll_clipboard(self) -> None:
        if not self.watching:
            return
        text = read_clipboard()
        if text and text != self.last_clip_text:
            self.last_clip_text = text
            if text.strip():
                self.call_from_thread(self.add_clip, text)

    @work(thread=True, group="clip")
    def action_read_now(self) -> None:
        text = read_clipboard()
        self.last_clip_text = text
        if text.strip():
            self.call_from_thread(self.add_clip, text)

    # ------------------------------------------------------------------ actions
    def action_toggle_pause(self) -> None:
        if self.player.clip is None and self.current_clip is not None:
            self.player.load(self.current_clip)  # replay finished clip
            self.player.paused = False
            return
        self.player.paused = not self.player.paused

    def action_seek(self, seconds: float) -> None:
        if self.player.clip is None and self.current_clip is not None:
            self.player.load(self.current_clip, self.current_clip.length)
            self.player.paused = False
        self.player.seek_rel(seconds)

    def seek_to(self, pos: float) -> None:
        if self.player.clip is None and self.current_clip is not None:
            self.player.load(self.current_clip)
            self.player.paused = False
        self.player.seek(pos)

    def seek_segment(self, index: int) -> None:
        clip = self.current_clip
        if clip is None:
            return
        seg = clip.segments[index]
        if seg.start is None:
            self.notify("Not synthesized yet", timeout=1.5)
            return
        self.seek_to(seg.start)

    def action_seek_sentence(self, delta: int) -> None:
        clip = self.current_clip
        if clip is None:
            return
        i = clip.segment_at(int(self.player.pos)) if self.player.clip else len(clip.segments)
        if delta < 0 and i >= 0:
            seg = clip.segments[i]
            # within first 1.5s of a sentence -> go to previous one
            if seg.start is not None and self.player.pos - seg.start > 1.5 * SAMPLE_RATE:
                delta = 0
        j = max(0, min(len(clip.segments) - 1, i + delta))
        self.seek_segment(j)

    def action_speed(self, delta: float) -> None:
        self.player.set_speed(self.player.speed + delta)

    def action_speed_reset(self) -> None:
        self.player.set_speed(1.0)

    def action_clip(self, delta: int) -> None:
        if not self.clips:
            return
        i = self.clips.index(self.current_clip) if self.current_clip in self.clips else 0
        j = max(0, min(len(self.clips) - 1, i + delta))
        self.play_clip(self.clips[j])

    def action_toggle_watch(self) -> None:
        self.watching = not self.watching
        if self.watching:
            self.last_clip_text = read_clipboard()
        self._sync_toggle_buttons()

    def action_toggle_interrupt(self) -> None:
        self.interrupt = not self.interrupt
        self._sync_toggle_buttons()

    def _sync_toggle_buttons(self) -> None:
        w = self.query_one("#watch", Button)
        w.label = "👁 Watching" if self.watching else "👁 Paused"
        w.variant = "success" if self.watching else "default"
        it = self.query_one("#interrupt", Button)
        it.label = "⚡ Interrupt" if self.interrupt else "☰ Queue"
        it.variant = "warning" if self.interrupt else "default"

    @on(Button.Pressed)
    def _button(self, event: Button.Pressed) -> None:
        {
            "prev_clip": lambda: self.action_clip(-1),
            "back": lambda: self.action_seek(-5),
            "play": self.action_toggle_pause,
            "fwd": lambda: self.action_seek(5),
            "next_clip": lambda: self.action_clip(1),
            "slower": lambda: self.action_speed(-0.1),
            "faster": lambda: self.action_speed(0.1),
            "watch": self.action_toggle_watch,
            "interrupt": self.action_toggle_interrupt,
        }[event.button.id]()

    @on(ListView.Selected, "#history")
    def _history_selected(self, event: ListView.Selected) -> None:
        if isinstance(event.item, ClipItem) and event.item.clip is not self.current_clip:
            self.play_clip(event.item.clip)

    def on_click(self, event: Click) -> None:
        if event.widget is not None and event.widget.id == "speed":
            self.action_speed_reset()

    def on_mouse_scroll_up(self, event: MouseScrollUp) -> None:
        if event.widget is not None and event.widget.id == "speed":
            self.action_speed(0.1)

    def on_mouse_scroll_down(self, event: MouseScrollDown) -> None:
        if event.widget is not None and event.widget.id == "speed":
            self.action_speed(-0.1)

    # ------------------------------------------------------------------ refresh
    def _refresh_ui(self) -> None:
        clip = self.current_clip
        text = self.query_one("#text", VerticalScroll)
        if clip is not self._shown_clip:
            self._shown_clip = clip
            self._shown_seg = -2
            text.remove_children()
            if clip is not None:
                text.mount_all([SegmentView(i, s.text) for i, s in enumerate(clip.segments)])

        p = self.player
        playing_this = p.clip is clip and clip is not None
        pos = p.pos if playing_this else (clip.length if clip else 0)
        cur_seg = clip.segment_at(int(pos)) if (clip and playing_this) else -1

        if clip is not None:
            views = list(text.query(SegmentView))
            for v, s in zip(views, clip.segments):
                v.set_class(s.end is None and s.start is None, "pending")
                v.set_class(s.error is not None, "error")
                v.set_class(v.index == cur_seg, "current")
            if cur_seg != self._shown_seg and 0 <= cur_seg < len(views):
                text.scroll_to_center(views[cur_seg], animate=True)
            self._shown_seg = cur_seg

        length = clip.length if clip else 0
        self.query_one("#seek", SeekBar).update_bar(pos, length, bool(clip and clip.done))

        if clip is None:
            state = "Idle"
        elif not playing_this:
            state = "Finished"
        elif p.paused:
            state = "⏸ Paused"
        elif p.buffering:
            state = "⏳ Buffering"
        else:
            state = "▶ Playing"
        total = fmt(length) + ("" if (clip and clip.done) else "+")
        segs = f"sentence {cur_seg + 1}/{len(clip.segments)}" if clip and cur_seg >= 0 else ""
        err = f"  [red]{self.synth.error}[/]" if self.synth.error else ""
        self.query_one("#status", Static).update(
            f"{state}   {fmt(pos)} / {total}   {segs}{err}"
        )
        self.query_one("#speed", Static).update(f"{p.speed:.2f}x")
        self.query_one("#play", Button).label = "▶" if (p.paused or not playing_this) else "⏸"


def _load_dotenv() -> None:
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


def main() -> None:
    _load_dotenv()
    d = TTSConfig()
    ap = argparse.ArgumentParser(description="Read the clipboard aloud via a streaming TTS server.")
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
    a = ap.parse_args()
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
    ReaderApp(cfg).run(mouse=True)
