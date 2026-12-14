"""Filterable voice picker modal for the TUI."""

from __future__ import annotations

from textual import on
from textual.binding import Binding
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import Input, Label, ListItem, ListView

from .voices import Voice, all_voices


class VoiceItem(ListItem):
    def __init__(self, voice: Voice):
        super().__init__(Label(f"{voice.name:<6} {voice.summary}"))
        self.voice = voice


class VoicePicker(ModalScreen[Voice | None]):
    """Pick a voice mid-session.

    Type to filter by name, gender, accent or region; arrows + enter (or a
    click) choose; escape cancels. Dismisses with the chosen Voice, or None.
    """

    CSS = """
    VoicePicker { align: center middle; }
    #picker { width: 62; height: 34; max-height: 90%;
              border: round $accent; padding: 0 2; background: $surface; }
    #picker > Label { text-style: bold; margin: 1 0; }
    #filter { margin-bottom: 1; }
    #voices { height: 1fr; }
    #voices > ListItem { padding: 0 1; }
    """

    BINDINGS = [
        Binding("up", "cursor(-1)", show=False),
        Binding("down", "cursor(1)", show=False),
        Binding("escape", "cancel", "Cancel", show=False),
    ]

    def __init__(self, current: str):
        super().__init__()
        self.current = current
        self.voices: list[Voice] = []

    def compose(self):
        with Vertical(id="picker"):
            yield Label("Voice — type to filter · enter picks · esc closes")
            yield Input(placeholder="name, accent, region…", id="filter")
            yield ListView(id="voices")

    def on_mount(self) -> None:
        self.voices = all_voices()
        self._refresh("")
        self.query_one("#filter", Input).focus()

    def _refresh(self, query: str) -> None:
        q = query.strip().lower()
        lv = self.query_one("#voices", ListView)
        lv.clear()
        for v in self.voices:
            if q and q not in v.name and q not in v.summary.lower():
                continue
            lv.append(VoiceItem(v))
        if lv.children:
            lv.index = next(
                (i for i, it in enumerate(lv.children)
                 if isinstance(it, VoiceItem) and it.voice.name == self.current),
                0,
            )
        else:
            lv.index = None

    @on(Input.Changed, "#filter")
    def _changed(self, event: Input.Changed) -> None:
        self._refresh(event.value)

    @on(Input.Submitted, "#filter")
    def _submitted(self, _event: Input.Submitted) -> None:
        self._pick()

    @on(ListView.Selected, "#voices")
    def _selected(self, event: ListView.Selected) -> None:
        if isinstance(event.item, VoiceItem):
            self.dismiss(event.item.voice)

    def action_cursor(self, delta: int) -> None:
        lv = self.query_one("#voices", ListView)
        if not lv.children:
            return
        step = lv.action_cursor_down if delta > 0 else lv.action_cursor_up
        for _ in range(abs(delta)):
            step()

    def _pick(self) -> None:
        item = self.query_one("#voices", ListView).highlighted_child
        if isinstance(item, VoiceItem):
            self.dismiss(item.voice)

    def action_cancel(self) -> None:
        self.dismiss(None)