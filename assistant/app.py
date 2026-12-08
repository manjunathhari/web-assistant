"""Website assistant server.

    python -m assistant.app                 (http://0.0.0.0:4800 by default; set HOST / PORT)

Public (what visitors' browsers use):
    GET  /widget.js      the orb. The site owner adds one <script> tag to their website.
    GET  /api/config     greeting and appointment details for the orb
    POST /api/ask        a visitor's question -> spoken answer
    GET  /api/graph      dots and links drawn inside the orb (page titles only, no note text)
    POST /api/speak      a piece of an answer -> WAV in Emma's Kokoro voice (when the voice
                         service is set up with VOICE_URL; otherwise the orb uses the browser's voice)

Behind the admin login (/admin): settings and API keys, the pages table, notes
(review, edit, delete, add), file uploads, update schedule and "Update now",
a test chat, and the Knowledge Galaxy view.
"""
import contextlib
import json
import os
import queue
import re
import threading
import time
import urllib.parse
from collections import defaultdict, deque

from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import (FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response,
                               StreamingResponse)

from . import auth, brain, db, entities, notes, questions, topics, updater, vectors, voice

HERE = os.path.dirname(os.path.abspath(__file__))
STATIC = os.path.join(HERE, "static")
VIEWER_DIR = os.path.join(db.ROOT, "viewer")
ASK_PER_MINUTE = 20
MAX_REQUEST = 1_000_000            # bytes, any request except uploads
MAX_UPLOAD_REQUEST = 105_000_000   # a few files of up to 20 MB each
SECURE_COOKIES = os.environ.get("SECURE_COOKIES", "auto")   # auto | 1 | 0



@contextlib.asynccontextmanager
async def lifespan(_app):
    startup()
    yield


app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
_ask_hits = defaultdict(deque)
_speak_hits = defaultdict(deque)
SPEAK_PER_MINUTE = 120   # an answer is spoken in several pieces
_ask_lock = threading.Lock()


def client_ip(request):
    fwd = request.headers.get("x-forwarded-for", "")
    return fwd.split(",")[0].strip() if fwd and os.environ.get("TRUST_PROXY") == "1" else (request.client.host if request.client else "?")


# ---------------------------------------------------------------- CORS for the orb
def allowed_origins():
    s = db.get_settings()
    out = set()
    for u in db.site_urls(s) + s["allowed_origins"].split(","):
        u = u.strip()
        if not u:
            continue
        if "://" not in u:
            u = "https://" + u
        p = urllib.parse.urlsplit(u)
        host = p.netloc.lower()
        out.add(f"{p.scheme}://{host}")
        bare = host.removeprefix("www.")
        out.add(f"{p.scheme}://{bare}")
        out.add(f"{p.scheme}://www.{bare}")
    return out


@app.middleware("http")
async def security(request: Request, call_next):
    path = request.url.path
    origin = request.headers.get("origin")
    try:
        size = int(request.headers.get("content-length") or 0)
    except ValueError:
        return JSONResponse({"error": "Bad Content-Length"}, status_code=400)
    if size > (MAX_UPLOAD_REQUEST if path == "/admin/api/upload" else MAX_REQUEST):
        return JSONResponse({"error": "Request too large"}, status_code=413)
    is_api = path.startswith("/api/")
    if request.method == "OPTIONS" and is_api:
        resp = PlainTextResponse("", status_code=204)
    else:
        if path.startswith("/admin/api/") and request.method not in ("GET", "HEAD"):
            # Admin writes need a custom header: other websites can't send it (CSRF guard).
            if request.headers.get("x-admin") != "1":
                return JSONResponse({"error": "Missing admin header"}, status_code=403)
        resp = await call_next(request)
    if is_api and origin and path in ("/api/config", "/api/graph") and origin not in allowed_origins():
        resp.headers["Access-Control-Allow-Origin"] = "*"   # public, read-only
    elif is_api and origin and origin not in allowed_origins() and request.method == "OPTIONS":
        print(f"Refused orb request from {origin[:100]}: add it in Settings to allow it", flush=True)
    if is_api and origin and origin in allowed_origins():
        resp.headers["Access-Control-Allow-Origin"] = origin
        resp.headers["Vary"] = "Origin"
        resp.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
        resp.headers["Access-Control-Allow-Headers"] = "Content-Type"
        resp.headers["Access-Control-Max-Age"] = "600"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    if request.url.scheme == "https":
        resp.headers["Strict-Transport-Security"] = "max-age=31536000"
    if path.startswith("/admin"):
        resp.headers["Cache-Control"] = "no-store"
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["Referrer-Policy"] = "no-referrer"
        resp.headers["Content-Security-Policy"] = ADMIN_CSP
    return resp


# Admin pages may only load and talk to this server; nothing can frame them.
ADMIN_CSP = ("default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
             "img-src 'self' data:; media-src 'self' blob:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")


# ---------------------------------------------------------------- public: the orb
@app.get("/", response_class=PlainTextResponse)
def root():
    return "Website assistant is running."


@app.get("/widget.js")
def widget():
    return FileResponse(os.path.join(STATIC, "widget.js"), media_type="application/javascript; charset=utf-8",
                        headers={"Cache-Control": "no-cache"})   # browsers check for a new orb on every page load


@app.get("/api/config")
def public_config():
    s = db.get_settings()
    return {"name": s["assistant_name"], "greeting": s["greeting"],
            "appointment_text": s["appointment_text"], "appointment_url": s["appointment_url"],
            "voice": "kokoro" if voice.enabled(s) else "browser"}


@app.get("/api/graph")
def public_graph():
    return JSONResponse(notes.orb_graph(), headers={"Cache-Control": "public, max-age=300"})


def rate_limited(ip, hits=_ask_hits, per_minute=ASK_PER_MINUTE):
    now = time.time()
    with _ask_lock:
        if len(hits) > 10000:   # forget idle visitors so memory can't grow without limit
            for k in [k for k, q in hits.items() if not q or now - q[-1] > 60]:
                del hits[k]
        q = hits[ip]
        while q and now - q[0] > 60:
            q.popleft()
        if len(q) >= per_minute:
            return True
        q.append(now)
        return False


def appointment_card(s):
    """The Appointment Phone Card (the number as the owner wrote it, plus Call and WhatsApp links)
    and the Book Online Card (the owner's booking sites). Either part is left out when not set."""
    card = {"online": brain.book_links(s)}
    phone = brain.phone_digits(s.get("appointment_phone"))
    if phone:
        wa = brain.phone_digits(s.get("appointment_whatsapp")) or phone
        card.update({"phone": str(s.get("appointment_phone", "")).strip(), "tel": "tel:+" + phone,
                     "whatsapp": "https://wa.me/" + wa + "?text="
                                 + urllib.parse.quote("Hello, I would like to book an appointment.")})
    return card


def answer_question(body, log_unanswered=False, on_text=None):
    question = str((body or {}).get("question", "")).strip()[:1000]
    if not question:
        raise HTTPException(400, "Ask a question first.")
    s = db.get_settings()
    try:
        hist = (body or {}).get("history")
        result = brain.ask(question, hist, on_text=on_text) if on_text else brain.ask(question, hist)
    except brain.BrainError as e:
        print(f"[assistant] setup problem: {e}")
        result = {"answer": "Sorry, I can't answer right now. " + s["appointment_text"],
                  "intent": "not_covered", "sources": [], "setup_error": str(e)}
    phone = brain.can_book(s)
    if result["intent"] in ("not_covered", "small_talk") and phone and brain.APPOINTMENT_ASK.search(question):
        result["intent"] = "appointment"   # the visitor asked for one, so show the card
    if result["intent"] == "appointment" and not phone:
        result["intent"] = "not_covered"   # no number or booking site set: offer the booking link instead
    if result["intent"] == "appointment":
        result["sources"] = []
        result["path"] = None
        result["appointment_card"] = appointment_card(s)
    if result["intent"] == "not_covered":
        result["appointment_text"] = s["appointment_text"]
        result["appointment_url"] = s["appointment_url"]
        if (s["appointment_text"] and s["appointment_text"] not in result["answer"]
                and "appointment" not in result["answer"].lower()):   # the answer already offers one
            result["answer"] = result["answer"].rstrip() + " " + s["appointment_text"]
        if log_unanswered and "setup_error" not in result:
            questions.log(question)   # for the owner's list in Admin > Learning
    return result


@app.post("/api/voice-log")
async def voice_log(request: Request):
    """The orb reports its voice events (names only, never what was said) for debugging."""
    if rate_limited(client_ip(request)):
        return JSONResponse({"ok": False}, status_code=429)
    try:
        body = await request.json()
    except Exception:
        return {"ok": False}
    clean = lambda v, n: re.sub(r"[^\w@:.=;,/() +-]", "", str(v or ""))[:n]
    print(f"voice {clean(body.get('page'), 80)} | {clean(body.get('events'), 1500)} | {clean(body.get('ua'), 160)}", flush=True)
    return {"ok": True}


async def speak_response(text, name, speed):
    try:
        wav = await run_in_threadpool(voice.speak, text, name, speed)
    except voice.VoiceError as e:
        print(f"[assistant] voice: {e}", flush=True)
        return JSONResponse({"error": "The voice is unavailable."}, status_code=503)
    if not wav:
        return Response(status_code=204)
    return Response(wav, media_type="audio/wav", headers={"Cache-Control": "no-store"})


@app.post("/api/speak")
async def speak(request: Request):
    """One piece of an answer (a sentence or two) in Emma's voice. The orb asks for each piece
    while the one before plays; if this fails it carries on with the browser's own voice."""
    if rate_limited(client_ip(request), _speak_hits, SPEAK_PER_MINUTE):
        return JSONResponse({"error": "Too many requests. Please wait a minute."}, status_code=429)
    s = db.get_settings()
    if not voice.enabled(s):
        return JSONResponse({"error": "The server voice is off."}, status_code=404)
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(400, "Send JSON like {\"text\": \"...\"}")
    text = str((body or {}).get("text", ""))[:voice.MAX_TEXT]
    return await speak_response(text, s["voice_name"], s["voice_speed"])


@app.post("/api/ask")
async def ask(request: Request):
    if rate_limited(client_ip(request)):
        return JSONResponse({"error": "Too many questions. Please wait a minute."}, status_code=429)
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(400, "Send JSON like {\"question\": \"...\"}")
    # In a worker thread: a slow local model must not stop the server answering anyone else
    # (or its health check, which made Traefik drop it and the admin page get 404s).
    result = await run_in_threadpool(answer_question, body, True)
    result.pop("setup_error", None)   # visitors never see setup details
    result.pop("facts", None)         # nor the entity graph's AI-read relation lines
    return result


# A sentence ends at . ! or ? followed by a space, but not after "Dr." and the like.
_SENTENCE_END = re.compile(r"[.!?][\"')\]]*(?=\s)")
_NOT_AN_END = re.compile(r"\b(?:dr|mr|mrs|ms|st|prof|vs|e\.g|i\.e|no)\.$", re.I)


def whole_sentences(text, start):
    """Where the last whole sentence after `start` ends (start if none has ended yet)."""
    end = start
    for m in _SENTENCE_END.finditer(text, start):
        if not _NOT_AN_END.search(text[:m.end()]):
            end = m.end()
    return end


def rest_after(answer, said):
    """What is left to speak of the final answer once `said` has been spoken."""
    if not said:
        return answer
    if answer.startswith(said):
        return answer[len(said):].strip()
    tail = said.strip()[-25:]
    at = answer.find(tail) if tail else -1
    return answer[at + len(tail):].strip() if at >= 0 else answer


@app.post("/api/ask-stream")
async def ask_stream(request: Request):
    """Like /api/ask, but as lines of JSON: {"say": "..."} for each sentence as soon as the model has
    written it (local model only), then {"done": result, "rest": what is left to speak}."""
    if rate_limited(client_ip(request)):
        return JSONResponse({"error": "Too many questions. Please wait a minute."}, status_code=429)
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(400, "Send JSON like {\"question\": \"...\"}")
    if not str((body or {}).get("question", "")).strip():
        raise HTTPException(400, "Ask a question first.")
    q, said = queue.Queue(), {"text": ""}

    def on_text(so_far):
        so_far = brain.trim_opener(so_far)
        start = len(said["text"])
        if not so_far.startswith(said["text"]):
            return   # the opener was trimmed after a sentence went out: wait for the final answer
        end = whole_sentences(so_far, start)
        if end > start:
            said["text"] = so_far[:end]
            q.put(("say", so_far[start:end].strip()))

    def work():
        try:
            result = answer_question(body, log_unanswered=True, on_text=on_text)
            result.pop("setup_error", None)
            result.pop("facts", None)
        except HTTPException as e:
            result = {"error": e.detail}
        except Exception as e:   # never leave the visitor waiting on an open line
            print(f"[assistant] ask-stream failed: {type(e).__name__}: {e}", flush=True)
            result = {"error": "Sorry, something went wrong."}
        q.put(("done", result))
    threading.Thread(target=work, daemon=True).start()

    async def lines():
        while True:
            kind, item = await run_in_threadpool(q.get)
            if kind == "say":
                yield json.dumps({"say": item}) + "\n"
                continue
            rest = rest_after(item.get("answer", ""), said["text"]) if "answer" in item else ""
            yield json.dumps({"done": item, "rest": rest}) + "\n"
            return
    return StreamingResponse(lines(), media_type="application/x-ndjson",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


# ---------------------------------------------------------------- admin: login
def current_admin(request):
    return auth.read_session(request.cookies.get(auth.COOKIE))


def require_admin(request):
    user = current_admin(request)
    if not user:
        raise HTTPException(401, "Please log in")
    return user


def page(name):
    with open(os.path.join(STATIC, name), encoding="utf-8") as f:
        return HTMLResponse(f.read())


@app.get("/admin")
@app.get("/admin/")
def admin_home(request: Request):
    if not auth.has_admin():
        return RedirectResponse("/admin/setup", status_code=303)
    if not current_admin(request):
        return RedirectResponse("/admin/login", status_code=303)
    return page("admin.html")


@app.get("/admin/login")
def login_page():
    return page("login.html")


@app.get("/admin/setup")
def setup_page():
    if auth.has_admin():
        return RedirectResponse("/admin/login", status_code=303)
    auth.setup_code()
    return page("setup.html")


def set_cookie(resp, request, token):
    secure = request.url.scheme == "https" if SECURE_COOKIES == "auto" else SECURE_COOKIES == "1"
    resp.set_cookie(auth.COOKIE, token, httponly=True, samesite="strict", secure=secure,
                    max_age=auth.SESSION_HOURS * 3600, path="/admin")


@app.post("/admin/api/setup")
async def do_setup(request: Request):
    if auth.has_admin():
        raise HTTPException(400, "An admin already exists. Log in instead.")
    b = await request.json()
    user, pw, code = str(b.get("username", "")).strip(), str(b.get("password", "")), str(b.get("code", ""))
    ip = client_ip(request)
    if auth.locked_out(ip):
        raise HTTPException(429, "Too many tries. Wait 15 minutes.")
    if not auth.use_setup_code(code):
        auth.note_failure(ip)
        raise HTTPException(403, "Wrong setup code. It's in the server window and in data/setup-code.txt.")
    if not user or len(pw) < 10:
        raise HTTPException(400, "Pick a username and a password of at least 10 characters.")
    auth.create_admin(user, pw)
    auth.clear_setup_code()
    resp = JSONResponse({"ok": True})
    set_cookie(resp, request, auth.make_session(user))
    return resp


@app.post("/admin/api/login")
async def do_login(request: Request):
    ip = client_ip(request)
    if auth.locked_out(ip):
        raise HTTPException(429, "Too many failed logins. Wait 15 minutes.")
    b = await request.json()
    user, pw = str(b.get("username", "")).strip(), str(b.get("password", ""))
    if not auth.verify(user, pw):
        auth.note_failure(ip)
        raise HTTPException(401, "Wrong username or password.")
    auth.note_success(ip)
    resp = JSONResponse({"ok": True})
    set_cookie(resp, request, auth.make_session(user))
    return resp


@app.post("/admin/api/logout")
def do_logout():
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(auth.COOKIE, path="/admin")
    return resp


@app.post("/admin/api/password")
async def change_password(request: Request):
    user = require_admin(request)
    b = await request.json()
    if not auth.verify(user, str(b.get("current", ""))):
        raise HTTPException(403, "Current password is wrong.")
    new = str(b.get("new", ""))
    if len(new) < 10:
        raise HTTPException(400, "New password needs at least 10 characters.")
    auth.create_admin(user, new)   # this also ends every other session
    resp = JSONResponse({"ok": True})
    set_cookie(resp, request, auth.make_session(user))
    return resp


# ---------------------------------------------------------------- admin: settings
KEY_FIELDS = ("anthropic_api_key", "openai_api_key", "gemini_api_key", "vertex_api_key", "vertex_service_account",
              "local_api_key", "openrouter_api_key", "deepseek_api_key")
CHOICE_FIELDS = {
    "provider": set(brain.PROVIDERS),
    "anthropic_effort": set(brain.CLAUDE_EFFORTS),
    "openai_effort": set(brain.OPENAI_EFFORTS),
    "gemini_thinking": set(brain.GEMINI_THINKING),
    "vertex_thinking": set(brain.GEMINI_THINKING),
    "local_thinking": set(brain.LOCAL_THINKING),
    "deepseek_thinking": set(brain.DEEPSEEK_THINKING),
    "vertex_auth": {"api_key", "service_account"},
    "schedule_mode": {"manual", "daily", "weekly"},
    "voice_engine": {"kokoro", "browser"},
    "voice_name": set(voice.VOICES),
    "entity_graph": {"on", "off"},
}


def key_hint(field, value):
    """What the admin page may know about a saved key: that it exists, and its last 4 characters."""
    if not value:
        return ""
    return "saved" if field == "vertex_service_account" else "saved, ends …" + value[-4:]


@app.get("/admin/api/settings")
def get_settings(request: Request):
    require_admin(request)
    s = db.get_settings()
    out = {k: v for k, v in s.items() if k not in db.SECRET_SETTINGS}   # keys never leave the server
    out["key_hints"] = {k: key_hint(k, s[k]) for k in KEY_FIELDS}
    out["choices"] = brain.CHOICES
    out["env_locked"] = sorted(db.env_settings())   # fixed by the server's environment
    out["user"] = current_admin(request)
    return out


def check_service_account(raw):
    try:
        info = json.loads(raw)
    except ValueError:
        raise HTTPException(400, "The service account key must be the JSON file from Google Cloud.")
    if not isinstance(info, dict) or info.get("type") != "service_account" or "private_key" not in info:
        raise HTTPException(400, "That JSON isn't a Google Cloud service account key.")


@app.post("/admin/api/settings")
async def save_settings(request: Request):
    require_admin(request)
    b = await request.json()
    old = db.get_settings()
    values = {}
    for k, v in b.items():
        if k not in db.DEFAULT_SETTINGS or k in ("secret_key", "schedule_set_at"):
            continue
        v = str(v).strip()
        if k in KEY_FIELDS:
            if not v:
                continue   # blank = keep the saved key
            if len(v) > 20000:
                raise HTTPException(400, "That key is too long.")
            if k == "vertex_service_account":
                check_service_account(v)
        elif k in CHOICE_FIELDS and v not in CHOICE_FIELDS[k]:
            raise HTTPException(400, f"Unknown value for {k}.")
        elif k == "voice_speed" and not voice.valid_speed(v):
            raise HTTPException(400, f"Voice speed must be a number from {voice.MIN_SPEED} to {voice.MAX_SPEED}.")
        elif k == "local_notes" and not (v.isdigit() and 1 <= int(v) <= 12):
            raise HTTPException(400, "Notes per answer must be a number from 1 to 12.")
        elif k == "local_url" and v and not v.startswith(("http://", "https://")):
            raise HTTPException(400, "The local model address must start with http:// or https://")
        elif k == "summary_words":
            v = str(topics.word_limit(v))
        elif len(v) > (6000 if k == "assistant_instructions" else 2000):
            raise HTTPException(400, f"{k} is too long.")
        values[k] = v
    if any(values.get(k, old[k]) != old[k] for k in ("schedule_mode", "schedule_time", "schedule_weekday")):
        values["schedule_set_at"] = str(time.time())
    db.set_settings(values)
    return {"ok": True}


@app.post("/admin/api/clear-key")
async def clear_key(request: Request):
    require_admin(request)
    b = await request.json()
    if b.get("which") in KEY_FIELDS:
        db.set_settings({b["which"]: ""})
    return {"ok": True}


# ---------------------------------------------------------------- admin: updates
def ai_ready(s):
    return brain.ready(s)


@app.get("/admin/api/openrouter-models")
async def openrouter_models(request: Request):
    require_admin(request)
    s = db.get_settings()
    try:
        return {"models": await run_in_threadpool(brain.openrouter_models, s)}
    except brain.BrainError as e:
        raise HTTPException(502, str(brain.redact(e, [s[k] for k in db.SECRET_SETTINGS])))


@app.get("/admin/api/local-models")
async def local_models(request: Request):
    """The models the local Ollama server has, so the owner can pick one."""
    require_admin(request)
    s = db.get_settings()
    try:
        return {"models": await run_in_threadpool(brain.local_models, s)}
    except brain.BrainError as e:
        raise HTTPException(502, str(brain.redact(e, [s[k] for k in db.SECRET_SETTINGS])))


@app.get("/admin/api/status")
def status(request: Request):
    require_admin(request)
    s = db.get_settings()
    nxt = updater.next_due_time(s)
    return {
        "running": updater.is_running(),
        "progress": dict(updater.progress),
        "last_run": db.one("SELECT * FROM runs ORDER BY id DESC LIMIT 1"),
        "next_run": nxt.isoformat(timespec="minutes") if nxt else None,
        "counts": {
            "pages": db.one("SELECT count(*) AS n FROM pages")["n"],
            "notes": db.one("SELECT count(*) AS n FROM notes")["n"],
            "uploads": db.one("SELECT count(DISTINCT source_ref) AS n FROM notes WHERE source = 'upload'")["n"],
            "questions": questions.count_open(),
            "drafts": db.one("SELECT count(*) AS n FROM topics WHERE status = 'draft'")["n"],
        },
        "galaxy": os.path.exists(os.path.join(VIEWER_DIR, "index.html")),
        "ready": ai_ready(s),
    }


@app.post("/admin/api/update")
def update_now(request: Request):
    require_admin(request)
    if not db.site_urls():
        raise HTTPException(400, "Set the website address in Settings first.")
    if not updater.start_update("manual"):
        raise HTTPException(409, "An update is already running.")
    return {"ok": True}


@app.get("/admin/api/runs")
def runs(request: Request):
    require_admin(request)
    return db.query("SELECT * FROM runs ORDER BY id DESC LIMIT 30")


# ---------------------------------------------------------------- admin: pages & notes
@app.get("/admin/api/pages")
def pages(request: Request):
    require_admin(request)
    return db.query("SELECT p.id, p.url, p.title, p.status, p.error, p.excluded, p.fetched_at, length(p.text) AS chars, "
                    "n.id AS note_id FROM pages p LEFT JOIN notes n ON n.source = 'page' AND n.source_ref = p.url "
                    "ORDER BY p.url")


@app.post("/admin/api/pages/restore")
async def restore(request: Request):
    require_admin(request)
    b = await request.json()
    notes.restore_page(str(b.get("url", "")))
    return {"ok": True}


@app.get("/admin/api/notes")
def list_notes(request: Request, search: str = ""):
    require_admin(request)
    return notes.list_notes(search.strip())


@app.get("/admin/api/notes/{note_id}")
def get_note(request: Request, note_id: int):
    require_admin(request)
    n = notes.get_note(note_id)
    if not n:
        raise HTTPException(404, "Note not found")
    return n


@app.post("/admin/api/notes")
async def new_note(request: Request):
    require_admin(request)
    b = await request.json()
    return {"id": notes.add_note(b.get("title", ""), b.get("body", ""))}


@app.put("/admin/api/notes/{note_id}")
async def save_note(request: Request, note_id: int):
    require_admin(request)
    if not notes.get_note(note_id):
        raise HTTPException(404, "Note not found")
    b = await request.json()
    notes.edit_note(note_id, b.get("title", ""), b.get("body", ""))
    return {"ok": True}


@app.delete("/admin/api/notes/{note_id}")
def remove_note(request: Request, note_id: int):
    require_admin(request)
    if not notes.delete_note(note_id):
        raise HTTPException(404, "Note not found")
    return {"ok": True}


@app.post("/admin/api/upload")
async def upload(request: Request, files: list[UploadFile] = File(...)):
    require_admin(request)
    results = []
    for f in files:
        data = await f.read(notes.MAX_UPLOAD_BYTES + 1)
        try:
            ids = notes.add_upload(f.filename, data)
            results.append({"file": f.filename, "ok": True, "notes": len(ids)})
        except Exception as e:
            results.append({"file": f.filename, "ok": False, "error": str(e)})
    return {"results": results}


@app.post("/admin/api/rebuild-galaxy")
def rebuild_galaxy(request: Request):
    require_admin(request)
    return {"notes": notes.export_galaxy()}


@app.post("/admin/api/test-ask")
async def test_ask(request: Request):
    require_admin(request)
    result = await run_in_threadpool(answer_question, await request.json())
    if result["sources"]:
        result["source_titles"] = [notes.get_note(i)["title"] for i in result["sources"] if notes.get_note(i)]
    path = result.get("path")
    if path:   # the owner sees the whole path the answer took
        title = lambda i: (notes.get_note(i) or {}).get("title", f"note {i}")
        result["path_titles"] = {k: [title(i) for i in path[k]] for k in ("matched", "linked", "related", "also")}
        result["path_titles"]["matched"] = [f"{title(i)} ({path['by'].get(str(i), '')})" for i in path["matched"]]
        result["path_titles"]["topic"] = path["topic"]["title"] if path["topic"] else ""
        result["path_titles"]["facts"] = result.pop("facts", [])
    return result


# ---------------------------------------------------------------- admin: learning
def note_titles(ids):
    if not ids:
        return []
    rows = {r["id"]: r["title"] for r in db.query(
        f"SELECT id, title FROM notes WHERE id IN ({','.join('?' * len(ids))})", ids)}
    return [{"id": i, "title": rows[i]} for i in ids if i in rows]


@app.get("/admin/api/learning")
def learning(request: Request):
    require_admin(request)
    return {"questions": questions.open_questions(),
            "topics": [{**t, "notes": note_titles(t["note_ids"])} for t in topics.all_topics()],
            "drafting": topics.is_running() or updater.is_running(),
            "summary_words": topics.word_limit(db.get_settings().get("summary_words")),
            "last": topics.status.get("last", ""),
            "entities": {**entities.counts(), "reading": entities.is_running(),
                         "on": db.get_settings().get("entity_graph", "on") == "on",
                         "last": entities.status.get("last", ""), "list": entities.top()}}


@app.get("/admin/api/entities/{eid}")
def entity_relations(request: Request, eid: int):
    require_admin(request)
    return {"relations": [{"from": r["f"], "kind": entities.KIND_WORDS.get(r["kind"], r["kind"]), "to": r["t"]}
                          for r in entities.relations_of(eid)],
            "notes": note_titles([r["note_id"] for r in db.query(
                "SELECT note_id FROM entity_mentions WHERE entity_id = ? ORDER BY note_id LIMIT 20", (eid,))])}


@app.post("/admin/api/entities/read")
def entities_read(request: Request):
    """Read more notes for the entity graph now (the rest of a first run, without a site update)."""
    require_admin(request)
    if not ai_ready(db.get_settings()):
        raise HTTPException(400, "Set up the AI connection in Settings first.")
    if updater.is_running() or not entities.start():
        raise HTTPException(409, "Notes are already being read.")
    return {"ok": True}


@app.delete("/admin/api/entities/{eid}")
def entity_delete(request: Request, eid: int):
    require_admin(request)
    if not db.one("SELECT id FROM entities WHERE id = ?", (eid,)):
        raise HTTPException(404, "Entity not found")
    entities.block(eid)
    return {"ok": True}


@app.post("/admin/api/questions/{qid}/note")
def question_to_note(request: Request, qid: int):
    """Start a note for a question Emma couldn't answer; the owner writes the answer in it."""
    require_admin(request)
    q = questions.get(qid)
    if not q:
        raise HTTPException(404, "Question not found")
    nid = notes.add_note(q["question"], "")
    questions.mark(qid, "noted", nid)
    return {"id": nid}


@app.post("/admin/api/questions/{qid}/dismiss")
def question_dismiss(request: Request, qid: int):
    require_admin(request)
    if not questions.get(qid):
        raise HTTPException(404, "Question not found")
    questions.mark(qid, "dismissed")
    return {"ok": True}


@app.post("/admin/api/topics/draft")
def topics_draft(request: Request):
    require_admin(request)
    if not ai_ready(db.get_settings()):
        raise HTTPException(400, "Set up the AI connection in Settings first.")
    if updater.is_running() or not topics.start():
        raise HTTPException(409, "Summaries are already being drafted.")
    return {"ok": True}


def topic_or_404(topic_id):
    t = topics.get(topic_id)
    if not t:
        raise HTTPException(404, "Summary not found")
    return t


@app.post("/admin/api/topics/ask")
async def topics_ask(request: Request):
    """The owner names a topic and a length; the AI drafts a summary on it for review."""
    require_admin(request)
    if not ai_ready(db.get_settings()):
        raise HTTPException(400, "Set up the AI connection in Settings first.")
    b = await request.json()
    try:
        tid = await run_in_threadpool(topics.ask, b.get("topic", ""), b.get("words", 0))
    except ValueError as e:
        raise HTTPException(400, str(e))
    except brain.BrainError as e:
        raise HTTPException(502, str(e))
    return {"id": tid}


def rebuild_galaxy_quietly():
    try:
        notes.export_galaxy()   # approved summaries are part of the admin galaxy too
    except Exception as e:
        print(f"[assistant] galaxy export failed: {e}", flush=True)


@app.post("/admin/api/topics/{topic_id}/approve")
async def topic_approve(request: Request, topic_id: int):
    require_admin(request)
    topic_or_404(topic_id)
    b = await request.json()
    topics.approve(topic_id, bool(b.get("approved", True)))
    rebuild_galaxy_quietly()
    return {"ok": True}


@app.put("/admin/api/topics/{topic_id}")
async def topic_save(request: Request, topic_id: int):
    require_admin(request)
    topic_or_404(topic_id)
    b = await request.json()
    topics.edit(topic_id, b.get("title", ""), b.get("body", ""))
    return {"ok": True}


@app.delete("/admin/api/topics/{topic_id}")
def topic_delete(request: Request, topic_id: int):
    require_admin(request)
    topic_or_404(topic_id)
    topics.delete(topic_id)
    rebuild_galaxy_quietly()
    return {"ok": True}


@app.post("/admin/api/voice-test")
async def voice_test(request: Request):
    """Hear a voice before saving it."""
    require_admin(request)
    b = await request.json()
    name = str(b.get("voice_name", ""))
    speed = str(b.get("voice_speed", ""))
    if name not in voice.VOICES or not voice.valid_speed(speed):
        raise HTTPException(400, "Pick a voice and a speed first.")
    if not voice.VOICE_URL:
        raise HTTPException(400, "The voice service isn't set up on this server (VOICE_URL).")
    s = db.get_settings()
    text = str(b.get("text") or s["greeting"])[:voice.MAX_TEXT]
    return await speak_response(text, name, speed)


@app.get("/admin/preview")
def preview(request: Request):
    if not current_admin(request):
        return RedirectResponse("/admin/login", status_code=303)
    return page("preview.html")


@app.get("/admin/galaxy/{path:path}")
def galaxy(request: Request, path: str):
    if not current_admin(request):
        return RedirectResponse("/admin/login", status_code=303)
    path = path or "index.html"
    full = os.path.realpath(os.path.join(VIEWER_DIR, path))
    if not full.startswith(os.path.realpath(VIEWER_DIR) + os.sep) or not os.path.isfile(full):
        raise HTTPException(404, "Galaxy viewer not found. Add viewer/index.html from Knowledge Galaxy.")
    return FileResponse(full)


# ---------------------------------------------------------------- start
def startup():
    os.umask(0o077)   # files this server creates (database, keys, notes) are private to its user
    db.connect()
    db.encrypt_old_secrets()
    db.apply_persona_once()
    db.upgrade_default_prompt()
    auth.secret_key()
    code = auth.setup_code()
    if code:
        print(f"\n  First start: open /admin and use setup code {code}\n  (also saved in {auth.SETUP_CODE_PATH})\n")
    updater.mark_interrupted_runs()
    vectors.refresh_in_background()   # meaning search: embed any notes that changed while it was off
    if os.environ.get("NO_SCHEDULER") != "1":
        updater.start_scheduler()
        s = db.get_settings()
        if db.site_urls(s) and not db.one("SELECT 1 x FROM pages WHERE status = 'ok' LIMIT 1"):
            updater.start_update("first-start")   # the site was set but never read: read it now


def main():
    import uvicorn
    uvicorn.run(app, host=os.environ.get("HOST", "0.0.0.0"), port=int(os.environ.get("PORT", "4800")),
                proxy_headers=os.environ.get("TRUST_PROXY") == "1")


if __name__ == "__main__":
    main()
