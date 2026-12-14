# read-clipboard

TUI that watches the macOS clipboard and reads new copies aloud through a streaming TTS server.

```sh
echo 'TTS_API_KEY=sk-...' > .env           # Bearer token; .env is gitignored, env var overrides
uv run read-clipboard                       # defaults to the voxcpm2 streaming route on 192.0.2.1
uv run read-clipboard --url http://host:port/v1/audio/speech --model other-model
uv run read-clipboard --ref-audio my-voice.wav   # clone a different voice
uv run read-clipboard --ref-seconds 6           # trim the reference: faster start
```

Each sentence is its own request, and without reference audio the model invents a new voice every time.
So the bundled `voices/maya.wav` is sent as `ref_audio` with every request. The server's time to first audio
grows with the reference length (about 1.5s for the full 14s clip, about 0.5s for 6s); `--ref-seconds` trades
cloning material for a quicker start. `--ref-audio ''` turns the reference off.

The server is expected to stream raw 16-bit mono PCM. If it sends no `x-audio-sample-rate` header,
`--sample-rate` (default 48000) is assumed.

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

Text is split into sentences; each is streamed from the server (`stream: true, stream_format: "audio"`, raw 48 kHz PCM, played at 48 kHz)
and played as it arrives. Speed change is done locally with WSOLA time-stretching, so it applies instantly
and rewinding never re-requests audio. The current clip is synthesized first, and the next queued clip is prefetched.
