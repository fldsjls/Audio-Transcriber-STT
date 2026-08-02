<div align="center">

# 🎙️ Audio Transcriber STT

**Turn any audio, video or YouTube link into a clean transcript, structured AI notes and a chat you can ask — all on your own machine.**

Local **Whisper** does the listening on your GPU. Your installed agent CLIs (**claude · codex · opencode**) do the reasoning. The app orchestrates the whole pipeline behind a modern desktop UI.

Same codebase on **Windows (CUDA)** and **macOS (Metal)** — the STT engine is picked automatically for the machine you're on.

[![Python](https://img.shields.io/badge/python-3.11+-1F2228?style=flat-square&logo=python&logoColor=B3DED2)](https://python.org)
[![faster-whisper](https://img.shields.io/badge/STT-faster--whisper-1F2228?style=flat-square&labelColor=1F2228&color=375A56)](https://github.com/SYSTRAN/faster-whisper)
[![whisper.cpp](https://img.shields.io/badge/STT-whisper.cpp-1F2228?style=flat-square&labelColor=1F2228&color=375A56)](https://github.com/ggerganov/whisper.cpp)
[![CUDA](https://img.shields.io/badge/GPU-CUDA_12-1F2228?style=flat-square&logo=nvidia&logoColor=B3DED2)](https://developer.nvidia.com/cuda-toolkit)
[![Metal](https://img.shields.io/badge/GPU-Metal-1F2228?style=flat-square&logo=apple&logoColor=B3DED2)](https://developer.apple.com/metal/)
[![CustomTkinter](https://img.shields.io/badge/UI-CustomTkinter-1F2228?style=flat-square&labelColor=1F2228&color=375A56)](https://github.com/TomSchimansky/CustomTkinter)
[![Local first](https://img.shields.io/badge/local--first-no_API_keys-1F2228?style=flat-square&labelColor=1F2228&color=B3DED2)](#-how-it-works)
[![License](https://img.shields.io/badge/license-MIT-1F2228?style=flat-square&labelColor=1F2228&color=375A56)](LICENSE)

<br/>

<table>
<tr>
<td align="center"><strong>3 input modes</strong><br/><sub>audio · video · URL</sub></td>
<td align="center"><strong>1000+ sites</strong><br/><sub>via yt-dlp</sub></td>
<td align="center"><strong>3 summary levels</strong><br/><sub>brief · detailed · full notes</sub></td>
<td align="center"><strong>3 agent CLIs</strong><br/><sub>claude · codex · opencode</sub></td>
<td align="center"><strong>5 exports</strong><br/><sub>txt · srt · vtt · md · pdf</sub></td>
</tr>
</table>

</div>

---

<p align="center">
  <img src="demo/transcript-timestamps.png" alt="Transcript with clickable timestamps and in-place search" width="820"/>
</p>
<p align="center"><sub>Live transcript with clickable <code>[mm:ss]</code> timestamps and highlight search — click a timestamp to jump straight to that moment in the video</sub></p>

---

## What it does

A local-first desktop app that takes **raw audio, a video file, or a URL** and turns it into a transcript — then, optionally, into structured notes you can search, export and **ask questions about**.

| | Feature | Details |
|---|---------|---------|
| **Input** | Audio · Video · URL | mp3/wav/m4a/flac…, mp4/mkv/mov…, and **YouTube + 1000+ sites** via `yt-dlp` |
| **STT** | Whisper on your **GPU** | **CUDA** via `faster-whisper` on Windows/Linux · **Metal** via `whisper.cpp` on macOS · model selector, **auto CPU fallback** |
| **Smart preview** | Only shows real info | Pulls **cover art** from local files (mp3 tags / a video frame), shows a **skeleton** while loading, and adapts to a compact card when there's nothing to show |
| **AI notes** | Map-reduce + Chain-of-Density | Long talks are chunked and summarized without losing named entities, figures or steps — **brief / detailed / full study-notes** |
| **Rendered Markdown** | In-app viewer | Headings, **bold**, bullets and lists rendered live — not raw `#` and `**` |
| **Timestamps → see the moment** | Click `[mm:ss]` | **Video** → frame at that exact second · **URL** → browser at `&t=` · **audio** → system player |
| **Translation** | Any target language | **→ English** rides Whisper's own `translate` task (free, same pass, exact timestamps). **→ anything else** goes through your agent CLI, line-aligned so subtitle timings survive |
| **Video package** | Edit video with an agent | Word-level timings, real silence detection, and contact sheets of frames — so an agent can cut a video it never watched |
| **Search** | Inside transcript / notes | Highlight, match counter, ▲▼ navigation |
| **Ask the video** | Chat / Q&A tab | Ask *"what tools did they mention?"* — answered by your agent CLI, **citing `[mm:ss]`** |
| **History** | Persistent, local | Every job auto-saved (transcript + notes + metadata + thumbnail); collapsible sidebar to reopen or delete |
| **Export** | Share anywhere | `.txt`, `.srt`/`.vtt` (timestamped subtitles), `.md`, and a **formatted `.pdf`** |

## 🧠 How it works

The interesting part isn't a single model call — it's the **system around it**:

```
 audio / video / URL
        │
        ▼
 ┌──────────────┐   yt-dlp (URL)  ·  PyAV decode (local, no ffmpeg needed)
 │  ingestion   │───────────────────────────────────────────────►
 └──────────────┘
        │  16 kHz mono stream
        ▼
 ┌──────────────┐   Windows/Linux: faster-whisper · CUDA float16   →  segments + timestamps
 │  perception  │   macOS:         whisper.cpp   · Metal
 └──────────────┘   auto-fallback to CPU
        │  transcript (segments)
        ▼
 ┌──────────────┐   chunk → MAP (high-recall extraction) → REDUCE (organize, no compression)
 │  reasoning   │   executed headless by claude / codex / opencode  ·  same engine powers Q&A
 └──────────────┘
        │
        ▼
   notes · Q&A · exports · searchable history
```

- **Perception is local.** Whisper runs on your GPU — private, offline, no API keys, no upload.
- **Reasoning is pluggable.** Summaries and Q&A are prompts run **headless** through whichever agent CLI you already have (`claude -p`, `codex exec`, `opencode run`). The LLM is *one component*, not the whole app.
- **The app is the orchestrator.** Threaded pipeline with a thread-safe UI queue, coalesced streaming (no scroll lag on 1.5 h transcripts), CUDA DLL pre-loading on Windows, and a file-based history store.
- **The engine is swappable.** `core/transcriber.py` is a thin façade over two interchangeable backends with the same contract (`load` / `transcribe` + segment & progress callbacks). CTranslate2 has no Metal backend, so macOS swaps the engine rather than the app — live streaming, progress and cancellation behave identically on both.

## Showcase

<table>
<tr>
<td width="50%"><img src="demo/history-preview.png" alt="History sidebar and smart preview with a frame pulled from the video" width="100%"/><p align="center"><sub>Collapsible history + smart preview (frame pulled from the video file)</sub></p></td>
<td width="50%"><img src="demo/summary-render.png" alt="AI notes rendered as Markdown inside the app" width="100%"/><p align="center"><sub>Detailed AI notes rendered as Markdown, in-app</sub></p></td>
</tr>
<tr>
<td width="50%"><img src="demo/chat-qa.png" alt="Chat / Q&A over the transcript, citing timestamps" width="100%"/><p align="center"><sub>Ask the video — answers cite <code>[mm:ss]</code></sub></p></td>
<td width="50%"><img src="demo/url-preview.png" alt="YouTube preview with title, author, thumbnail and description" width="100%"/><p align="center"><sub>URL preview: title · author · duration · thumbnail</sub></p></td>
</tr>
</table>

## Requirements

- **Python 3.11–3.13** (3.12 recommended on macOS — some wheels don't cover 3.14 yet).
- A GPU helps a lot but isn't required: **NVIDIA/CUDA** on Windows & Linux, **Apple Silicon/Metal** on macOS, CPU fallback everywhere.
- No ffmpeg install needed: audio/video decodes through **PyAV**.
- For AI notes / Q&A: at least one agent CLI installed and signed in — [`claude`](https://www.anthropic.com/claude-code), `codex`, or `opencode`.

## Installation

Same repo, same command on both platforms — `requirements.txt` uses environment markers, so each machine installs only the engine it can actually use.

```bash
git clone https://github.com/Mats2208/Audio-Transcriber-STT
cd Audio-Transcriber-STT
pip install -r requirements.txt
```

<details>
<summary><b>Windows / Linux — CUDA</b></summary>

Installs `faster-whisper` (CTranslate2). The `nvidia-cublas-cu12`, `nvidia-cudnn-cu12` and `nvidia-cuda-runtime-cu12` wheels ship the CUDA DLLs; the app **registers and pre-loads them automatically** at startup, so there's nothing to add to `PATH`. If CUDA fails for any reason, it falls back to CPU (int8).
</details>

<details>
<summary><b>macOS — Metal</b></summary>

Installs `pywhispercpp` (whisper.cpp/GGML) instead. CTranslate2 has no Metal backend, so on Apple Silicon the GPU is only reachable through whisper.cpp — same interface, same live-streaming UI.

CustomTkinter needs Tk, which Homebrew ships separately from the interpreter:

```bash
brew install python@3.12 python-tk@3.12
python3.12 -m venv .venv
.venv/bin/pip install -r requirements.txt
./run.sh
```

The Silero VAD model (~900 KB) downloads on first use into `models/`.
</details>

> The first time you use a model it downloads into `models/` (`large-v3-turbo` ≈ 1.5 GB, `large-v3` ≈ 3 GB). After that it's instant. `models/`, `output/` and `history/` are gitignored, so each machine keeps its own.

### Measured throughput

`large-v3-turbo`, Spanish audio, VAD on, warm model:

| Machine | Backend | Device | Speed |
|---|---|---|---|
| MacBook Pro M4 Pro (24 GB) | whisper.cpp | Metal | **~29× realtime** |
| Any | faster-whisper | CPU int8 | ~1–3× realtime |

## Usage

```bash
python app.py      # or: run.bat (Windows) · ./run.sh (macOS/Linux)
```

1. Pick a mode — **Audio / Video / URL**. For a URL, paste it and hit **Cargar**; for a file, **Examinar**.
2. Choose the **model**, **language** (Auto detects), **device**, and the **summary engine + detail level**.
3. Hit **Transcribir** or **Transcribir + Resumir**.
4. Read the **Transcripción / Resumen / Preguntar** tabs — click any `[mm:ss]`, search, ask questions, and **export**.

## Project structure

```
Audio-Transcriber-STT/
├── app.py                  # main window + orchestration (thread-safe UI queue)
├── core/
│   ├── transcriber.py      # STT façade: picks the backend for the platform
│   ├── stt_faster_whisper.py # backend: CTranslate2 (CUDA/CPU) + CUDA DLL preload
│   ├── stt_whispercpp.py   # backend: whisper.cpp/GGML (Metal/CPU) + Silero VAD
│   ├── audio_pcm.py        # PyAV → 16 kHz mono float32 (no ffmpeg required)
│   ├── summarizer.py       # chunking + map-reduce + Chain-of-Density prompts + agent CLIs
│   ├── translator.py       # line-aligned translation via agent CLI (keeps timestamps)
│   ├── video_index.py      # video package: word index, silences, contact sheets
│   ├── video_render.py     # applies a keep-ranges JSON with ffmpeg
│   ├── downloader.py       # yt-dlp: metadata/preview + best-audio download
│   ├── media_meta.py       # local cover art (mutagen) + video frame extraction (PyAV)
│   ├── history.py          # file-based persistence of past jobs
│   └── exporters.py        # txt / srt / vtt / md / pdf (reportlab)
└── ui/
    ├── theme.py            # dark-slate + green design system
    ├── widgets.py          # adaptive PreviewCard
    ├── skeleton.py         # shimmer loading placeholder
    ├── mdview.py           # Markdown → Tkinter renderer
    ├── transcript_view.py  # clickable timestamps + search controller
    └── history_panel.py    # collapsible history sidebar
```

## Translation

Pick a target under **Idioma de salida**. The app chooses the mechanism for you, because the two are not interchangeable:

| Target | Mechanism | Cost | Timestamps |
|---|---|---|---|
| English | Whisper's own `translate` task | free, same pass | exact |
| Any other language | Your agent CLI, batch by batch | one extra pass | preserved by line-alignment |

Whisper can **only** translate *into* English — that is a property of the model, not of this app. Everything else routes through the same agent CLI that writes the summaries, sending numbered lines and requiring the same count back, so a line that got cut mid-sentence stays cut and subtitle timings don't drift.

Two whisper.cpp behaviours the app handles for you, both of which fail *silently* if ignored:

> ⚠️ `large-v3-turbo` **cannot translate**. It is fine-tuned for transcription only, and asking it to translate returns mangled text without raising an error. The app detects this and offers to switch to `large-v3` before starting.

> ⚠️ **VAD suppresses the translate task.** With the Silero VAD active, whisper.cpp ignores `translate` and transcribes instead. The app turns VAD off for English translation and logs it — so that run has no silence trimming, which is the trade you want over getting the source language back.

## Video package — editing with an agent

**Paquete video** exports a folder that lets an agent edit a video *without watching it*:

```
manifest.json    source, duration, fps, resolution, language
words.json       [{i, t0, t1, w}]              every word with its in/out point
segments.json    [{i, t0, t1, text, w0, w1}]   sentences, indexed into words.json
cuts.json        [{t, gap, from, to, after_word}]  real silences = safe cut points
transcript.txt   plain text with [mm:ss]
frames/          contact sheets — grids of thumbnails with burned-in timecode
README.md        the contract, so the agent knows what it is reading
```

The design constraint is the image budget. A single frame costs ~1000 tokens, so a 10-minute video at 1 fps would be ~600k tokens just to look at. Instead the package ships **contact sheets** — 25 moments per image, sized to the actual frame count — and the agent pulls full frames only where it needs them:

```bash
python -m core.video_index frame <package> 123.4
```

Cut points come from **RMS silence detection on the audio**, not from gaps between word timings: whisper.cpp emits contiguous word spans, so there are no gaps there to find even when the speaker clearly paused.

The agent writes the edit as one primitive — the ranges to keep — and the app renders it:

```json
{"keep": [{"start": 0.0, "end": 12.4}, {"start": 15.2, "end": 30.0}]}
```

```bash
python -m core.video_render <package> edits.json out.mp4
```

Removing filler words, dropping silences, cutting a short, or reordering the talk all reduce to that list. Rendering re-encodes rather than stream-copying, because copying can only cut on keyframes and word-level editing needs frame accuracy. Requires `ffmpeg` (`brew install ffmpeg`).

### Batches

**Lote de videos** queues several clips at once — one package each, plus a `lote.json` index that groups them:

- **sessions** — same camera, same GPS location, recorded close in time. Clips from different sessions almost certainly don't belong in the same video.
- **retakes** — within a session, clips whose transcripts are nearly identical. Those are attempts at the same line; pick one.

Both come from metadata already in the files (creation time, `com.apple.quicktime.make/model`, GPS) plus transcript similarity — no extra model. An edit can then pull ranges from different clips, and the render normalises resolution, rotation and fps to the first range's format.

`skills/video-package/SKILL.md` teaches an agent the workflow — copy it to `~/.claude/skills/` to have it available wherever you open a package.

## Launching on macOS

```bash
./make_app.sh /Applications
```

Builds **Audio Transcriber.app** — a small bundle that points at this checkout rather than copying it, so pulling the repo updates the app. It adds Homebrew to the `PATH` (a Finder-launched app doesn't inherit it, and without it `ffmpeg` and the agent CLIs go missing) and logs to `output/app.log`. Being unsigned, the first launch may need right-click → Open.

## Roadmap

- 🔊 Embedded audio player with real seek (jump-and-play from a timestamp)
- 🗣️ Speaker diarization ("who said what")
- 📄 Transcript export to PDF/DOCX
- 🗂️ Batch queue for multiple files · auto-chapters

---

<div align="center">

Built by **Mateo Soto** — I build tools where the **LLM is one part of a bigger system**.

<a href="https://matsoto.dev"><img src="https://img.shields.io/badge/Portfolio-1F2228?style=for-the-badge&logo=vercel&logoColor=B3DED2" /></a>
<a href="https://www.linkedin.com/in/mateo-andres-soto-gareca-85301b323"><img src="https://img.shields.io/badge/LinkedIn-1F2228?style=for-the-badge&logo=linkedin&logoColor=B3DED2" /></a>
<a href="https://github.com/Mats2208"><img src="https://img.shields.io/badge/GitHub-1F2228?style=for-the-badge&logo=github&logoColor=B3DED2" /></a>
<a href="mailto:mateoandres2208@gmail.com"><img src="https://img.shields.io/badge/Email-1F2228?style=for-the-badge&logo=gmail&logoColor=B3DED2" /></a>

<sub>MIT licensed · transcription runs locally — your audio never leaves your machine.</sub>

</div>
