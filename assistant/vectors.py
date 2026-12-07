"""Meaning search: finds notes by what a question means, not only its words.

"keyhole surgery" finds the "laparoscopic" pages, and "stones in the gallbladder" finds
"gallstones". A small local model (bge-small-en-v1.5, about 130 MB, run on the CPU with
ONNX through the fastembed package) turns each note into vectors on this server: no key, no
outside service, nothing leaves the server. brain.find_path() merges these results with the
word scores (reciprocal rank fusion), as the article's repo does.

It is optional: without fastembed installed (the Windows .exe, plain dev setups), or with
MEANING_SEARCH=off, search() returns nothing and Emma finds notes by their words alone.

- refresh() embeds new and changed notes (after an update, at startup, and for a few
  changed notes when a question comes in). Long notes are cut into parts; a note's score
  is its best part.
- search() returns {note id: similarity} for the notes closest to the question.
- rerank() is the repo's reranking stage: a small cross-encoder (ms-marco-MiniLM-L-12-v2,
  about 120 MB) reads the question together with each of the best few notes and scores how
  well that note answers it, so the right pages start Emma's path. Optional in the same way.
"""
import hashlib
import os
import re
import threading
import time
import traceback

from . import db

MODEL = os.environ.get("MEANING_MODEL", "BAAI/bge-small-en-v1.5")
MODEL_DIR = os.environ.get("MEANING_MODEL_DIR") or None   # the Docker image keeps the model in /app/models
PART_CHARS = 1200          # a long note is embedded in parts of about this size
OVERLAP = 0.15             # each part starts with the end of the one before (as the repo does), so a
                           # sentence cut at a part's edge is still whole in one of them
PARTS_VERSION = "2"        # bump when parts() changes, so notes are embedded again
MAX_PARTS = 12             # parts per note at most (the rest of a very long note is left to word search)
TOP = 8                    # notes returned at most
MIN_SIM = 0.55             # closer than this, or a note isn't counted as a meaning match
LIVE_REFRESH = 20          # changed notes embedded while a visitor waits at most; more go to the background
QUERY_PREFIX = "Represent this sentence for searching relevant passages: "   # what bge expects for a question
RERANK_MODEL = os.environ.get("RERANK_MODEL", "Xenova/ms-marco-MiniLM-L-12-v2")
RERANK_CHARS = 1500        # how much of each note the reranker reads (the parts that match the question)

_lock = threading.RLock()
_model = None
_reranker = None
_matrix = {"key": None, "ids": None, "m": None}
_background = threading.Lock()
_broken = {"until": 0.0, "rerank_until": 0.0}   # a model failed to load: don't retry it on every question
RETRY_AFTER = 600


def enabled():
    if os.environ.get("MEANING_SEARCH", "on").lower() in ("off", "0", "no") or time.time() < _broken["until"]:
        return False
    try:
        import fastembed  # noqa: F401
        import numpy  # noqa: F401
        return True
    except ImportError:
        return False


def model():
    """The embedding model, loaded once. Tests replace this with a small fake."""
    global _model
    with _lock:
        if _model is None:
            try:
                from fastembed import TextEmbedding
                _model = TextEmbedding(MODEL, cache_dir=MODEL_DIR, threads=2)
            except Exception:
                _broken["until"] = time.time() + RETRY_AFTER
                raise
        return _model


def reranker():
    """The cross-encoder, loaded once. Tests replace this with a small fake."""
    global _reranker
    with _lock:
        if _reranker is None:
            try:
                from fastembed.rerank.cross_encoder import TextCrossEncoder
                _reranker = TextCrossEncoder(RERANK_MODEL, cache_dir=MODEL_DIR, threads=2)
            except Exception:
                _broken["rerank_until"] = time.time() + RETRY_AFTER
                raise
        return _reranker


def rerank(question, notes):
    """{note id: score} for how well each note answers the question, higher is better.
    Empty when reranking is off or fails: then the fused order stands."""
    if (not notes or not enabled() or time.time() < _broken["rerank_until"]
            or os.environ.get("RERANK", "on").lower() in ("off", "0", "no")):
        return {}
    from .brain import best_passages
    docs = []
    for n in notes:
        body = re.sub(r"^Source: .*\n+", "", n["body"])
        docs.append(n["title"] + "\n" + best_passages(body, question, limit=RERANK_CHARS))
    try:
        scores = [float(x) for x in reranker().rerank(question, docs)]
    except Exception as e:   # a helper: never stop Emma answering
        print(f"[assistant] reranking skipped: {type(e).__name__}: {e}", flush=True)
        return {}
    return {n["id"]: sc for n, sc in zip(notes, scores)}


def embed(texts):
    import numpy as np
    vecs = np.array([np.asarray(v, dtype=np.float32) for v in model().embed(list(texts))], dtype=np.float32)
    return vecs / np.maximum(np.linalg.norm(vecs, axis=1, keepdims=True), 1e-9)


def note_hash(n):
    return hashlib.sha1((MODEL + PARTS_VERSION + "\n" + n["title"] + "\n" + n["body"]).encode()).hexdigest()


def parts(n):
    """The pieces of a note that get a vector each: the title leads every piece."""
    body = re.sub(r"^Source: .*\n+", "", n["body"]).strip()
    paras, out, cur = re.split(r"\n\s*\n|\n", body), [], ""
    for p in paras:
        p = p.strip()
        if cur and len(cur) + len(p) > PART_CHARS:
            out.append(cur)
            tail = cur[-int(PART_CHARS * OVERLAP):]
            cur = tail[tail.find(" ") + 1:] if " " in tail else tail   # start on a whole word
        cur = (cur + "\n" + p).strip() if cur else p[:PART_CHARS * 2]
    if cur:
        out.append(cur)
    return [f"{n['title']}\n{x}" for x in (out or [""])[:MAX_PARTS]]


def stale_notes():
    have = {r["note_id"]: r["hash"] for r in db.query("SELECT note_id, hash FROM note_vectors WHERE part = 0")}
    rows = db.query("SELECT id, title, body FROM notes")
    gone = set(have) - {r["id"] for r in rows}
    return [r for r in rows if have.get(r["id"]) != note_hash(r)], gone


def refresh(limit=None, log=print):
    """Embed new and changed notes and forget deleted ones. Returns how many notes were embedded."""
    if not enabled():
        return 0
    with _lock:
        stale, gone = stale_notes()
        if gone:
            db.execute_many([("DELETE FROM note_vectors WHERE note_id = ?", (i,)) for i in gone])
        done = 0
        for n in stale[:limit] if limit else stale:
            pieces = parts(n)
            vecs = embed(pieces)
            h = note_hash(n)
            db.execute_many([("DELETE FROM note_vectors WHERE note_id = ?", (n["id"],))] +
                            [("INSERT INTO note_vectors(note_id, part, hash, vec) VALUES(?, ?, ?, ?)",
                              (n["id"], i, h, v.tobytes())) for i, v in enumerate(vecs)])
            done += 1
        if done or gone:
            _matrix["key"] = None
        return done


def refresh_in_background(log=print):
    """Embed everything that needs it without holding anyone up (startup, a big change)."""
    if not enabled() or not _background.acquire(blocking=False):
        return False

    def go():
        try:
            n = refresh(log=log)
            if n:
                log(f"[assistant] meaning search: {n} notes embedded")
        except Exception:
            log(traceback.format_exc())
        finally:
            _background.release()
    threading.Thread(target=go, daemon=True).start()
    return True


def matrix():
    import numpy as np
    key = tuple(db.one("SELECT count(*) n, sum(note_id * 31 + part) s, max(rowid) r FROM note_vectors").values())
    if _matrix["key"] != key:
        rows = db.query("SELECT note_id, vec FROM note_vectors ORDER BY note_id, part")
        _matrix.update(key=key, ids=[r["note_id"] for r in rows],
                       m=np.array([np.frombuffer(r["vec"], dtype=np.float32) for r in rows], dtype=np.float32)
                       if rows else None)
    return _matrix["ids"], _matrix["m"]


def search(question, k=TOP):
    """{note id: similarity} for the notes whose meaning is closest to the question (best first)."""
    if not enabled() or not question.strip():
        return {}
    try:
        stale, gone = stale_notes()
        if stale or gone:
            if len(stale) <= LIVE_REFRESH:
                refresh()
            else:
                refresh_in_background()   # a big change: search what is ready now
        ids, m = matrix()
        if m is None:
            return {}
        sims = m @ embed([QUERY_PREFIX + question])[0]
    except Exception as e:   # meaning search is a helper: never stop Emma answering
        print(f"[assistant] meaning search skipped: {type(e).__name__}: {e}", flush=True)
        return {}
    best = {}
    for nid, s in zip(ids, sims.tolist()):
        if s >= MIN_SIM and s > best.get(nid, -1):
            best[nid] = s
    return dict(sorted(best.items(), key=lambda x: -x[1])[:k])
