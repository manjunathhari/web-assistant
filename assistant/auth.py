"""Admin login: hashed passwords, signed session cookies, login rate limiting.

First start with no admin: a one-time setup code is printed in the server window and
saved to data/setup-code.txt. The owner opens /admin, enters the code and picks a
username and password. Nobody else can create an admin without that code.
"""
import base64
import hashlib
import hmac
import os
import secrets
import threading
import time

from . import db

COOKIE = "wa_admin"
SESSION_HOURS = 12
PBKDF2_ROUNDS = 310_000
MAX_FAILS, LOCK_SECONDS = 5, 15 * 60
SETUP_CODE_PATH = os.path.join(os.path.dirname(os.path.abspath(db.DB_PATH)), "setup-code.txt")

_fails = {}
_fail_lock = threading.Lock()
_setup_code = None


_secret_cache = {}


def secret_key():
    """The session-signing key (kept encrypted in the database, cached in memory)."""
    k = _secret_cache.get(db.DB_PATH)
    if k:
        return k
    k = db.get_setting("secret_key")
    if not k:
        k = secrets.token_hex(32)
        db.set_settings({"secret_key": k})
    _secret_cache[db.DB_PATH] = k
    return k


# ---------------------------------------------------------------- passwords
def hash_password(pw):
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt, PBKDF2_ROUNDS)
    return f"pbkdf2${PBKDF2_ROUNDS}${salt.hex()}${dk.hex()}"


def check_password(pw, stored):
    try:
        _, rounds, salt, dk = stored.split("$")
        got = hashlib.pbkdf2_hmac("sha256", pw.encode(), bytes.fromhex(salt), int(rounds))
        return hmac.compare_digest(got.hex(), dk)
    except (ValueError, AttributeError):
        return False


def has_admin():
    return db.one("SELECT 1 AS x FROM admins") is not None


def create_admin(username, password):
    db.execute("INSERT OR REPLACE INTO admins(username, pw_hash) VALUES(?, ?)", (username, hash_password(password)))


def verify(username, password):
    row = db.one("SELECT pw_hash FROM admins WHERE username = ?", (username,))
    if not row:
        check_password(password, hash_password("timing"))   # same work either way
        return False
    return check_password(password, row["pw_hash"])


# ---------------------------------------------------------------- setup code
def setup_code():
    """Create (once) and return the one-time setup code, or None if an admin exists."""
    global _setup_code
    if has_admin():
        return None
    if _setup_code is None:
        _setup_code = secrets.token_hex(4).upper()
        try:
            os.makedirs(os.path.dirname(SETUP_CODE_PATH), exist_ok=True)
            fd = os.open(SETUP_CODE_PATH, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as f:
                f.write(_setup_code + "\n")
        except OSError:
            pass
    return _setup_code


def use_setup_code(code):
    ok = _setup_code is not None and hmac.compare_digest(code.strip().upper(), _setup_code)
    return ok


def clear_setup_code():
    global _setup_code
    _setup_code = None
    try:
        os.remove(SETUP_CODE_PATH)
    except OSError:
        pass


# ---------------------------------------------------------------- sessions
def _sign(payload):
    return hmac.new(secret_key().encode(), payload.encode(), hashlib.sha256).hexdigest()


def _pw_stamp(username):
    """Changes whenever the password changes, so old sessions stop working."""
    row = db.one("SELECT pw_hash FROM admins WHERE username = ?", (username,))
    return hashlib.sha256(row["pw_hash"].encode()).hexdigest()[:16] if row else None


def make_session(username):
    exp = int(time.time()) + SESSION_HOURS * 3600
    payload = base64.urlsafe_b64encode(f"{username}|{exp}|{_pw_stamp(username)}".encode()).decode()
    return f"{payload}.{_sign(payload)}"


def read_session(token):
    """Return the username for a valid session token, else None."""
    try:
        payload, sig = (token or "").rsplit(".", 1)
        if not hmac.compare_digest(sig, _sign(payload)):
            return None
        username, exp, stamp = base64.urlsafe_b64decode(payload).decode().rsplit("|", 2)
        if int(exp) < time.time():
            return None
        current = _pw_stamp(username)
        return username if current and hmac.compare_digest(stamp, current) else None
    except (ValueError, UnicodeDecodeError):
        return None


# ---------------------------------------------------------------- rate limiting
def locked_out(ip):
    with _fail_lock:
        n, since = _fails.get(ip, (0, 0))
        if n >= MAX_FAILS and time.time() - since < LOCK_SECONDS:
            return True
        if time.time() - since >= LOCK_SECONDS:
            _fails.pop(ip, None)
        return False


def note_failure(ip):
    with _fail_lock:
        n, since = _fails.get(ip, (0, time.time()))
        _fails[ip] = (n + 1, since)


def note_success(ip):
    with _fail_lock:
        _fails.pop(ip, None)
