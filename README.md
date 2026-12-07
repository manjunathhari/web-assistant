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

- **Settings**: website address, AI provider, API keys, model and effort, assistant name, greeting, appointment link and message. "Check connection" tests the chosen AI.
- **Update notes now**, or a **schedule** (daily or weekly at a set time). Each update reads every page of the website into the **pages table**, makes one **note** per page, and rebuilds the Knowledge Galaxy. When it finishes, the admin page shows "Updated: N pages read, X new notes, Y changed."
- **Pages**: every page found, its status, and a link to its note.
- **Notes**: review, edit, delete, or add notes. Edited notes are never overwritten by updates; deleted page notes are not brought back (restore them from Pages).
- **Uploads**: PDF, Word, TXT, MD, HTML or CSV files become notes too.
- **Learning**: questions Emma couldn't answer (write a note for one, or dismiss it), and topic summaries to review (see below).
- **Test**: ask questions as a visitor would and see which notes were used and the path that found them.
- **Install**: the one line to paste into the website:

```html
<script src="https://YOUR-ASSISTANT-SERVER/widget.js" defer></script>
```

To put the orb **in the page** instead of floating in a corner, name the element it should sit in:

```html
<div id="assistant"></div>
<script src="https://YOUR-ASSISTANT-SERVER/widget.js" data-mount="#assistant" defer></script>
```

The orb sits centred in that element. Nothing opens by itself there: a tap on the orb opens the full-page view at once (the galaxy and the message board), she greets and listens, and closing it puts the orb back in the page. If nothing on the page matches, the orb floats as usual. Nothing above that element may use a CSS `transform`, `filter` or its own stacking order, or the full-page view is cut to it or sits under the page. Other options on the script tag: `data-position` (`bottom-center`, `bottom-left`), `data-size` (60 to 220), `data-label="off"`, `data-filler="off"`, `data-autoopen="off"`.

The website must use https for the microphone to work. Speech uses the visitor's browser (Chrome, Edge, Safari); browsers without speech recognition get a small text box instead.

### How Emma finds an answer

Every question takes the same six steps (`brain.find_path`), and the galaxy lights exactly that path:

1. **Find**: notes that fit the question, by their words (BM25: rare words count more, titles count extra) and by meaning (a small local model, bge-small-en-v1.5 via fastembed, so "keyhole" finds "laparoscopic"). The two rankings are merged with reciprocal rank fusion, then a small local cross-encoder (ms-marco-MiniLM-L-12-v2) rereads the best 15 together with the question and reorders them. The top 3 are the starting points.
2. **Follow links**: up to 3 notes those pages link to, along the galaxy's lines (a page linked from two starting points counts even without the question's words). Hubs such as the home page are skipped. Other good fits fill the rest, up to 6 notes.
3. **Related**: up to 2 more notes found through the entity graph: from the things the question names (or, if none, those its starting pages mention), one step along their relations, for example from "jaundice" to "bile duct stones" to the ERCP page. The relation lines go to the AI as `<facts>`.
4. **Summary**: the approved topic summary that covers the most of these notes, if there is one.
5. **Answer**: the AI gets the notes labelled with how each was found, and answers only from them.
6. **Show**: the answer carries the path (note ids only), and the galaxy lights those notes and the links between them.

**Topic summaries** follow the "knowledge reflection" idea: the AI reads a group of pages together and explains their topic as one connected whole in plain words (not page by page), plus one question those pages don't answer (shown only to the owner). They are drafted after each update for each group of linked notes that share their words, and the owner can also ask for one under Learning by typing a topic and a length (30 to 400 words). A summary is used only after the owner approves it; it then becomes its own green point in the galaxy, joined to the pages it was written from, and lights up when an answer uses it. If its pages change, it goes back to draft; one the owner edited is never rewritten.

**Entity graph** (`entities.py`): after each update the AI reads new and changed notes, 4 per call and at most 40 calls per run (the rest next run, or "Read more now" under Learning), and lists the conditions, operations, tests, symptoms, recovery steps, places and people they talk about, and how they relate (treated by, causes, symptom of, diagnosed by, followed by...). Only what a page states. A changed note is read again; the owner can delete a wrong entity (it stays deleted) or switch reading off. Visitors never see the entities or facts, only the pages they led to.

**Meaning search** runs inside the server's Docker image (the model is baked in, about 130 MB; nothing leaves the server). Without fastembed installed (the Windows .exe, plain dev setups), or with `MEANING_SEARCH=off`, Emma finds notes by their words alone.

**Unanswered questions**: when Emma can't answer a visitor, the question's text (nothing else) is listed under Learning, counted if it repeats.

### AI providers

Pick one in Settings. Keys for several providers can be saved at once; switching is one click. Each is called through its official Python SDK.

| Provider | Key | Models offered (any other model ID can be typed) | Effort setting |
|---|---|---|---|
| Claude (Anthropic) | Anthropic API key | claude-opus-5-5, claude-sonnet-5-5, claude-haiku-5-5, claude-fable-5-2 | effort: low, medium, high, xhigh, max |
| OpenAI (Responses API) | OpenAI API key | gpt-6.2-sol, gpt-6.2-astra, gpt-6.1-terra, gpt-6-luna | reasoning effort: model default, none, minimal, low, medium, high, xhigh, max |
| Gemini (Google AI Studio) | Gemini API key | gemini-3.8-flash, gemini-4-argon, gemini-3.6-flash, gemini-3.5-flash-lite, gemini-3.1-pro-preview | thinking level: model default, minimal, low, medium, high, xhigh |
| Gemini on Google Cloud (Vertex AI) | Google Cloud API key (express mode), or a service account JSON key + project + location | same Gemini models | thinking level |

"low" is the default everywhere because a voice assistant should answer quickly.

### Aria's voice (Kokoro)

Aria speaks with Kokoro v1.0 on the server, through the same Pipecat engine as the JARVIS voice
helper, so every phone and PC hears the same calm British voice. `voice/` is that service (its
own container, reachable only by the app); the app's `POST /api/speak` passes it one piece of an
answer at a time and the orb plays each piece while fetching the next. If the voice service is
missing or fails, the orb uses the visitor's browser voice instead. In Settings: Voice (Kokoro or
browser), Kokoro voice (Emma, Isabella, Alice, Lily) and speed, with a Listen button to try them.
Run the service locally with `cd voice && pip install -r requirements.txt && python -m
aria_voice.fetch_models ./models && KOKORO_MODEL=models/kokoro-v1.0.onnx
KOKORO_VOICES=models/voices-v1.0.bin python -m aria_voice.server`, then start the app with
`VOICE_URL=http://127.0.0.1:8000`.

### Keeping keys safe

- API keys and the service account key are **encrypted** in the database (Fernet). The admin page only ever learns that a key is saved and its last 4 characters; the key itself never goes back to any browser.
- The encryption key is in `data/master.key` (readable only by the server's user). On a server, set `ASSISTANT_MASTER_KEY` instead so the key isn't in the same folder as the database. Make one with `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`. If it's lost, re-enter the API keys.
- Provider error messages are scrubbed of anything that looks like a key, and visitors never see setup errors.
- Visitor conversations are not stored at OpenAI (`store: false`).

### Security

- Owner login: PBKDF2 password hash, signed HttpOnly SameSite=Strict cookie, 12-hour sessions, lockout after 5 wrong tries, a one-time setup code for the first login. Changing the password ends every other session.
- Admin requests must carry a custom header (blocks cross-site requests); admin pages send a strict Content-Security-Policy and can't be framed.
- The orb's API only answers browsers on the website addresses you set (CORS), with a per-visitor rate limit and size limits.
- The website reader refuses private and internal addresses (including redirects to them), stays on the one site, and limits page and upload sizes. Set `ALLOW_PRIVATE_SITES=1` only to read an intranet site on purpose.
- Run it behind HTTPS (for example nginx or Caddy in front). Set `TRUST_PROXY=1` only when a proxy you control sets `X-Forwarded-For`.

### Files

- `assistant/webdata.py`: reads the website (sitemap first, else follows links) into the pages table. Also runs alone: `python -m assistant.webdata https://example.com`
- `assistant/notes.py`: pages and uploads to notes, owner edits, export to `notes/` for the galaxy
- `assistant/updater.py`: update runs, schedule, the "Updated" result
- `assistant/brain.py`: finds the answer's path (words, meaning, links, summary) and asks Claude, OpenAI, Gemini or Google Cloud for a short spoken answer
- `assistant/vectors.py`: meaning search with a small local model (optional: `requirements-meaning.txt`)
- `assistant/topics.py`: topic summaries, drafted by the AI and approved by the owner
- `assistant/questions.py`: questions Emma couldn't answer
- `assistant/secrets_store.py`: encrypts API keys at rest and scrubs them from error messages
- `assistant/auth.py`: owner login (hashed password, signed cookie, lockout after 5 wrong tries)
- `assistant/app.py`: the server; `assistant/static/`: admin pages and `widget.js` (the orb)
- `data/assistant.db`: everything is stored here (gitignored, including API keys)
- `tests/`: `python -m pytest tests`

## Setup note (web-assistant repo)

For the original Knowledge Galaxy (`server.py`), copy `config.example.json` to `config.json` and paste your key there. `config.json` is gitignored, so the key never goes to GitHub.

`viewer/index.html` and the sample `notes/` folder were not part of the upload, so the galaxy viewer still needs adding. The assistant writes its notes into `notes/` automatically.


## Run it on a server (Docker + Traefik)

On a VPS that already runs Traefik (e.g. Hostinger's "Ubuntu with Docker and Traefik" template),
`deploy/docker-compose.yml` runs the image that the "Docker image" workflow publishes to
ghcr.io/manjunathhari/web-assistant, and Traefik gets the HTTPS certificate. Set two values in the project's environment:

- `ASSISTANT_HOST`: the address, e.g. `assistant.example.com` (point its DNS A record at the server)
- `ASSISTANT_MASTER_KEY`: a Fernet key (`python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`).
  Keep a copy somewhere safe: it unlocks the AI keys saved in the database.

The compose file also runs Aria's voice (`ghcr.io/manjunathhari/web-assistant-voice`, about
1 GB with the Kokoro files, at most 1.5 GB of memory and 2 CPUs) on an internal network.

The database, notes and keys live in the `data` volume. On first start the logs show a one-time
setup code; open `https://ASSISTANT_HOST/admin` and use it to create the owner login.
