"""Client for Emma's voice service (voice/ in this repo: Kokoro through Pipecat, as in JARVIS).

The service runs in its own container that only this app can reach. Set VOICE_URL (for example
http://voice:8000) to use it; without it the orb uses the browser's own voice as before.
"""
import json
import os
import re
import threading
import urllib.error
import urllib.request
from collections import OrderedDict

VOICE_URL = os.environ.get("VOICE_URL", "").rstrip("/")
VOICE_TOKEN = os.environ.get("VOICE_TOKEN", "")
# Kokoro v1.0 female voices offered in admin: four British, plus af_heart and af_sky (American).
VOICES = ("bf_emma", "bf_isabella", "bf_alice", "bf_lily", "af_heart", "af_sky")
MIN_SPEED, MAX_SPEED = 0.7, 1.3
MAX_TEXT = 600
TIMEOUT = 40          # seconds; one piece on a busy CPU
CACHE_ITEMS = 64      # the greeting and other repeated pieces are made once

_cache = OrderedDict()
_cache_lock = threading.Lock()


# Titles and short forms said in full ("Dr. Manjunath" must not pause after "Doctor"); the orb
# does the same before it splits an answer into pieces.
SAY = [(re.compile(r"\bDrs\.?(?=\s|$)"), "Doctors"), (re.compile(r"\bDr\.?(?=\s|$)"), "Doctor"),
       (re.compile(r"\bProf\.(?=\s|$)"), "Professor"), (re.compile(r"\bMrs\.(?=\s|$)"), "Mrs"),
       (re.compile(r"\bMr\.(?=\s|$)"), "Mister"), (re.compile(r"\bMs\.(?=\s|$)"), "Ms"),
       (re.compile(r"\be\.g\.,?", re.I), "for example,"), (re.compile(r"\bi\.e\.,?", re.I), "that is,"),
       (re.compile(r"\bvs\.(?=\s|$)", re.I), "versus"), (re.compile(r"\bapprox\.(?=\s|$)", re.I), "approximately"),
       (re.compile(r"\bNo\.(?=\s*\d)"), "Number")]


def sayable(text):
    for pattern, words in SAY:
        text = pattern.sub(words, text)
    return text


class VoiceError(Exception):
    pass


def enabled(settings):
    return bool(VOICE_URL) and settings.get("voice_engine") == "kokoro"


def valid_speed(v):
    try:
        return MIN_SPEED <= float(v) <= MAX_SPEED
    except (TypeError, ValueError):
        return False


def speak(text, name, speed):
    """WAV bytes for `text`, or b"" when it has nothing to say. Raises VoiceError."""
    text = sayable(" ".join(str(text).split()))[:MAX_TEXT]
    if not text:
        return b""
    if not VOICE_URL:
        raise VoiceError("VOICE_URL is not set")
    key = (text, name, str(speed))
    with _cache_lock:
        if key in _cache:
            _cache.move_to_end(key)
            return _cache[key]
    body = json.dumps({"text": text, "voice": name, "speed": float(speed)}).encode()
    headers = {"Content-Type": "application/json"}
    if VOICE_TOKEN:
        headers["X-Voice-Token"] = VOICE_TOKEN
    req = urllib.request.Request(VOICE_URL + "/speak", data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:  # noqa: S310 (our own service)
            wav = r.read() if r.status == 200 else b""
    except urllib.error.HTTPError as e:
        raise VoiceError(f"voice service answered {e.code}") from None
    except (urllib.error.URLError, OSError) as e:
        raise VoiceError(f"voice service unreachable ({type(e).__name__})") from None
    with _cache_lock:
        _cache[key] = wav
        while len(_cache) > CACHE_ITEMS:
            _cache.popitem(last=False)
    return wav
