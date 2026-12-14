# read-clipboard

TUI that watches the macOS clipboard and reads new copies aloud through a streaming TTS server.
There is also a `say` command for reading arbitrary text from the command line.

```sh
# one-time: start the local Drama 3 server (see ../fishdrama3/README.md)
cd ../fishdrama3 && .venv/bin/python -m mlx_audio.server --host 127.0.0.1 --port 8000

uv run read-clipboard                       # defaults to the local mlx-audio server
uv run read-clipboard --url http://host:port/v1/audio/speech --model other-model
uv run read-clipboard --ref-audio my-voice.wav --ref-text "..."   # clone a different voice
uv run read-clipboard --ref-seconds 6           # trim the reference: faster start
```

The first request after a server start is slow: the ~22 GB model loads into memory once,
then stays warm. `TTS_API_KEY` in `.env` (or `--api-key`) adds a Bearer token for servers that want one.

Each sentence is its own request, and without reference audio the model invents a new voice every time.
So the bundled `voices/maya.wav` is sent as `ref_audio` with every request, and its transcript
(`voices/maya.txt`) as `ref_text` — Drama 3 requires the exact transcript next to a reference.
The rule generalizes: a `.txt` next to the `--ref-audio` WAV is used as its transcript
(`--ref-text` overrides, `--ref-text ''` sends none). The model's time to first audio grows
with the reference length; `--ref-seconds` trims it into a temp file for a quicker start.
`--ref-audio ''` turns the reference off.

The server is expected to stream raw 16-bit mono PCM (`response_format: "pcm"`).
Drama 3 outputs 44.1 kHz and sends no `x-audio-sample-rate` header, which is the
`--sample-rate` default; override it for servers that differ.

## `say` — the same voice from the command line

```sh
uv run say "Hello from the command line."   # blocks until playback finishes
pbpaste | uv run say                        # or pipe text in
uv run say --speed 1.5 --ref-seconds 6 "faster, shorter start"
uv run say --output take.wav "Render to a file instead of playing."
```

It shares every flag above (`--url`, `--model`, `--ref-audio`, …) with the TUI, plays at
`--speed` with pitch preserved, and exits non-zero if any sentence fails to synthesize.
`--output` renders the native-speed take to a 16-bit WAV and plays nothing (`--speed` is
playback-only). Inside the venv it shadows macOS's own `say`.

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

Text is split into sentences; each is streamed from the server (`stream: true`, `streaming_interval: 0.32`,
raw 44.1 kHz PCM, played at 44.1 kHz) and played as it arrives. Speed change is done locally with WSOLA time-stretching, so it applies instantly
and rewinding never re-requests audio. The current clip is synthesized first, and the next queued clip is prefetched.
