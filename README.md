<div align="center">

<img src="bamboo/static/logo.svg" alt="" width="96">

# Bamboo Notes

**Record your classes, upload them from your phone, and get a transcript that shows who said what, a summary, and an Obsidian note.**
Everything runs on your own computer.

by [leg4sov](https://github.com/leg4sov)

![Python](https://img.shields.io/badge/Python-3.11-4F7A30?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-web-4F7A30?logo=fastapi&logoColor=white)
![WhisperX](https://img.shields.io/badge/WhisperX-large--v3-4F7A30)
![pyannote](https://img.shields.io/badge/pyannote-speakers-4F7A30)
![Ollama](https://img.shields.io/badge/Ollama-local_summaries-4F7A30)
![Gemini](https://img.shields.io/badge/Gemini-optional-A5BF7F?logo=googlegemini&logoColor=white)

<img src="docs/screenshots/home.png" alt="Bamboo Notes home page: stats, activity calendar and latest classes" width="900">

</div>

> The screenshots use made-up demo data.

## What it does

- **Upload from your iPhone.** Record with Voice Memos and upload it over your home Wi-Fi; the PC does the rest.
- **Transcript with speakers.** Whisper `large-v3` on your GPU, plus pyannote to tell who is speaking. Every sentence
  has its timestamp: click one and the audio plays from there.
- **Automatic clean-up.** Sentences Whisper invents over background noise ("thanks for watching", looping repeats)
  are removed, and likely noise is folded away. Nothing needs to be reviewed by hand.
- **Summary with fixed sections**: overview, key points, concepts, examples, **teacher's announcements** (exams,
  deadlines, dates) and answered questions. It runs locally with Ollama, or with Google Gemini if you turn it on.
- **Optional Gemini pass.** Gemini fixes misheard words from context ("tabla virtual" → "aula virtual") and repairs
  speaker changes, always keeping the original.
- **Fast review.** "Skip silences" jumps over the pauses (about 20 of 45 minutes in a real class).
- **Organisation.** Subjects grouped into courses, full-text search across all your classes, and a yearly activity
  calendar.
- **Topics.** Group a subject's classes into topics. From a topic, Gemini writes a **PDF** (explanations, diagrams,
  examples and review questions) and a **tutor prompt** you can paste into another AI, with the paths of your notes
  so it reads them.
- **Obsidian.** Each class is saved as a note in its subject's folder, and each topic in a `Temas` folder next to
  it. Links point only to notes that exist, and anything you edit yourself is never overwritten.
- **Languages.** Classes in Spanish, Catalan or English. The interface is in English or Spanish. Light and dark themes,
  and it works the same on a phone.

## Screenshots

| Class summary | Transcript by speaker |
|---|---|
| <img src="docs/screenshots/class-summary.png" alt="Class summary with sections" width="440"> | <img src="docs/screenshots/class-transcript.png" alt="Transcript coloured by speaker" width="440"> |
| **Speakers** | **Upload** |
| <img src="docs/screenshots/class-speakers.png" alt="Speaker list with voice samples and roles" width="440"> | <img src="docs/screenshots/upload.png" alt="Upload form" width="440"> |
| **Subjects** | **Search** |
| <img src="docs/screenshots/subjects.png" alt="Subjects grouped by course" width="440"> | <img src="docs/screenshots/search.png" alt="Search with filters" width="440"> |
| **Dark theme** | **Settings (Gemini)** |
| <img src="docs/screenshots/home-dark.png" alt="Home page in dark theme" width="440"> | <img src="docs/screenshots/settings.png" alt="Google Gemini settings" width="440"> |

<div align="center">
<img src="docs/screenshots/mobile.png" alt="Home, transcript and summary on a phone" width="720">
</div>

## How it works

```mermaid
flowchart LR
    A[iPhone<br>Voice Memos] -- Wi-Fi --> B[FastAPI web app<br>on the PC]
    B --> C[ffmpeg<br>16 kHz WAV]
    C --> D[WhisperX large-v3<br>text + timestamps]
    D --> E[pyannote<br>who is speaking?]
    E --> F[Noise filter and<br>per-word speakers]
    F --> G{Gemini<br>enabled?}
    G -- yes --> H[Gemini fixes<br>and summarises]
    G -- no / fails --> I[Ollama<br>local]
    H --> J[(SQLite)]
    I --> J
    J --> K[Web dashboard]
    J --> L[.md note<br>and Obsidian]
```

- Transcription runs in a separate process: when it finishes the GPU is freed, and a crash doesn't take the web app
  down.
- A queue processes recordings one at a time. If you shut the PC down halfway, it picks up again on the next start.
- No external database and no required cloud services: just SQLite, files and your GPU.

## Requirements

- Linux with an 8 GB NVIDIA GPU (tested on an RTX 5060 Laptop running Fedora). A 45-minute class takes about 3-5
  minutes.
- [`uv`](https://docs.astral.sh/uv/), `ffmpeg` and [Ollama](https://ollama.com) with a model of around 9B parameters
  (`ollama pull huihui_ai/qwen3.5-abliterated:9b`).
- A Hugging Face read token, with the terms of
  [`pyannote/speaker-diarization-community-1`](https://huggingface.co/pyannote/speaker-diarization-community-1)
  accepted.
- For the topic PDFs, [WeasyPrint](https://weasyprint.org) (installed by `uv`, about 37 MB with its dependencies) with Pango, which a
  Fedora desktop already has.

## Quick start

```bash
git clone https://github.com/leg4sov/Bamboo-Notes.git
cd Bamboo-Notes
uv venv --python 3.11
uv sync
cp .env.example .env   # set your password, BAMBOO_SECRET (openssl rand -hex 32) and HF_TOKEN
uv run uvicorn bamboo.web:app --host 0.0.0.0 --port 8001
```

Open `http://localhost:8001` on the PC. To use it from your phone, switch **Network** on first (see below). Switch the
interface language under **Settings**.

**Security:** the web app uses plain HTTP and a single password. Other devices can't reach it until you open network
access from the PC, and it closes again when the app does. Don't open ports on your router.

## Run it as a desktop app

Start Bamboo Notes by itself when you log in, and give it its own window:

```bash
scripts/servicio.sh instalar    # a systemd user service: no sudo, nothing outside your home folder
```

Then open `http://localhost:8001` in GNOME Web, choose the menu → **Install as web app**, and log in once. Bamboo
Notes now appears in your app grid with its own icon and window. `scripts/servicio.sh estado` shows whether it is
running, and `scripts/servicio.sh quitar` removes the service. Logs: `journalctl --user -u bamboo -f`.

## Network access

The server listens on all interfaces, but it **refuses every request that doesn't come from the PC itself** until you
open network access. It starts closed every time, whatever you did last time.

- **Open or close it** with the *Network* button in the sidebar (above the theme switch) or in **Settings → Network
  access**. It can only be changed from the PC. When it's open, Settings shows the address to type on your phone.
- **It closes by itself** about 2 minutes after the last Bamboo Notes page on the PC is closed. If you close the app
  while uploading audio from your phone, that upload is cut off.
- It doesn't touch the firewall and uses no extra software.

## Documentation

- [User guide](docs/GUIDE.md): every screen, plus Gemini, Obsidian, the command line and the tests.
- [SPEC.md](SPEC.md) and [PLAN.md](PLAN.md) (in Spanish): what the app does and why, and how it was built phase by
  phase, with every decision and measurement.

## Status

| Phase | What | |
|---|---|---|
| 0-3 | Setup, transcription with speakers, upload web app, dashboard, speaker editing | Done |
| 4 | Subjects and courses, search, Obsidian, home page, themes | Done |
| 4.1-4.3 | Noise filter, per-word speakers, skip silences, Gemini | Done (Gemini not yet tested with a real key) |
| 5 | Desktop service, own window and network access switch (no Tailscale) | Done |
| 6 | Topics per subject, with a Gemini PDF and tutor prompt | Done |

## Tests

```bash
uv run python tests/test_logica.py
uv run python tests/test_web.py
```

They don't use the GPU or touch your data: everything runs in temporary folders.
