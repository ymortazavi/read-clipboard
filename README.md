# read-clipboard

TUI that watches the macOS clipboard and reads new copies aloud through a streaming TTS server.

```sh
uv run read-clipboard                       # defaults to the drama-3 server on 192.0.2.1:4300
uv run read-clipboard --ref-text "actual transcript of ltr_4446.wav"
uv run read-clipboard --ref-audio '' --ref-text ''   # plain default voice
```

## Controls (mouse works everywhere)

| Action | Mouse | Key |
|---|---|---|
| Play / pause (replays a finished clip) | ⏯ button | `space` |
| Seek ±5s | ⟲/⟳ buttons, scroll wheel on seek bar | `←` / `→` |
| Seek anywhere | click seek bar | |
| Jump to sentence | click the sentence | `,` / `.` |
| Speed (0.25–4x, pitch preserved) | − / + buttons, scroll on speed label, click label = 1x | `-` / `=`, `0` = 1x |
| Previous / next clip | ⏮/⏭ buttons, click history list | `p` / `n` |
| Read clipboard now | | `r` |
| Watch clipboard on/off | 👁 button | `w` |
| New copies interrupt vs queue | ⚡ button | `i` |

Text is split into sentences; each is streamed from the server (`stream: true, stream_format: "audio"`, raw 44.1 kHz PCM)
and played as it arrives. Speed change is done locally with WSOLA time-stretching, so it applies instantly
and rewinding never re-requests audio. The current clip is synthesized first, and the next queued clip is prefetched.
