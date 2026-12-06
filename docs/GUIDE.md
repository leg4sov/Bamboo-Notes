# Bamboo Notes user guide

Class recordings → transcript with speakers → summary. Everything runs locally and for free (if you turn it on,
[Google Gemini](#google-gemini-correct-and-summarize-optional) corrects the transcript and writes the summary).
[Back to the README](../README.md) · Design notes, in Spanish: [SPEC.md](../SPEC.md) · [PLAN.md](../PLAN.md)

## Install

```bash
uv venv --python 3.11
uv sync
cp .env.example .env   # and fill it in
```

## Using it from your phone

1. In `.env`, set `BAMBOO_PASSWORD` (your password) and `BAMBOO_SECRET` (`openssl rand -hex 32`).
2. Start the server and leave it running in that terminal:

```bash
uv run uvicorn bamboo.web:app --host 0.0.0.0 --port 8001
```

3. Find the PC's IP address:

```bash
ip -4 -brief addr
```

4. On the iPhone, on the same Wi-Fi, open `http://<PC-IP>:8001`. In Voice Memos, use Share → "Save to Files", then
   pick that file in the web app.

You land on the home page. To upload, use **Upload audio**.

Stop the server with `Ctrl+C`. Anything left halfway resumes on the next start. Use a single worker (the default) and
no `--reload`: there is only one GPU.

**Security:** the web app uses plain HTTP, and Fedora Workstation's firewall accepts connections to port 8001 on any
network you join. Only run the server on trusted networks, use a password you don't reuse anywhere else, and don't
open ports on your router. Changing `BAMBOO_SECRET` signs every session out.

## The dashboard (on the PC)

`http://localhost:8001` with the server running.

- **Home:** stats, a yearly activity calendar (like GitHub's), latest classes and subjects.
- **Subjects:** grouped by course. Create a **New subject** here; the gear icon opens its settings.
- **Classes:** every recording, by month. **Search** looks in titles, summaries and transcripts, with subject and
  date filters.
- On the PC the sidebar starts collapsed (icons only); the small handle on its edge expands it.
- **Player**, pinned at the top: play/pause, a seek bar, speed (1×, 1.25×, 1.5×, 2×) and **Skip silences** (on by
  default; on a phone it's the ⏭ button). It jumps over gaps of 1.5 s or more without speech, including anything
  marked as noise. Clicking a sentence always plays it in full. Volume is the system's.
- **Transcript:** one colour per speaker. Click a sentence to play the audio from there. While it plays, the current
  sentence is highlighted and the page follows it (unless you scroll away to read something else). Short turns
  (under 20 s) by anyone other than the teacher are folded; **Expand all** opens them all at once (handy for
  meetings).
- **Noise:** sentences Whisper invents over noise ("thanks for watching", "and and and", the same short sentence
  repeated 3 times in a row, or 4 times even with others in between) are removed automatically while transcribing. A
  lone "Thanks." from a recognised speaker is kept. Anything nobody can be heard saying is folded as **Possible
  noise** and left out of the summary and the notes; if you correct it or give it a speaker, it comes back. Classes
  processed before this have a **Remove noise** button (it regenerates the summary; removed sentences can't be
  recovered).
- **The pencil** next to each sentence corrects its text (**Back to the original** restores what Whisper heard),
  **deletes** it (bin icon), and has **Change speaker**: a menu to say who is speaking **in that sentence only**.
  Choosing a name saves straight away, together with the text if you edited it.
- **Speakers:** "▶ Sample" plays 3 clips of a voice (the ones with the most distinct words); if they're noise or you
  can't tell who it is, **Another sample** plays 3 more (up to 12, then it starts over). Give each voice a name and a
  role, merge it into another (**Merge with**) or delete it with all its sentences (**Delete voice**); neither can be
  undone. Changing anything shows **Save changes** at the top, which saves every voice at once (the browser warns you
  if you leave without saving). Click a voice's coloured dot to pick another colour (9 to choose from); with none
  chosen, the teacher is green. If a voice that isn't the teacher talks a lot, you'll see "Is this also the
  teacher?"; **Not the teacher** hides it for good for that voice.
- Every change to speakers or text rewrites the `.md` note. The summary only changes when you press **Regenerate
  summary**.
- Buttons on each class: **Title**, **Download .md**, **Regenerate summary** (or **Retry** after an error) and
  **Delete** (asks first; the Obsidian note is kept). **Transcribe again** redoes everything from the audio (uses the
  GPU) and loses speaker names and corrections; it's how you apply improvements to classes you already uploaded.
- **Subject settings** (gear icon in Subjects or next to its name): name, course, colour (greens), default language,
  vocabulary (helps Whisper and lets the summary fix those terms) and, for Obsidian, the vault folder and the notes to
  link to. Each course has its own page with its index note (for example `ASIR`).
- **Theme:** sun or moon at the bottom of the sidebar (until you pick one, it follows the system).
- **Settings** (gear at the bottom): **Interface language** (English or Spanish), **Summary language** (English or
  Spanish; it applies to new or regenerated summaries) and Gemini.
- While a recording is being processed you can view it but not edit it.

## Google Gemini: correct and summarize (optional)

Off by default. Transcription always happens on your PC. With Gemini on, Google **corrects misheard words** using the
context ("tabla virtual" → "aula virtual") and writes the title and the summary, all in a single request per class.

1. Create a key in [Google AI Studio](https://aistudio.google.com/apikey). Google rejects old unrestricted keys:
   restrict it to the "Gemini API" or create a new one.
2. **On the PC**, open `http://localhost:8001/ajustes`. Keys can't be entered from the phone or over the network
   address, because they would travel unencrypted. Paste the key, switch Gemini on and save. The key is checked
   automatically and the model menu appears.
3. The backup key is optional. Create it in **another Google project**: quota is counted per project, not per key.
   Your real limits are in [AI Studio](https://aistudio.google.com/rate-limit).
4. On a class you've already processed, **Regenerate summary** corrects and summarizes it.

Gemini also repairs **speaker changes**. Speaker separation tends to fail right where the speaker changes: a question
glued to its answer, or the end of a sentence given to the next voice. Gemini only fixes clear cases, within fixed
limits: it can give a short sentence (up to 8 words and 4 s) the voice of the sentence next to it, or move 1 to 4
words between two neighbouring sentences. It never creates voices and never touches sentences that look like noise.
**Sentence timestamps are not changed**: moved words play within the original sentence's time range. If a voice ends
up with no sentences, it stays in the speaker list (with 0 sentences) until you merge or delete it.

Sentences Gemini changed have a green dot ("Voice changed by Gemini; was: …" if it changed the voice). The pencil
shows the original and has **Back to the original**, which restores text and voice (and both sentences, if words were
moved). Gemini never touches anything you changed by hand, including a sentence's voice, or anything you restored to
the original. You don't need to review anything, but it can make mistakes.

The primary key is tried first, then the backup. If neither works, the transcript stays uncorrected and Ollama writes
the summary. The class shows the reason and a **Retry with Google** button. **Test** confirms that the key is valid,
not that it has quota left.

**Privacy and terms** (based on the [API terms](https://aistudio.google.com/docs/terms) as read on 2026-12-05; they
may change):

- What leaves your PC is the transcript: every sentence with its timestamp and **the name of whoever said it**
  (classmates and teacher too, and everything said in class), the subject's name and its vocabulary. The audio doesn't.
- For users in the European Economic Area, the paid data terms also apply to the free tier: Google doesn't use the text
  to improve its products, but logs it for a limited time to detect abuse.
- The same terms say that in the EEA only paid services may be used when "offering API clients to users", and that the
  API is for professional, not consumer, use. It's unclear for a personal app: read them before turning Gemini on. The
  free tier doesn't charge anything unless you enable billing on the project.
- Keys are stored unencrypted in `data/app.db` (only your user can read it). Don't share that file. **Remove** deletes
  a key from the settings.

## Obsidian

Set `VAULT_DIR=~/Documents/MyVault` (your vault's path) in `.env` and restart the server. Classes from a subject with a
chosen folder are saved there as new notes, following `bamboo/plantilla_clase.md` (or `00-Core/Templates/Clase
Template.md` if it exists in the vault). They link to the course's and the subject's notes and to the previous class,
but only if those notes exist. If you edit, move or delete the note in Obsidian, Bamboo Notes leaves it alone.

Preview a note without writing anything: `uv run python -m bamboo.vault <id>`.

## Using the command line

Don't run the command line and the server at the same time: they would share the GPU, and if you start the server
while a command-line job is half done, it deletes that job's temporary files and processes the recording again.

```bash
uv run python -m bamboo.pipeline class.m4a --asignatura Networking --personas 5
```

Options: `--idioma es|ca|en` (that recording's language; by default the subject's, and a new subject keeps it),
`--fecha YYYY-MM-DD`, `--titulo T`, `--json output.json`. The note goes to `data/notas/<subject>/`. If something fails,
the recording is left in `error`; retry it with `uv run python -m bamboo.pipeline --id N` (if it was already
transcribed, it only redoes the summary).

## Tests (no GPU)

```bash
uv run python tests/test_logica.py
```

```bash
uv run python tests/test_web.py
```

## Status

Phases 0 to 4.3 are built (4.3, Gemini, not yet tested with a real key). Next: phase 5 (desktop service and remote
access). Still to do: testing with real Catalan audio.

Requirements: `ffmpeg`, `uv`, Ollama (`sudo systemctl enable --now ollama`) and a Hugging Face read token with the
terms of `pyannote/speaker-diarization-community-1` accepted. Summary model:
`ollama pull huihui_ai/qwen3.5-abliterated:9b` (or whatever you set in `OLLAMA_MODEL`).

## GPU test (phase 0)

```bash
uv run python scripts/fase0_prueba.py data/prueba/clase.m4a --personas 5
```
