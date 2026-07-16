<div align="center">

# 🎙️ Audio Transcriber STT

**Turn any audio, video or YouTube link into a clean transcript, structured AI notes and a chat you can ask — all on your own machine.**

Local **Whisper** does the listening on your GPU. Your installed agent CLIs (**claude · codex · opencode**) do the reasoning. The app orchestrates the whole pipeline behind a modern desktop UI.

[![Python](https://img.shields.io/badge/python-3.11+-1F2228?style=flat-square&logo=python&logoColor=B3DED2)](https://python.org)
[![faster-whisper](https://img.shields.io/badge/STT-faster--whisper-1F2228?style=flat-square&labelColor=1F2228&color=375A56)](https://github.com/SYSTRAN/faster-whisper)
[![CUDA](https://img.shields.io/badge/GPU-CUDA_12-1F2228?style=flat-square&logo=nvidia&logoColor=B3DED2)](https://developer.nvidia.com/cuda-toolkit)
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
| **STT** | `faster-whisper` on your **GPU** | `large-v3` by default (best Spanish), model selector, **auto CPU fallback** |
| **Smart preview** | Only shows real info | Pulls **cover art** from local files (mp3 tags / a video frame), shows a **skeleton** while loading, and adapts to a compact card when there's nothing to show |
| **AI notes** | Map-reduce + Chain-of-Density | Long talks are chunked and summarized without losing named entities, figures or steps — **brief / detailed / full study-notes** |
| **Rendered Markdown** | In-app viewer | Headings, **bold**, bullets and lists rendered live — not raw `#` and `**` |
| **Timestamps → see the moment** | Click `[mm:ss]` | **Video** → frame at that exact second · **URL** → browser at `&t=` · **audio** → system player |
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
 ┌──────────────┐   faster-whisper · CUDA float16 (GPU)  →  segments + timestamps
 │  perception  │   auto-fallback to CPU int8
 └──────────────┘
        │  transcript (segments)
        ▼
 ┌──────────────┐   chunk → MAP (high-recall extraction) → REDUCE (organize, no compression)
 │  reasoning   │   executed headless by claude / codex / opencode  ·  same engine powers Q&A
 └──────────────┘
        │
        ▼
   notes · Q&A · exports · searchable history
```

- **Perception is local.** `faster-whisper` runs on your GPU — private, offline, no API keys, no upload.
- **Reasoning is pluggable.** Summaries and Q&A are prompts run **headless** through whichever agent CLI you already have (`claude -p`, `codex exec`, `opencode run`). The LLM is *one component*, not the whole app.
- **The app is the orchestrator.** Threaded pipeline with a thread-safe UI queue, coalesced streaming (no scroll lag on 1.5 h transcripts), CUDA DLL pre-loading on Windows, and a file-based history store.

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

- **Python 3.11** (Windows-first; the core logic is cross-platform).
- **NVIDIA GPU** recommended (CUDA) — runs on CPU otherwise, just slower.
- No ffmpeg install needed: transcription decodes through **PyAV** (bundled with `faster-whisper`).
- For AI notes / Q&A: at least one agent CLI installed and signed in — [`claude`](https://www.anthropic.com/claude-code), `codex`, or `opencode`.

## Installation

```bash
git clone https://github.com/Mats2208/Audio-Transcriber-STT
cd Audio-Transcriber-STT
pip install -r requirements.txt
```

> The first time you use a model it downloads from Hugging Face into `models/` (`large-v3` ≈ 3 GB). After that it's instant.

**GPU on Windows** — the `nvidia-cublas-cu12`, `nvidia-cudnn-cu12` and `nvidia-cuda-runtime-cu12` wheels ship the CUDA DLLs; the app **registers and pre-loads them automatically** at startup, so there's nothing to add to `PATH`. If CUDA fails for any reason, it falls back to CPU.

## Usage

```bash
python app.py      # or: run.bat  (Windows)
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
│   ├── transcriber.py      # faster-whisper wrapper (GPU/CPU, CUDA DLL preload, timestamps)
│   ├── summarizer.py       # chunking + map-reduce + Chain-of-Density prompts + agent CLIs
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

## Roadmap

- 🔊 Embedded audio player with real seek (jump-and-play from a timestamp)
- 🗣️ Speaker diarization ("who said what")
- 🌍 Translation of transcript / notes + transcript export to PDF/DOCX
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
