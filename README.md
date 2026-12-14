# read-clipboard

TUI that watches the macOS clipboard and reads new copies aloud through a streaming TTS server.
There is also a `say` command for reading arbitrary text from the command line.

```sh
# one-time: start the local Drama 3 server (see ../fishdrama3/README.md)
cd ../fishdrama3 && .venv/bin/python -m mlx_audio.server --host 127.0.0.1 --port 8000

uv run read-clipboard                       # defaults to the local mlx-audio server
uv run read-clipboard --voice p284          # read as a bundled VCTK speaker (see Voices)
uv run read-clipboard --url http://host:port/v1/audio/speech --model other-model
uv run read-clipboard --ref-audio my-voice.wav --ref-text "..."   # clone a different voice
uv run read-clipboard --ref-seconds 6           # trim the reference: faster start
```

The first request after a server start is slow: the ~22 GB model loads into memory once,
then stays warm. `TTS_API_KEY` in `.env` (or `--api-key`) adds a Bearer token for servers that want one.

Each sentence is its own request, read in the voice `--voice` names (see Voices below).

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

## Voices

`--voice NAME` picks who reads every sentence (default: `maya`); `--list-voices` shows the
roster — maya plus 109 VCTK speakers with gender, accent and region:

```sh
uv run say --voice p284 "Ah, so it's the Scottish one talking."
uv run read-clipboard --voice p225
```

Drama 3 clones a voice from a reference clip plus its exact transcript, and each bundled
voice ships both (WAVs under `voices/`, transcripts in `voices/vctk.json`). `--voice none`
(or `''`) turns the reference off — without one the model invents a new voice per sentence.
A custom `--ref-audio file.wav` overrides the named voice; a `.txt` beside it is used as
its transcript (`--ref-text` overrides). The model's time to first audio grows with the
reference length; `--ref-seconds N` trims any reference into a temp file for a quicker start.

Inside the TUI, `v` (or the 🗣 button) opens a filterable picker — type to narrow by name,
gender, accent or region, enter to choose. The new voice applies to every clip that has not
started synthesizing; clips already playing or prefetched keep the voice they started with.

VCTK references: CSTR VCTK Corpus (Yamagishi, Veaux & MacDonald, University of Edinburgh
CSTR, 2019, doi:10.7488/ds/2645), via the `sanchit-gandhi/vctk` Hugging Face dataset.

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
| Change voice mid-session | 🗣 button | `v` |

Text is split into sentences; each is streamed from the server (`stream: true`, `streaming_interval: 0.32`,
raw 44.1 kHz PCM, played at 44.1 kHz) and played as it arrives. Speed change is done locally with WSOLA time-stretching, so it applies instantly
and rewinding never re-requests audio. The current clip is synthesized first, and the next queued clip is prefetched.
