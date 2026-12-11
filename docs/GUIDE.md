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

4. On the PC, open `http://localhost:8001`, log in and switch **Network** on (sidebar, or Settings → Network access).
   Other devices are refused until you do. See [Network access](#network-access).
5. On the iPhone, on the same Wi-Fi, open the address Settings shows (`http://<PC-IP>:8001`). In Voice Memos, use
   Share → "Save to Files", then pick that file in the web app.

You land on the home page. To upload, use **Upload audio**.

Stop the server with `Ctrl+C`. Anything left halfway resumes on the next start. Use a single worker (the default) and
no `--reload`: there is only one GPU.

**Security:** the web app uses plain HTTP, and Fedora Workstation's firewall accepts connections to port 8001 on any
network you join. That is why the app itself refuses other devices until you open network access. Even then, use a
password you don't reuse anywhere else, and don't open ports on your router. Changing `BAMBOO_SECRET` signs every
session out.

## Run it as a desktop app

The server can start when you log in, and the web app can have its own window.

**1. The service.** From the project folder:

```bash
scripts/servicio.sh verificar   # checks the unit file without installing anything
scripts/servicio.sh instalar    # copies it to ~/.config/systemd/user/, enables it and starts it now
scripts/servicio.sh estado      # service status and the answer of /healthz
scripts/servicio.sh quitar      # stops, disables and deletes it
```

It is a systemd **user** service: no `sudo`, and it only runs while you are logged in. Stop a server you started by
hand first (`Ctrl+C`), because only one can run at a time. If the service fails, `journalctl --user -u bamboo -f`
shows why. Stopping it (`systemctl --user stop bamboo`) lets a recording that is being processed be resumed on the
next start, like `Ctrl+C` does.

**2. Its own window.** In GNOME Web, open `http://localhost:8001`, then the menu → **Install as web app**. Log in
once. The app now has its own window and icon (from `manifest.webmanifest`, which is public so the browser can read
it without a session). Chrome and other browsers have an equivalent "Install" option.

## Network access

The server listens on all interfaces so the phone can reach it, but a gate in front of everything **rejects every
request that doesn't come from this PC** while network access is closed: no login page, no static files, nothing.
The rejected device only sees a one-line plain-text "Network access is closed".

- **Closed by default.** The state lives in memory, so every start (a reboot, a restart, a crash) begins closed.
- **Open or close it** from the *Network* button in the sidebar (above the sun and moon) or from Settings → Network
  access. The button shows an amber "Network open" or a grey "Network closed"; folded, it is just the icon. It only
  works from the PC itself: a phone can't open the door for itself, and gets a 403.
- **The address for your phone** appears in Settings while it is open.
- **It closes by itself.** Every Bamboo Notes page open on the PC pings the server every 30 seconds. With no ping for
  2 minutes (you closed the window or the PC went to sleep), it closes. A phone's pings don't count. If you close the
  app while a phone is uploading audio, that upload is cut off, and Settings says so.
- It doesn't change the firewall, and it needs no extra software. The traffic is still plain HTTP, so open it only on
  networks you trust.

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
- **Topics:** see the next section.
- **Theme:** sun or moon at the bottom of the sidebar (until you pick one, it follows the system).
- **Settings** (gear at the bottom): **Interface language** (English or Spanish), **Summary language** (English or
  Spanish; it applies to new or regenerated summaries), the **Downloads folder** for topic PDFs and Gemini.
- While a recording is being processed you can view it but not edit it.

## Topics (on the PC)

A topic groups some classes of one subject, so you can study them together. A class is in one topic at most.

- **Create** one in a subject's page (**New topic**). Put a class in it from the class's **Topic** menu, or from the
  topic's page (**Add to topic**). Deleting a topic keeps its classes, now without topic.
- **Topic PDF** (needs Gemini; uses one request): Gemini reads the finished classes of the topic and writes a study PDF
  in the summary language, with a cover, explanations, diagrams, tables, examples and review questions. It is saved in
  the **Downloads folder** (the system's by default; change it in Settings, from the PC only, to a folder that
  exists). A new PDF never replaces an old one: the name gets `(2)`, `(3)`... The page links to the last one. The
  PDF is built offline: nothing in it is fetched from the internet.
- **Tutor prompt** (needs Gemini; one request): Gemini writes a prompt to paste into another AI (for example Claude
  Code on this PC) to be your tutor for the topic: simple explanations first, guiding questions, checking that you
  understand, and what the teacher said will be in the exam. Bamboo adds, itself, the real paths of the topic note
  and class notes in Obsidian, the `.md` notes in `data/notas` and the last PDF, so the other AI can read them. It
  is saved in the topic: **Copy** gives it again without a new request; **Generate again** replaces it.
- **Obsidian:** the topic is a note in a `Temas` folder next to the subject's `Clases` folder (created with the first
  topic), with its description, the classes it contains and links to the course, the subject and Bamboo Notes. Each
  class of the topic links to it in **Related notes**. Same rules as classes: Bamboo keeps it up to date until you
  edit it, and **Overwrite in Obsidian** replaces it (keeping a copy of yours in `data/copias`).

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
but only if those notes exist. If you edit, move or delete the note in Obsidian, Bamboo Notes leaves it alone. Topics
get their own notes in a `Temas` folder next to `Clases`.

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

Phases 0 to 6 are built (Gemini, including the topic PDF and tutor prompt, not yet tested with a real key). Still to
do: testing with real Catalan audio.

Requirements: `ffmpeg`, `uv`, Ollama (`sudo systemctl enable --now ollama`) and a Hugging Face read token with the
terms of `pyannote/speaker-diarization-community-1` accepted. Summary model:
`ollama pull huihui_ai/qwen3.5-abliterated:9b` (or whatever you set in `OLLAMA_MODEL`).

## GPU test (phase 0)

```bash
uv run python scripts/fase0_prueba.py data/prueba/clase.m4a --personas 5
```
