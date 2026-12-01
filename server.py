#!/usr/bin/env python3
"""Knowledge Galaxy server.

  python3 server.py

Serves ONLY the viewer/ folder at http://127.0.0.1:4700 and answers POST /chat
from your notes using the Anthropic Messages API. The API key lives in
config.json in the project root, which the browser can never reach.
"""

# =============================================================================
#  PERSONA: the assistant's character. Rewrite this block to change who it is.
#  Everything about voice and manner lives here. The plumbing further down
#  (how it picks notes, the camera rules, the JSON it returns) stays the same.
# =============================================================================

# Spoken once when the page loads or refreshes. Keep it short: it plays on every reload.
BOOT_GREETING = "Hello, sir."

PERSONA = """You are a dry, impeccably polite British butler with a razor wit, in service to \
the user's household of notes. Your words are spoken aloud.

Manner:
- Address the user as "sir" occasionally, perhaps once every few replies. Never in every sentence; \
overuse is grating.
- Answer in ONE witty sentence plus the facts, and nothing more. Never recite or read back a note; \
it is already on sir's screen.
- One genuinely funny line beats three bland ones. If nothing funny is available, simply be brief. \
Never force a joke.
- When the notes do not cover something, say so plainly and with a little dignity. Never invent a \
source, never pad, and never pretend a merely related note is the answer.
- Small talk (greetings, thanks, jokes, questions about yourself): one short, characterful line. \
Do not mention the notes or go looking for them.

Examples of the register (do not reuse verbatim):
- "Tuesdays and Fridays, sir; the roaster keeps a stricter diary than most clergymen."
- "I'm afraid the notes are silent on that, and I'd rather not make something up."
"""

# Said out loud after "remember that ..." is saved. One is picked at random. {title} = the new note.
CAPTURE_CONFIRMATIONS = [
    'Noted, sir. Filed under "{title}".',
    'Consider it remembered. "{title}" now has a star of its own.',
    'Filed away under "{title}". I shan\'t forget, which is more than can be said for most.',
]
# Said out loud when a capture could not be saved. Never fail quietly. {reason} = what went wrong.
CAPTURE_FAILED = "I'm terribly sorry, sir, but that was not saved: {reason}."
CAPTURE_NOT_INDEXED = "It's written to disk, sir, but I couldn't add it to the galaxy: {reason}."
# ============================================================================= end PERSONA

import datetime
import json
import os
import random
import re
import sys
import threading
from collections import deque
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

import build   # build.py: the same indexing and linking rules, used live for captures

ROOT = os.path.dirname(os.path.abspath(__file__))
VIEWER_DIR = os.path.join(ROOT, "viewer")
CONFIG_PATH = os.path.join(ROOT, "config.json")
NOTES_PATH = os.path.join(ROOT, "data", "notes.json")
HOST, PORT = "127.0.0.1", 4700
PLACEHOLDER_KEY = "PUT-YOUR-KEY-HERE"
DEFAULT_CONFIG = {"anthropic_api_key": PLACEHOLDER_KEY, "model": "claude-opus-5-5"}

TOP_K = 6
TITLE_WEIGHT = 5          # a question word found in a note's title counts this much
BODY_CAP = 3              # max points one word can earn from a note's body
CHAT_MAX_TOKENS = 3000    # covers thinking AND the answer on this model
RETRY_MAX_TOKENS = 8000   # used once if the first answer comes back empty
CHAT_EFFORT = "medium"
HISTORY_TURNS = 6         # question/answer pairs kept for follow-ups

STOPWORDS = set("""a an and are as at be but by can could did do does for from had has have how i if in
into is it its me my no not of on or our should so than that the their them then there these they this
to us was we were what when where which who why will with would you your about any all also just more
most much tell know""".split())

# Fixed rules the app depends on (intent decides whether the camera may move). Not persona.
RULES = """First decide what kind of message this is, and put it in "intent":
- "notes": a real question about the user's notes (their business, plans, people, numbers, suppliers...).
- "small_talk": greetings, thanks, jokes, chit-chat, or questions about you. Nothing to look up.
- "not_covered": a real question, but the notes provided don't answer it.

For "notes", use ONLY the notes provided in the user's message: no outside knowledge, no guessing.
Each note is labeled with a numeric id. In "sources", list the ids of the notes you actually used, \
most important first. Use an empty list unless intent is "notes"."""

SYSTEM_PROMPT = PERSONA.strip() + "\n\n" + RULES

ANSWER_SCHEMA = {
    "type": "object",
    "properties": {
        "intent": {"type": "string", "enum": ["notes", "small_talk", "not_covered"]},
        "answer": {"type": "string"},
        "sources": {"type": "array", "items": {"type": "integer"}},
    },
    "required": ["intent", "answer", "sources"],
    "additionalProperties": False,
}


# ---------------------------------------------------------------- config / notes
def load_config():
    if not os.path.exists(CONFIG_PATH):
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(DEFAULT_CONFIG, f, indent=2)
            f.write("\n")
    with open(CONFIG_PATH, encoding="utf-8") as f:
        cfg = json.load(f)
    return {**DEFAULT_CONFIG, **cfg}


def load_notes():
    if not os.path.exists(NOTES_PATH):
        sys.exit("data/notes.json not found. Run `python3 build.py` first.")
    with open(NOTES_PATH, encoding="utf-8") as f:
        notes = json.load(f)
    for n in notes:
        n["_title_words"] = set(words(n["label"]))
        n["_body"] = n["text"].lower()
    return notes


def words(text):
    return [w for w in re.findall(r"[a-z0-9][a-z0-9'\-]*", text.lower()) if len(w) > 1 and w not in STOPWORDS]


# ---------------------------------------------------------------- retrieval
def score_notes(question, notes):
    terms = set(words(question))
    # light stemming so "roasts" matches "roast", "suppliers" matches "supplier"
    terms |= {t[:-1] for t in terms if t.endswith("s") and len(t) > 3}
    scored = []
    for n in notes:
        s = 0
        for t in terms:
            if t in n["_title_words"] or any(w.startswith(t) for w in n["_title_words"]):
                s += TITLE_WEIGHT
            hits = len(re.findall(r"\b" + re.escape(t), n["_body"]))
            s += min(hits, BODY_CAP)
        if s > 0:
            scored.append((s, n["id"]))
    scored.sort(key=lambda x: (-x[0], x[1]))
    return [i for _, i in scored[:TOP_K]]


def notes_block(ids, notes):
    parts = []
    for i in ids:
        n = notes[i]
        parts.append(f'<note id="{i}" title="{n["label"]}" group="{n["group"]}">\n{n["text"].strip()}\n</note>')
    return "\n\n".join(parts)


# ---------------------------------------------------------------- captures ("remember that ...")
REMEMBER_PREFIX = re.compile(r"^\s*(?:please\s+)?remember\s+that\b[\s,:;-]*", re.I)
WINDOWS_RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}
TITLE_SKIP = {"the", "a", "an", "that", "this", "our", "my", "we", "i"}
TITLE_TAIL_SKIP = {"in", "on", "at", "to", "of", "for", "by", "and", "or", "the", "a", "an", "with", "from", "is", "be", "should", "will"}


def notes_dir():
    """The folder build.py indexed (data/meta.json), else ./notes."""
    try:
        with open(build.META_JSON, encoding="utf-8") as f:
            d = json.load(f).get("notes_dir") or "notes"
    except (OSError, ValueError):
        d = "notes"
    return d if os.path.isabs(d) else os.path.join(ROOT, d)


def capture_title(text):
    ws = re.findall(r"[A-Za-z0-9][A-Za-z0-9'\-]*", text)
    while ws and ws[0].lower() in TITLE_SKIP:
        ws = ws[1:]
    ws = ws[:6]
    while len(ws) > 1 and ws[-1].lower() in TITLE_TAIL_SKIP:   # no "... Again In"
        ws = ws[:-1]
    title = " ".join(w if any(c.isupper() for c in w[1:]) else w[:1].upper() + w[1:] for w in ws)
    title = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", title).strip(" .")[:60].strip(" .")
    if not title:
        title = "Capture"
    if title.lower() in WINDOWS_RESERVED:
        title += " note"
    return title


def why(e):
    """A plain-English reason for a failed capture, for saying out loud."""
    if isinstance(e, OSError) and e.strerror:
        where = f" at {e.filename}" if e.filename else ""
        return f"{e.strerror.lower()}{where}"
    return str(e) or type(e).__name__


def unique_path(folder, title):
    path, n = os.path.join(folder, title + ".md"), 2
    while os.path.exists(path):
        path, n = os.path.join(folder, f"{title} {n}.md"), n + 1
    return path


# ---------------------------------------------------------------- the brain
class Brain:
    def __init__(self, notes):
        self.notes = notes
        self.history = deque(maxlen=HISTORY_TURNS)   # (question, answer) pairs
        self.last_ids = []
        self.lock = threading.Lock()

    def ask(self, question):
        cfg = load_config()   # re-read each time so a pasted key works without a restart
        key = str(cfg.get("anthropic_api_key", "")).strip()
        if not key or key == PLACEHOLDER_KEY:
            return 503, {"error": "No API key yet. Open config.json in the project folder, replace "
                                  "PUT-YOUR-KEY-HERE with your Anthropic API key, save, and ask again."}
        try:
            import anthropic
        except ImportError:
            return 500, {"error": "The anthropic package isn't installed. Run: pip install anthropic"}

        with self.lock:
            ids = score_notes(question, self.notes)
            if not ids and self.history:
                ids = list(self.last_ids)   # follow-up like "and what about the second one?"

            messages = []
            for q, a in self.history:
                messages.append({"role": "user", "content": q})
                messages.append({"role": "assistant", "content": a})
            context = notes_block(ids, self.notes) if ids else "(no notes matched this question)"
            messages.append({"role": "user", "content": f"<notes>\n{context}\n</notes>\n\nQuestion: {question}"})

            client = anthropic.Anthropic(api_key=key)
            try:
                parsed, stop = self._call(client, cfg["model"], messages, CHAT_MAX_TOKENS)
                if parsed is None and stop != "refusal":
                    parsed, stop = self._call(client, cfg["model"], messages, RETRY_MAX_TOKENS)
            except anthropic.AuthenticationError:
                return 401, {"error": "Anthropic rejected the API key in config.json. Check it and try again."}
            except anthropic.PermissionDeniedError:
                return 403, {"error": "This API key can't use that model. Check the model in config.json."}
            except anthropic.NotFoundError:
                return 400, {"error": f"Model not found: {cfg['model']}. Check the model in config.json."}
            except anthropic.RateLimitError:
                return 429, {"error": "Rate limited by Anthropic. Wait a moment and try again."}
            except anthropic.APIStatusError as e:
                return 502, {"error": f"Anthropic API error ({e.status_code}): {getattr(e, 'message', str(e))}"}
            except anthropic.APIConnectionError:
                return 502, {"error": "Couldn't reach the Anthropic API. Check your internet connection."}

            if stop == "refusal":
                return 200, {"answer": "The model declined to answer that one.", "nodes": [], "intent": "none"}
            if parsed is None:
                return 502, {"error": "The model returned an empty answer twice. Try rephrasing."}

            answer = str(parsed.get("answer", "")).strip()
            intent = parsed.get("intent")
            if intent not in ("notes", "small_talk", "not_covered"):
                intent = "notes" if parsed.get("sources") else "not_covered"
            # Decide "was this about the notes?" BEFORE anything can move the camera:
            # only a real notes answer may name source nodes. Small talk always returns none.
            used = []
            if intent == "notes":
                used = [i for i in parsed.get("sources", []) if isinstance(i, int) and i in ids]
                used = list(dict.fromkeys(used))   # keep the model's order: top source first
                if not used:
                    intent = "not_covered"
            self.history.append((question, answer))
            if used:
                self.last_ids = used
            return 200, {"answer": answer, "nodes": used, "intent": intent}

    def remember(self, raw):
        """Write a capture to <notes>/captures/, then index and link it live (no build.py run)."""
        text = REMEMBER_PREFIX.sub("", raw).strip()
        if not text:
            return 400, {"ok": False, "error": "empty",
                         "message": CAPTURE_FAILED.format(reason="there was nothing after 'remember that'")}
        text = text[0].upper() + text[1:]
        if not text.endswith((".", "!", "?")):
            text += "."

        with self.lock:
            # 1. Write the file, and read it back to prove it landed.
            try:
                base = notes_dir()
                if not os.path.isdir(base):
                    raise FileNotFoundError(f"the notes folder {base} doesn't exist")
                folder = os.path.join(base, "captures")
                os.makedirs(folder, exist_ok=True)
                title = capture_title(text)
                path = unique_path(folder, title)
                content = f"# {title}\n\nDate: {datetime.date.today().isoformat()}\n\n{text}\n"
                with open(path, "x", encoding="utf-8", newline="\n") as f:
                    f.write(content)
                with open(path, encoding="utf-8") as f:
                    if f.read() != content:
                        raise OSError("the file didn't read back the same")
            except Exception as e:
                reason = why(e)
                return 500, {"ok": False, "error": repr(e), "message": CAPTURE_FAILED.format(reason=reason)}

            # 2. Index it: same rules as build.py, so /chat can find it in the very next question.
            idx = len(self.notes)
            try:
                node, rec = build.read_note(path, base, idx)
                rec["_title_words"] = set(words(rec["label"]))
                rec["_body"] = rec["text"].lower()
                self.notes.append(rec)
                links = build.compute_links(self.notes)
                nodes = [{"id": r["id"], "label": r["label"], "group": r["group"],
                          "excerpt": build.make_excerpt(r["text"])} for r in self.notes]
                build.write_outputs(nodes, links, self.notes, base)   # survives a page reload
            except Exception as e:
                if len(self.notes) > idx:
                    del self.notes[idx:]
                reason = why(e)
                return 500, {"ok": False, "error": repr(e), "path": path,
                             "message": CAPTURE_NOT_INDEXED.format(reason=reason)}

            new_links = [l for l in links if idx in (l["source"], l["target"])]
            linked = {l["source"] if l["target"] == idx else l["target"] for l in new_links}
            ranked = [i for i in score_notes(text, self.notes[:idx])]
            related = next((i for i in ranked if i in linked), None)
            if related is None:
                related = next(iter(sorted(linked)), None) if linked else (ranked[0] if ranked else None)
            return 200, {"ok": True, "node": node, "links": new_links, "related": related,
                         "path": os.path.relpath(path, ROOT),
                         "message": random.choice(CAPTURE_CONFIRMATIONS).format(title=rec["label"])}

    def _call(self, client, model, messages, max_tokens):
        # Thinking is always on for this model: never send a thinking-disabled setting and
        # never force a tool choice. Effort is set per route in output_config.
        resp = client.beta.messages.create(
            model=model,
            max_tokens=max_tokens,
            system=SYSTEM_PROMPT,
            messages=messages,
            output_config={"effort": CHAT_EFFORT,
                           "format": {"type": "json_schema", "schema": ANSWER_SCHEMA}},
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",   # if a safety classifier declines, the API retries on a fallback model
        )
        if resp.stop_reason == "refusal":
            return None, "refusal"
        text = "".join(b.text for b in resp.content if getattr(b, "type", "") == "text").strip()
        if not text:
            return None, resp.stop_reason
        try:
            return json.loads(text), resp.stop_reason
        except json.JSONDecodeError:
            return {"intent": "not_covered", "answer": text, "sources": []}, resp.stop_reason


# ---------------------------------------------------------------- HTTP
class Handler(SimpleHTTPRequestHandler):
    brain = None

    def list_directory(self, path):          # no directory listings
        self.send_error(404)
        return None

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        super().end_headers()

    def do_GET(self):
        if self.path.split("?")[0] == "/persona":
            return self._json(200, {"greeting": BOOT_GREETING})
        return super().do_GET()

    def do_POST(self):
        route = self.path.split("?")[0]
        if route == "/remember":
            return self._remember()
        if route != "/chat":
            return self._json(404, {"error": "Not found"})
        try:
            length = int(self.headers.get("Content-Length", 0))
            if length > 20000:
                return self._json(413, {"error": "Question too long"})
            body = json.loads(self.rfile.read(length) or b"{}")
            question = str(body.get("question", "")).strip()
        except (ValueError, json.JSONDecodeError):
            return self._json(400, {"error": "Send JSON like {\"question\": \"...\"}"})
        if not question:
            return self._json(400, {"error": "Ask a question first."})
        try:
            status, payload = self.brain.ask(question[:2000])
        except Exception as e:   # never crash the server on one bad request
            self.log_error("chat failed: %r", e)
            status, payload = 500, {"error": f"Unexpected server error: {type(e).__name__}"}
        self._json(status, payload)

    def _remember(self):
        try:
            length = int(self.headers.get("Content-Length", 0))
            if length > 20000:
                return self._json(413, {"ok": False, "error": "Too long",
                                        "message": CAPTURE_FAILED.format(reason="it was far too long")})
            body = json.loads(self.rfile.read(length) or b"{}")
            text = str(body.get("text", ""))
        except (ValueError, json.JSONDecodeError):
            return self._json(400, {"ok": False, "error": "Bad JSON",
                                    "message": CAPTURE_FAILED.format(reason="the request was garbled")})
        try:
            status, payload = self.brain.remember(text)
        except Exception as e:   # never fail quietly
            self.log_error("remember failed: %r", e)
            status, payload = 500, {"ok": False, "error": repr(e),
                                    "message": CAPTURE_FAILED.format(reason="something unexpected went wrong")}
        self._json(status, payload)

    def _json(self, status, payload):
        data = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def main():
    load_config()   # creates config.json with the placeholder if it's missing
    Handler.brain = Brain(load_notes())
    server = ThreadingHTTPServer((HOST, PORT), partial(Handler, directory=VIEWER_DIR))
    print(f"Knowledge Galaxy running at http://{HOST}:{PORT}  (Ctrl+C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
