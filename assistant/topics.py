"""Topic summaries: short overviews the AI drafts across a group of linked notes.

Based on the "knowledge reflection" idea: after an update, notes that are joined in the galaxy
and share their words (for example every gallstone page) are summarised together, so Emma
can see how they connect. Unlike that idea, nothing reaches visitors until the owner reads
and approves it in Admin > Learning: a summary is drafted text about medical pages, and
the pages themselves stay the source of facts.

- groups() picks the groups from the galaxy's lines and the notes' words (no AI).
- draft_all() asks the AI for a title, a summary and one question the pages don't answer
  (the "gap", shown only to the owner). A group whose notes haven't changed is not redrafted;
  a changed one goes back to draft for review, unless the owner edited it.
- best_for() picks the approved summary that covers most of the notes on an answer's path.
"""
import collections
import hashlib
import html
import json
import threading
import traceback

from . import db, notes

GROUP_MIN = 3            # a summary needs at least 3 related notes (as in the article)
GROUP_MAX = 6            # the notes one summary covers at most
SIMILAR = 0.12           # word overlap two linked notes need to be in the same group
MAX_NEW = 15             # summaries drafted per run at most (each is one AI call)
SAME_GROUP = 0.5         # a new group overlapping an old summary this much replaces it
PAGE_CHARS = 3000        # characters of each note the AI reads when drafting
COMMON = 0.25            # words on more than this share of all notes (surgery, doctor) don't make a topic
KEY_WORDS = 40           # the words that describe a note: its title and most used body words

SCHEMA = {
    "type": "object",
    "properties": {"title": {"type": "string"}, "summary": {"type": "string"}, "gap": {"type": "string"}},
    "required": ["title", "summary", "gap"],
    "additionalProperties": False,
}

SYSTEM = """You write short overviews for a website's voice assistant. You are given a group of \
related pages from the website. Use ONLY what the pages say: no outside knowledge, no guessing, \
no advice the pages don't give.
- title: 3 to 6 words naming the topic the pages share.
- summary: 3 to 5 plain sentences on what the pages cover together, how they connect, and the \
key facts they share. Every fact must be stated in the pages. No markdown or lists.
- gap: one question a visitor might ask about this topic that the pages do not answer."""

_lock = threading.Lock()
status = {}   # what the running draft job is doing, for the admin page


def key_words(n):
    from .brain import words
    body = collections.Counter(words(n["body"]))
    return set(words(n["title"])) | {w for w, c in body.most_common(KEY_WORDS) if c >= 2}


def similarity(a, b):
    return len(a & b) / len(a | b) if a and b else 0.0


def groups():
    """Groups of related notes: a well-linked note and the linked notes that share its words.
    Busiest notes first; a group mostly covered by an earlier one is skipped."""
    rows = {r["id"]: r for r in db.query("SELECT id, title, body, updated_at FROM notes")}
    adj = notes.adjacency()
    hubs = notes.hubs(adj, len(rows))
    kw = {i: key_words(r) for i, r in rows.items()}
    df = collections.Counter(w for words in kw.values() for w in words)
    common = {w for w, c in df.items() if c > COMMON * len(rows) and len(rows) >= 8}
    kw = {i: w - common for i, w in kw.items()}
    rows = {i: r for i, r in rows.items() if i not in hubs}
    out, covered = [], collections.Counter()
    for centre in sorted(rows, key=lambda i: (-len(adj.get(i, ())), i)):
        near = [(similarity(kw[centre], kw[nb]), nb) for nb in adj.get(centre, ()) if nb in rows]
        near = sorted((x for x in near if x[0] >= SIMILAR), key=lambda x: (-x[0], x[1]))
        members = [centre]
        for _, nb in near:   # each new note must also share words with most of the group so far
            if len(members) >= GROUP_MAX:
                break
            if sum(similarity(kw[nb], kw[m]) >= SIMILAR for m in members) * 2 >= len(members):
                members.append(nb)
        if len(members) < GROUP_MIN:
            continue
        if sum(1 for m in members if covered[m]) * 2 >= len(members):
            continue
        covered.update(members)
        out.append(sorted(members))
    return out


def fingerprint(ids):
    rows = db.query(f"SELECT id, updated_at FROM notes WHERE id IN ({','.join('?' * len(ids))}) ORDER BY id", ids)
    return hashlib.sha1(json.dumps([(r["id"], r["updated_at"]) for r in rows]).encode()).hexdigest()


def overlap(a, b):
    a, b = set(a), set(b)
    return len(a & b) / len(a | b) if a and b else 0.0


def all_topics():
    return [{**t, "note_ids": json.loads(t["note_ids"])} for t in
            db.query("SELECT * FROM topics ORDER BY CASE status WHEN 'draft' THEN 0 ELSE 1 END, title")]


def get(topic_id):
    t = db.one("SELECT * FROM topics WHERE id = ?", (topic_id,))
    return {**t, "note_ids": json.loads(t["note_ids"])} if t else None


def draft_one(s, ids):
    from . import brain
    rows = db.query(f"SELECT id, title, body FROM notes WHERE id IN ({','.join('?' * len(ids))}) ORDER BY id", ids)
    pages = "\n\n".join(f'<page title="{html.escape(r["title"])}">\n{r["body"][:PAGE_CHARS].strip()}\n</page>' for r in rows)
    out = brain.write(s, SYSTEM, f"<pages>\n{pages}\n</pages>\n\nWrite the title, summary and gap.", SCHEMA)
    title, body = str(out.get("title", "")).strip()[:120], str(out.get("summary", "")).strip()[:2000]
    if not title or len(body) < 40:   # a refusal or an empty reply: skip this group
        return None
    return {"title": title, "body": body, "gap": str(out.get("gap", "")).strip()[:400]}


def prune():
    """Summaries whose notes are gone: drop the gone ids; an unedited one left with too few notes goes."""
    have = {r["id"] for r in db.query("SELECT id FROM notes")}
    for t in all_topics():
        keep = [i for i in t["note_ids"] if i in have]
        if keep == t["note_ids"]:
            continue
        if len(keep) < GROUP_MIN and not t["edited"]:
            db.execute("DELETE FROM topics WHERE id = ?", (t["id"],))
        else:
            db.execute("UPDATE topics SET note_ids = ? WHERE id = ?", (json.dumps(keep), t["id"]))


def draft_all(log=print, limit=MAX_NEW):
    """Draft summaries for new or changed groups. Returns how many were drafted."""
    s = db.get_settings()
    if not s.get(f"{s['provider']}_api_key") and not (s["provider"] == "vertex" and s.get("vertex_service_account")):
        return 0
    prune()
    made = 0
    existing = all_topics()
    for ids in groups():
        if made >= limit:
            break
        fp = fingerprint(ids)
        old = max(existing, key=lambda t: overlap(t["note_ids"], ids), default=None)
        if old and overlap(old["note_ids"], ids) < SAME_GROUP:
            old = None
        if old and (old["fingerprint"] == fp or old["edited"]):
            continue
        status.update(done=made)
        try:
            new = draft_one(s, ids)
        except Exception as e:
            log(f"Topic summary failed: {e}")
            break   # a key or quota problem would fail every group the same way
        if not new:
            continue
        if old:
            db.execute("UPDATE topics SET title = ?, body = ?, gap = ?, note_ids = ?, fingerprint = ?, "
                       "status = 'draft', updated_at = ? WHERE id = ?",
                       (new["title"], new["body"], new["gap"], json.dumps(ids), fp, db.now(), old["id"]))
            old.update(note_ids=ids, fingerprint=fp)
        else:
            db.execute("INSERT INTO topics(title, body, gap, note_ids, fingerprint, status, updated_at) "
                       "VALUES(?, ?, ?, ?, ?, 'draft', ?)", (new["title"], new["body"], new["gap"], json.dumps(ids), fp, db.now()))
            existing.append({"note_ids": ids, "fingerprint": fp, "edited": 0, "id": None})
        made += 1
    return made


def is_running():
    return _lock.locked()


def run(log=print):
    """draft_all() for the admin's "Draft summaries now" button and the end of an update."""
    if not _lock.acquire(blocking=False):
        return None
    try:
        status.clear()
        status["running"] = True
        made = draft_all(log)
        status.update(last=f"{made} summar{'y' if made == 1 else 'ies'} drafted for review." if made
                      else "No new or changed groups of pages to summarise.")
        return made
    except Exception:
        log(traceback.format_exc())
        status["last"] = "Drafting summaries failed. Check the AI connection in Settings."
        return 0
    finally:
        status.pop("running", None)
        _lock.release()


def start():
    if is_running():
        return False
    threading.Thread(target=run, daemon=True).start()
    return True


# ---------------------------------------------------------------- owner review
def approve(topic_id, approved=True):
    db.execute("UPDATE topics SET status = ? WHERE id = ?", ("approved" if approved else "draft", topic_id))


def edit(topic_id, title, body):
    db.execute("UPDATE topics SET title = ?, body = ?, edited = 1, updated_at = ? WHERE id = ?",
               ((title or "").strip()[:120] or "Untitled", (body or "").strip()[:2000], db.now(), topic_id))


def delete(topic_id):
    db.execute("DELETE FROM topics WHERE id = ?", (topic_id,))


# ---------------------------------------------------------------- answering
def best_for(ids):
    """The approved summary that covers the most of these notes (two of them, or all if fewer)."""
    if not ids:
        return None
    ids = set(ids)
    best, score = None, 0
    for t in db.query("SELECT id, title, body, note_ids FROM topics WHERE status = 'approved'"):
        covers = json.loads(t["note_ids"])
        n = len(ids & set(covers))
        if n > score:
            best, score = {**t, "note_ids": covers}, n
    return best if best and score >= min(2, len(ids)) else None
