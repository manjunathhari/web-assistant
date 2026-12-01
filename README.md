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

## Setup note (web-assistant repo)

Copy `config.example.json` to `config.json` and paste your key there. `config.json` is gitignored, so the key never goes to GitHub.

This repo starts as a straight copy of Knowledge Galaxy. It is the starting point for a future server AI that can answer visitor questions about any website. `viewer/index.html` and the sample `notes/` folder were not part of the upload, so they still need adding.
