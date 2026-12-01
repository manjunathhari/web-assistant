"""Encryption for API keys and other secrets stored in the database.

Secrets are encrypted with Fernet (AES-128-CBC + HMAC-SHA256) before they are written.
The master key comes from the ASSISTANT_MASTER_KEY environment variable (recommended on a
server: keep it out of the data folder), or else from data/master.key, which is created
on first start and readable only by the server's user.
"""
import os
import re
import stat
import threading

from cryptography.fernet import Fernet, InvalidToken

PREFIX = "enc:v1:"
_lock = threading.Lock()
_fernet = None


def key_path():
    from . import db
    return os.path.join(os.path.dirname(os.path.abspath(db.DB_PATH)), "master.key")


def _load():
    global _fernet
    with _lock:
        if _fernet is not None:
            return _fernet
        env = os.environ.get("ASSISTANT_MASTER_KEY", "").strip()
        if env:
            key = env.encode()
        else:
            path = key_path()
            if os.path.exists(path):
                with open(path, "rb") as f:
                    key = f.read().strip()
            else:
                key = Fernet.generate_key()
                os.makedirs(os.path.dirname(path), exist_ok=True)
                fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, stat.S_IRUSR | stat.S_IWUSR)
                with os.fdopen(fd, "wb") as f:
                    f.write(key + b"\n")
        _fernet = Fernet(key)
        return _fernet


def reset():
    """Forget the loaded master key (tests, or after the database moves)."""
    global _fernet
    with _lock:
        _fernet = None


def encrypt(value):
    if not value:
        return ""
    return PREFIX + _load().encrypt(value.encode()).decode()


def decrypt(value):
    """Decrypt a stored secret. Plain (old, unencrypted) values pass through unchanged."""
    if not value or not value.startswith(PREFIX):
        return value or ""
    try:
        return _load().decrypt(value[len(PREFIX):].encode()).decode()
    except InvalidToken:
        print("[assistant] A saved secret can't be decrypted (master key changed?). Enter it again in Settings.")
        return ""


KEY_PATTERNS = [
    re.compile(r"sk-[A-Za-z0-9_\-]{8,}"),          # Anthropic / OpenAI style
    re.compile(r"AIza[0-9A-Za-z_\-]{20,}"),         # Google API keys
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"),
]


def redact(text, secrets=()):
    """Remove anything that looks like a key from a message before it is shown or logged."""
    text = str(text or "")
    for s in secrets:
        if s and len(s) >= 8:
            text = text.replace(s, "[hidden]")
    for pat in KEY_PATTERNS:
        text = pat.sub("[hidden]", text)
    return text
