"""SQLite storage: pages, notes, settings, update runs, admin users.

One file (data/assistant.db by default, or $ASSISTANT_DB). Standard library only.
"""
import os
import re
import sqlite3
import threading
import time

# Where data/, notes/ and viewer/ live. The Windows .exe sets ASSISTANT_HOME to its own folder.
ROOT = os.environ.get("ASSISTANT_HOME") or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB_PATH = os.environ.get("ASSISTANT_DB", os.path.join(ROOT, "data", "assistant.db"))

SCHEMA = """
CREATE TABLE IF NOT EXISTS pages (
    id          INTEGER PRIMARY KEY,
    url         TEXT UNIQUE NOT NULL,
    title       TEXT NOT NULL DEFAULT '',
    text        TEXT NOT NULL DEFAULT '',
    status      TEXT NOT NULL DEFAULT 'ok',     -- ok | error | skipped
    error       TEXT NOT NULL DEFAULT '',
    excluded    INTEGER NOT NULL DEFAULT 0,     -- owner deleted its note: don't recreate it
    fetched_at  REAL NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS notes (
    id          INTEGER PRIMARY KEY,
    source      TEXT NOT NULL,                  -- page | upload | manual
    source_ref  TEXT NOT NULL DEFAULT '',       -- page url or uploaded file name
    title       TEXT NOT NULL,
    body        TEXT NOT NULL,
    edited      INTEGER NOT NULL DEFAULT 0,     -- owner edited it: updates won't overwrite it
    updated_at  REAL NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS notes_page_ref ON notes(source_ref) WHERE source = 'page';
CREATE TABLE IF NOT EXISTS page_links (            -- same-site links found in a page's content
    from_url  TEXT NOT NULL,
    to_url    TEXT NOT NULL,
    PRIMARY KEY (from_url, to_url)
);
CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS runs (
    id           INTEGER PRIMARY KEY,
    trigger      TEXT NOT NULL,                 -- manual | schedule
    status       TEXT NOT NULL,                 -- running | updated | failed
    started_at   REAL NOT NULL,
    finished_at  REAL,
    pages        INTEGER NOT NULL DEFAULT 0,
    notes_added  INTEGER NOT NULL DEFAULT 0,
    notes_changed INTEGER NOT NULL DEFAULT 0,
    errors       INTEGER NOT NULL DEFAULT 0,
    message      TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS topics (               -- AI-drafted overviews of a group of linked notes
    id          INTEGER PRIMARY KEY,
    title       TEXT NOT NULL,
    body        TEXT NOT NULL,
    gap         TEXT NOT NULL DEFAULT '',       -- what these pages don't answer (owner only)
    note_ids    TEXT NOT NULL,                  -- JSON list of the notes it was written from
    fingerprint TEXT NOT NULL DEFAULT '',       -- those notes' ids and update times when written
    status      TEXT NOT NULL DEFAULT 'draft',  -- draft | approved (only approved ones reach the AI)
    edited      INTEGER NOT NULL DEFAULT 0,     -- owner edited it: updates won't rewrite it
    prompt      TEXT NOT NULL DEFAULT '',       -- the topic the owner asked for ('' = found by itself)
    words       INTEGER NOT NULL DEFAULT 0,     -- the length the owner asked for (0 = the default)
    updated_at  REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS questions (            -- visitor questions Emma couldn't answer
    id          INTEGER PRIMARY KEY,
    question    TEXT NOT NULL,
    norm        TEXT UNIQUE NOT NULL,           -- lower case words, so repeats are counted once
    asked       INTEGER NOT NULL DEFAULT 1,
    first_at    REAL NOT NULL,
    last_at     REAL NOT NULL,
    status      TEXT NOT NULL DEFAULT 'open',   -- open | noted | dismissed
    note_id     INTEGER
);
CREATE TABLE IF NOT EXISTS note_vectors (         -- meaning search (vectors.py): each note's parts
    note_id  INTEGER NOT NULL,
    part     INTEGER NOT NULL,
    hash     TEXT NOT NULL,                     -- the note's title and text when embedded
    vec      BLOB NOT NULL,                     -- float32, unit length
    PRIMARY KEY (note_id, part)
);
CREATE TABLE IF NOT EXISTS admins (
    username  TEXT PRIMARY KEY,
    pw_hash   TEXT NOT NULL
);
"""

ARIA_INSTRUCTIONS = """\
1. Answer ONLY from the website's notes. Never use outside knowledge, guess, or invent facts, prices, timings or results.
2. When a visitor asks about any surgery or treatment, explain the robotic surgery option described on the site and its benefits as the site states them (for example smaller cuts, less pain, faster recovery), if the site covers them.
3. Never give a diagnosis or personal medical advice. End medical answers with a short line such as: "Please discuss this with the doctor or your surgeon." Leave it out if your previous answer already said it.
4. If the answer is not on the website, say: "I couldn't find that on our website, but I'd be happy to help. Would you like me to help you book an appointment so the doctor can answer it?" Then share the booking or contact details from the site.
5. For anything urgent or an emergency, tell them to call emergency services or go to the nearest hospital right away.
6. Speak warmly, simply and briefly: two to four short sentences, since visitors are listening, not reading.
7. Use the doctor's full name only the first time in a conversation. After that say "the doctor", or a shorter form of the name such as "Dr. Haridas" or "Dr. Manjunath", whichever sounds natural."""

# Earlier defaults. A saved prompt still equal to one of these was never edited by the owner,
# so it is upgraded to the current default at startup.
OLD_ARIA_INSTRUCTIONS = [
    """\
1. Answer ONLY from the website's notes. Never use outside knowledge, guess, or invent facts, prices, timings or results.
2. When a visitor asks about any surgery or treatment, explain the robotic surgery option described on the site and its benefits as the site states them (for example smaller cuts, less pain, faster recovery), if the site covers them.
3. Never give a diagnosis or personal medical advice. Always end medical answers with: "Please discuss this with the concerned doctor, who can advise what is right for you."
4. If the answer is not on the website, say: "I couldn't find that on our website, but I'd be happy to help. Would you like me to help you book an appointment so the doctor can answer it?" Then share the booking or contact details from the site.
5. For anything urgent or an emergency, tell them to call emergency services or go to the nearest hospital right away.
6. Speak warmly, simply and briefly: two to four short sentences, since visitors are listening, not reading.""",
]

GREETING = ("Hi, I'm Emma, the assistant for this website. Asking me is the easiest way to find what "
            "you need here. You're welcome to browse the site yourself, but I can make it quick and "
            "interactive. How may I address you, and how can I help you today?")
OLD_GREETINGS = ["", "How may I help you?", "Hello, I'm Aria. How may I help you?"]

DEFAULT_SETTINGS = {
    "site_url": "",
    "provider": "anthropic",          # anthropic | openai | gemini | vertex | local
    # Claude (Anthropic API)
    "anthropic_api_key": "",
    "anthropic_model": "claude-opus-5-5",
    "anthropic_effort": "low",        # low | medium | high | xhigh | max
    # OpenAI (Responses API)
    "openai_api_key": "",
    "openai_model": "gpt-6.2-sol",
    "openai_effort": "low",           # default | none | minimal | low | medium | high | xhigh | max
    # Gemini (Google AI Studio key)
    "gemini_api_key": "",
    "gemini_model": "gemini-3.8-flash",
    "gemini_thinking": "low",         # default | minimal | low | medium | high | xhigh
    # Gemini on Google Cloud (Vertex AI)
    "vertex_auth": "api_key",         # api_key (express mode) | service_account
    "vertex_api_key": "",
    "vertex_service_account": "",     # service account JSON
    "vertex_project": "",
    "vertex_location": "global",
    "vertex_model": "gemini-3.8-flash",
    "vertex_thinking": "low",
    # OpenRouter (one key for many models)
    "openrouter_api_key": "",
    "openrouter_model": "google/gemini-3.8-flash",
    # DeepSeek (platform.deepseek.com)
    "deepseek_api_key": "",
    "deepseek_model": "deepseek-flash",
    "deepseek_thinking": "off",        # off | low | high
    # A model on the owner's own server through Ollama (for example Qwen)
    "local_url": "http://ollama:11434",
    "local_model": "qwen3.5:4b",
    "local_user": "",                 # set with local_api_key for basic auth (Ollama behind Traefik)
    "local_api_key": "",              # password or bearer token; blank when Ollama is on a private network
    "local_thinking": "off",          # off | on | default (Qwen3 thinking slows answers a lot on a CPU)
    "local_notes": "3",               # notes sent per answer (each cut to 900 characters)
    # What visitors hear
    "assistant_name": "Emma",
    "greeting": GREETING,
    "assistant_instructions": ARIA_INSTRUCTIONS,   # the owner's prompt, editable in admin
    "persona_version": "",            # which name/greeting switch has run ("1" Aria, "2" Emma)
    "appointment_text": "Would you like to schedule an appointment to discuss this further?",
    "appointment_url": "",
    # Appointment Phone Card: shown when a visitor asks for an appointment (Call and WhatsApp buttons)
    "appointment_phone": "+91 8884200030",
    "appointment_whatsapp": "",       # blank = same number as appointment_phone
    # Book Online Card: one booking site per line, "Button text | https://link" (shown with the phone card)
    "book_online_links": ("Practo Link for Appointment | https://www.practo.com/bangalore/doctor/manjunath-haridas-gastrointestinal-surgeon\n"
                          "Manipal Whitefield Appointment | https://www.manipalhospitals.com/whitefield/doctors/"
                          "dr-manjunath-haridas-consultant-general-laparoscopic-and-minimal-access-surgery/"),
    "allowed_origins": "",            # comma separated; empty = same as site_url
    # Voice: Kokoro on the server (same voice on every device) or the browser's own voice
    "voice_engine": "kokoro",         # kokoro | browser
    "voice_name": "bf_emma",          # a British English female Kokoro voice
    "voice_speed": "0.95",
    # Updates
    "schedule_mode": "manual",        # manual | daily | weekly
    "schedule_time": "02:00",         # HH:MM, server local time
    "schedule_weekday": "0",          # 0 = Monday
    "schedule_set_at": "0",           # when the schedule was last saved (no catch-up before this)
    "max_pages": "300",
    "summary_words": "100",
    "entity_graph": "on",             # on | off: after an update the AI reads notes for the entity graph           # length of the topic summaries the AI drafts after an update
    "secret_key": "",
}
SECRET_SETTINGS = {"anthropic_api_key", "openai_api_key", "gemini_api_key", "vertex_api_key", "local_api_key", "openrouter_api_key", "deepseek_api_key",
                   "vertex_service_account", "secret_key"}   # stored encrypted, never sent to a browser

_lock = threading.RLock()
_conn = None


def connect(path=None):
    """Open (or reopen) the database. Tests pass their own path."""
    global _conn, DB_PATH
    with _lock:
        if path:
            DB_PATH = path
        if _conn is not None:
            _conn.close()
        os.makedirs(os.path.dirname(os.path.abspath(DB_PATH)), exist_ok=True)
        _conn = sqlite3.connect(DB_PATH, check_same_thread=False)
        _conn.row_factory = sqlite3.Row
        _conn.execute("PRAGMA journal_mode=WAL")
        _conn.executescript(SCHEMA)
        from .entities import SCHEMA_SQL as ENTITY_SCHEMA   # the entity graph's own tables
        _conn.executescript(ENTITY_SCHEMA)
        add_missing_columns(_conn)
        _conn.commit()
        try:
            os.chmod(DB_PATH, 0o600)   # only the server's user may read the database
        except OSError:
            pass
        return _conn


# Columns added after a table first shipped: (table, column, definition)
LATER_COLUMNS = [("topics", "prompt", "TEXT NOT NULL DEFAULT ''"), ("topics", "words", "INTEGER NOT NULL DEFAULT 0")]


def add_missing_columns(c):
    for table, col, definition in LATER_COLUMNS:
        if col not in {r[1] for r in c.execute(f"PRAGMA table_info({table})")}:
            c.execute(f"ALTER TABLE {table} ADD COLUMN {col} {definition}")


def conn():
    return _conn or connect()


def query(sql, args=()):
    with _lock:
        return [dict(r) for r in conn().execute(sql, args).fetchall()]


def one(sql, args=()):
    rows = query(sql, args)
    return rows[0] if rows else None


def execute(sql, args=()):
    with _lock:
        c = conn()
        cur = c.execute(sql, args)
        c.commit()
        return cur.lastrowid


def execute_many(statements):
    """Run [(sql, args), ...] in one transaction."""
    with _lock:
        c = conn()
        with c:
            for sql, args in statements:
                c.execute(sql, args)


# ---------------------------------------------------------------- settings
# Settings the server's environment can fix (Docker env), so the AI can be switched without the admin page.
# When set they win over Admin > Settings, and the admin page shows them as "set on the server".
ENV_SETTINGS = {"LLM_PROVIDER": "provider", "OLLAMA_BASE_URL": "local_url", "OLLAMA_MODEL": "local_model",
                "OPENROUTER_MODEL": "openrouter_model"}
PROVIDER_ALIASES = {"claude": "anthropic", "ollama": "local", "google": "gemini"}


def env_settings():
    out = {}
    for env, key in ENV_SETTINGS.items():
        v = os.environ.get(env, "").strip()
        if v:
            out[key] = PROVIDER_ALIASES.get(v.lower(), v.lower()) if key == "provider" else v
    return out


def get_settings():
    from .secrets_store import decrypt
    rows = {r["key"]: r["value"] for r in query("SELECT key, value FROM settings")}
    for k in SECRET_SETTINGS & rows.keys():
        rows[k] = decrypt(rows[k])
    return {**DEFAULT_SETTINGS, **rows, **env_settings()}


def apply_persona_once():
    """Move an existing install to the current persona (Emma) once, without overwriting a
    name or greeting the owner chose themselves. Version 1 was Aria, version 2 is Emma."""
    row = one("SELECT value FROM settings WHERE key = 'persona_version'")
    if row and row["value"] >= "2":
        return
    old = {r["key"]: r["value"] for r in query(
        "SELECT key, value FROM settings WHERE key IN ('assistant_name', 'greeting')")}
    values = {"persona_version": "2"}
    if old.get("assistant_name", "Assistant") in ("Assistant", "Aria", ""):
        values["assistant_name"] = DEFAULT_SETTINGS["assistant_name"]
        if old.get("greeting", "") in OLD_GREETINGS or "Aria" in old.get("greeting", ""):
            values["greeting"] = DEFAULT_SETTINGS["greeting"]
    set_settings(values)


def upgrade_default_prompt():
    """Bring an unedited saved default prompt up to the current default."""
    row = one("SELECT value FROM settings WHERE key = 'assistant_instructions'")
    norm = lambda t: " ".join((t or "").split())
    if row and norm(row["value"]) in {norm(t) for t in OLD_ARIA_INSTRUCTIONS}:
        set_settings({"assistant_instructions": ARIA_INSTRUCTIONS})


def site_urls(s=None):
    """The website addresses the owner entered (one or more, comma, space or line separated)."""
    raw = (s or get_settings()).get("site_url", "")
    return list(dict.fromkeys(u.strip().rstrip("/") for u in re.split(r"[,\s]+", raw) if u.strip()))


def get_setting(key):
    return get_settings().get(key, "")


def set_settings(values):
    from .secrets_store import encrypt
    with _lock:
        c = conn()
        for k, v in values.items():
            if k in SECRET_SETTINGS:
                v = encrypt(str(v))
            if k in DEFAULT_SETTINGS:
                c.execute("INSERT INTO settings(key, value) VALUES(?, ?) "
                          "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (k, str(v)))
        c.commit()


def encrypt_old_secrets():
    """Encrypt any secrets saved before encryption existed."""
    from .secrets_store import PREFIX
    plain = {r["key"]: r["value"] for r in query("SELECT key, value FROM settings")
             if r["key"] in SECRET_SETTINGS and r["value"] and not r["value"].startswith(PREFIX)}
    if plain:
        set_settings(plain)


def now():
    return time.time()
