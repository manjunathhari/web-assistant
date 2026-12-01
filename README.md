# Knowledge Galaxy

A 3D galaxy of your markdown notes, with a brain you can talk to.

## Run it

```bash
pip install -r requirements.txt   # just the anthropic package
python3 build.py                  # or: python3 build.py /path/to/your/notes
python3 server.py                 # then open http://127.0.0.1:4700
```

Put your Anthropic API key in `config.json` (project root, never inside `viewer/`):

```json
{"anthropic_api_key": "sk-ant-...", "model": "claude-opus-5-5"}
```

The server re-reads `config.json` on every question, so no restart is needed after pasting the key.

## Files

- `build.py`: scans every `.md` file, writes `viewer/graph-data.js` (node id = index) and `data/notes.json` (full text, server only)
- `viewer/index.html`: the 3D viewer (3d-force-graph 1.80.1 and three 0.186.1 from jsDelivr)
- `server.py`: serves only `viewer/` on 127.0.0.1:4700, plus `POST /chat`
- `notes/`: 30 sample notes about Harbor Lane Coffee, a small café and roastery

Links: two notes connect when one mentions the other's title, or when they share at least two `[[wikilinks]]`.

## Website assistant (the orb)

The `assistant/` folder turns this into an AI assistant for any website. Visitors see only a glowing orb. They click it, it says "How may I help you?", they speak (their microphone), and it answers out loud (their speakers) using notes made from the website. If the notes don't cover the question, it offers an appointment.

Everything else is behind an owner login at `/admin`.

### Run it

```bash
pip install -r requirements.txt
python -m assistant.app            # http://0.0.0.0:4800  (set HOST / PORT to change)
```

On first start the server prints a one-time **setup code** (also saved in `data/setup-code.txt`). Open `/admin`, enter the code, and create the owner login.

### Windows .exe (for testing on a PC)

Every push to `main` builds `WebAssistant.exe` on GitHub: open the repo's **Actions** tab, pick the latest "Windows exe" run, and download **WebAssistant-windows** under Artifacts. Put the .exe in its own folder and double-click it. It starts the assistant on your PC only (`http://127.0.0.1:4800`), opens the admin page, and keeps everything in a `data` folder next to it. The one-time setup code is in the black window and in `data\setup-code.txt`. Close the black window to stop it.

Windows may warn that the app is from an unknown publisher (it isn't code-signed): click **More info**, then **Run anyway**.

To build it yourself on Windows: `pip install -r requirements.txt pyinstaller` then `pyinstaller assistant.spec`.

### What the owner can do in /admin

- **Settings**: website address, AI provider (Claude or Gemini), API keys, assistant name, greeting, appointment link and message.
- **Update notes now**, or a **schedule** (daily or weekly at a set time). Each update reads every page of the website into the **pages table**, makes one **note** per page, and rebuilds the Knowledge Galaxy. When it finishes, the admin page shows "Updated: N pages read, X new notes, Y changed."
- **Pages**: every page found, its status, and a link to its note.
- **Notes**: review, edit, delete, or add notes. Edited notes are never overwritten by updates; deleted page notes are not brought back (restore them from Pages).
- **Uploads**: PDF, Word, TXT, MD, HTML or CSV files become notes too.
- **Test**: ask questions as a visitor would and see which notes were used.
- **Install**: the one line to paste into the website:

```html
<script src="https://YOUR-ASSISTANT-SERVER/widget.js" defer></script>
```

The website must use https for the microphone to work. Speech uses the visitor's browser (Chrome, Edge, Safari); browsers without speech recognition get a small text box instead.

### Files

- `assistant/webdata.py`: reads the website (sitemap first, else follows links) into the pages table. Also runs alone: `python -m assistant.webdata https://example.com`
- `assistant/notes.py`: pages and uploads to notes, owner edits, export to `notes/` for the galaxy
- `assistant/updater.py`: update runs, schedule, the "Updated" result
- `assistant/brain.py`: picks the right notes and asks Claude or Gemini for a short spoken answer
- `assistant/auth.py`: owner login (hashed password, signed cookie, lockout after 5 wrong tries)
- `assistant/app.py`: the server; `assistant/static/`: admin pages and `widget.js` (the orb)
- `data/assistant.db`: everything is stored here (gitignored, including API keys)
- `tests/`: `python -m pytest tests`

## Setup note (web-assistant repo)

For the original Knowledge Galaxy (`server.py`), copy `config.example.json` to `config.json` and paste your key there. `config.json` is gitignored, so the key never goes to GitHub.

`viewer/index.html` and the sample `notes/` folder were not part of the upload, so the galaxy viewer still needs adding. The assistant writes its notes into `notes/` automatically.
