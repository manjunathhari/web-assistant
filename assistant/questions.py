"""Questions Emma couldn't answer, for the owner to fill the gaps (Admin > Learning).

Only the question's text is kept: no address, name field or anything else about the visitor.
The same question asked again is counted, not repeated. The owner writes a note for it (the
question is then marked "noted") or dismisses it. A dismissed question stays dismissed; a noted
one asked again opens again, since the note didn't answer it.
"""
import re

from . import db

MAX_CHARS = 300
KEEP = 1000        # rows kept in all; the oldest answered or dismissed ones go first


def norm(question):
    return " ".join(re.findall(r"[a-z0-9]+", question.lower()))


def log(question):
    q = " ".join(str(question or "").split())[:MAX_CHARS]
    key = norm(q)
    if len(key) < 3:
        return
    now = db.now()
    db.execute("INSERT INTO questions(question, norm, first_at, last_at) VALUES(?, ?, ?, ?) "
               "ON CONFLICT(norm) DO UPDATE SET asked = asked + 1, last_at = excluded.last_at, "
               "status = CASE WHEN status = 'noted' THEN 'open' ELSE status END", (q, key, now, now))
    extra = db.one("SELECT count(*) n FROM questions")["n"] - KEEP
    if extra > 0:
        db.execute("DELETE FROM questions WHERE id IN (SELECT id FROM questions "
                   "ORDER BY CASE status WHEN 'open' THEN 1 ELSE 0 END, last_at LIMIT ?)", (extra,))


def open_questions():
    return db.query("SELECT id, question, asked, first_at, last_at, status, note_id FROM questions "
                    "WHERE status = 'open' ORDER BY asked DESC, last_at DESC LIMIT 200")


def count_open():
    return db.one("SELECT count(*) n FROM questions WHERE status = 'open'")["n"]


def get(qid):
    return db.one("SELECT * FROM questions WHERE id = ?", (qid,))


def mark(qid, status, note_id=None):
    db.execute("UPDATE questions SET status = ?, note_id = ? WHERE id = ?", (status, note_id, qid))
