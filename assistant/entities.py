"""The entity graph: the things the pages talk about and how they relate.

The repo's "graph" route, built for Emma's own pages. After an update the AI reads the notes
(a few per call) and lists the entities in them (conditions, operations, tests, symptoms,
recovery steps, places, people) and the relations between them, such as
"gallstones -> treated by -> keyhole gallbladder removal". brain.find_path() then finds the
entities a question names and hops one step along those relations, so Emma can join a
condition to its treatment and its recovery even when the pages don't link to each other.

- scan() reads new and changed notes, a limited number of AI calls per run (the rest next time
  or with "Read more now" in Admin > Learning). A note's entities are replaced when it changes;
  entities no note mentions any more are dropped.
- hop() returns, for a question, the related notes and the relation lines that led to them.
- The owner can see the entities and delete a wrong one (it stays deleted).
"""
import hashlib
import json
import re
import threading
import traceback

from . import db

TYPES = ["condition", "procedure", "symptom", "test", "treatment", "recovery", "body_part",
         "doctor", "hospital", "other"]
KINDS = ["treated_by", "causes", "symptom_of", "diagnosed_by", "followed_by", "risk_of",
         "performed_at", "performed_by", "part_of", "alternative_to", "related_to"]
KIND_WORDS = {"treated_by": "is treated by", "causes": "causes", "symptom_of": "is a symptom of",
              "diagnosed_by": "is diagnosed by", "followed_by": "is followed by", "risk_of": "is a risk of",
              "performed_at": "is done at", "performed_by": "is done by", "part_of": "is part of",
              "alternative_to": "is an alternative to", "related_to": "is related to"}

NOTES_PER_CALL = 4         # notes read in one AI call
MAX_CALLS = 40             # AI calls per run at most (so a first run over hundreds of notes is spread out)
NOTE_CHARS = 2500          # characters of each note the AI reads
MAX_ENTITIES = 25          # entities kept from one note at most
HOP_NOTES = 2              # related notes Emma adds to an answer's path at most
MAX_FACTS = 6              # relation lines shown to the AI at most
SCAN_VERSION = "1"         # bump when the prompt changes, so notes are read again

SCHEMA = {
    "type": "object",
    "properties": {"notes": {"type": "array", "items": {
        "type": "object",
        "properties": {
            "id": {"type": "integer"},
            "entities": {"type": "array", "items": {"type": "object", "properties": {
                "name": {"type": "string"}, "type": {"type": "string", "enum": TYPES}},
                "required": ["name", "type"], "additionalProperties": False}},
            "relations": {"type": "array", "items": {"type": "object", "properties": {
                "from": {"type": "string"}, "kind": {"type": "string", "enum": KINDS}, "to": {"type": "string"}},
                "required": ["from", "kind", "to"], "additionalProperties": False}},
        },
        "required": ["id", "entities", "relations"], "additionalProperties": False}}},
    "required": ["notes"],
    "additionalProperties": False,
}

SYSTEM = f"""You build a small knowledge graph from a clinic website's pages. For each page given, \
list the medical and practical things it talks about, and how they relate, using ONLY what that \
page states.
- entities: short plain names a patient would use (for example "gallstones", "keyhole gallbladder \
removal", "ultrasound scan", "Manipal Hospital Whitefield"), each with a type from: {", ".join(TYPES)}. \
Up to {MAX_ENTITIES} per page, the important ones only. No generic words like "surgery", "patient" \
or "doctor" on their own, no menu items, slogans or contact details.
- relations: "from", "kind", "to", where from and to are names from that page's entities and kind \
is one of: {", ".join(KINDS)}. Only relations the page states or plainly implies.
Return one item per page with its id."""

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS entities (
    id       INTEGER PRIMARY KEY,
    type     TEXT NOT NULL,
    name     TEXT NOT NULL,
    norm     TEXT UNIQUE NOT NULL,          -- lower-case words: how a question finds it
    blocked  INTEGER NOT NULL DEFAULT 0     -- the owner deleted it: never brought back
);
CREATE TABLE IF NOT EXISTS entity_mentions (
    entity_id INTEGER NOT NULL,
    note_id   INTEGER NOT NULL,
    PRIMARY KEY (entity_id, note_id)
);
CREATE TABLE IF NOT EXISTS entity_relations (
    from_id  INTEGER NOT NULL,
    kind     TEXT NOT NULL,
    to_id    INTEGER NOT NULL,
    note_id  INTEGER NOT NULL,               -- the page that states it
    PRIMARY KEY (from_id, kind, to_id, note_id)
);
CREATE TABLE IF NOT EXISTS entity_scans (    -- which version of a note was read
    note_id  INTEGER PRIMARY KEY,
    hash     TEXT NOT NULL
);
"""

_lock = threading.Lock()
status = {}


def norm(name):
    words = re.findall(r"[a-z0-9]+", str(name).lower())
    return " ".join(w[:-1] if w.endswith("s") and len(w) > 3 and not w.endswith("ss") else w for w in words)


def note_hash(n):
    return hashlib.sha1((SCAN_VERSION + "\n" + n["title"] + "\n" + n["body"]).encode()).hexdigest()


def to_read():
    have = {r["note_id"]: r["hash"] for r in db.query("SELECT note_id, hash FROM entity_scans")}
    return [n for n in db.query("SELECT id, title, body FROM notes ORDER BY id") if have.get(n["id"]) != note_hash(n)]


def counts():
    total = db.one("SELECT count(*) n FROM notes")["n"]
    return {"notes": total, "unread": len(to_read()),
            "entities": db.one("SELECT count(*) n FROM entities WHERE blocked = 0 AND id IN "
                               "(SELECT entity_id FROM entity_mentions)")["n"],
            "relations": db.one("SELECT count(*) n FROM entity_relations")["n"]}


def entity_id(name, etype):
    key = norm(name)
    if len(key) < 3:
        return None
    row = db.one("SELECT id, blocked FROM entities WHERE norm = ?", (key,))
    if row:
        return None if row["blocked"] else row["id"]
    return db.execute("INSERT INTO entities(type, name, norm) VALUES(?, ?, ?)",
                      (etype if etype in TYPES else "other", " ".join(str(name).split())[:80], key))


def save(note, found):
    """Replace one note's entities and relations with what the AI found in it."""
    db.execute("DELETE FROM entity_mentions WHERE note_id = ?", (note["id"],))
    db.execute("DELETE FROM entity_relations WHERE note_id = ?", (note["id"],))
    names = {}
    for e in (found.get("entities") or [])[:MAX_ENTITIES]:
        eid = entity_id(e.get("name", ""), e.get("type", "other"))
        if eid:
            names[norm(e.get("name", ""))] = eid
            db.execute("INSERT OR IGNORE INTO entity_mentions(entity_id, note_id) VALUES(?, ?)", (eid, note["id"]))
    for r in found.get("relations") or []:
        a, b = names.get(norm(r.get("from", ""))), names.get(norm(r.get("to", "")))
        if a and b and a != b and r.get("kind") in KINDS:
            db.execute("INSERT OR IGNORE INTO entity_relations(from_id, kind, to_id, note_id) VALUES(?, ?, ?, ?)",
                       (a, r["kind"], b, note["id"]))
    db.execute("INSERT INTO entity_scans(note_id, hash) VALUES(?, ?) ON CONFLICT(note_id) DO UPDATE SET hash = excluded.hash",
               (note["id"], note_hash(note)))


def forget_gone():
    db.execute("DELETE FROM entity_mentions WHERE note_id NOT IN (SELECT id FROM notes)")
    db.execute("DELETE FROM entity_relations WHERE note_id NOT IN (SELECT id FROM notes)")
    db.execute("DELETE FROM entity_scans WHERE note_id NOT IN (SELECT id FROM notes)")
    db.execute("DELETE FROM entities WHERE blocked = 0 AND id NOT IN (SELECT entity_id FROM entity_mentions)")


def scan(log=print, max_calls=MAX_CALLS):
    """Read new and changed notes. Returns how many notes were read."""
    from . import brain
    s = db.get_settings()
    if not s.get(f"{s['provider']}_api_key") and not (s["provider"] == "vertex" and s.get("vertex_service_account")):
        return 0
    forget_gone()
    todo, done = to_read(), 0
    for start in range(0, min(len(todo), max_calls * NOTES_PER_CALL), NOTES_PER_CALL):
        batch = todo[start:start + NOTES_PER_CALL]
        status.update(read=done, left=len(todo) - done)
        pages = "\n\n".join(f'<page id="{n["id"]}" title="{n["title"][:150]}">\n{n["body"][:NOTE_CHARS]}\n</page>'
                            for n in batch)
        try:
            out = brain.write(s, SYSTEM, f"<pages>\n{pages}\n</pages>", SCHEMA)
        except Exception as e:
            log(f"Entity graph: reading notes failed: {e}")
            break   # a key or quota problem would fail every call the same way
        got = {item.get("id"): item for item in (out.get("notes") or []) if isinstance(item, dict)}
        for n in batch:
            save(n, got.get(n["id"], {}))
            done += 1
    forget_gone()
    return done


def run(log=print, max_calls=MAX_CALLS):
    if not _lock.acquire(blocking=False):
        return None
    try:
        status.clear()
        status["running"] = True
        n = scan(log, max_calls)
        left = len(to_read())
        status["last"] = (f"Read {n} notes for the entity graph." if n else "No new or changed notes to read.") + \
            (f" {left} still to read: press Read more now, or they are read after the next updates." if left else "")
        return n
    except Exception:
        log(traceback.format_exc())
        status["last"] = "Reading the entity graph failed. Check the AI connection in Settings."
        return 0
    finally:
        status.pop("running", None)
        _lock.release()


def is_running():
    return _lock.locked()


def start():
    if is_running():
        return False
    threading.Thread(target=run, daemon=True).start()
    return True


# ---------------------------------------------------------------- owner review
def top(limit=300):
    return db.query("""SELECT e.id, e.type, e.name, count(DISTINCT m.note_id) notes,
        (SELECT count(*) FROM entity_relations r WHERE r.from_id = e.id OR r.to_id = e.id) relations
        FROM entities e JOIN entity_mentions m ON m.entity_id = e.id WHERE e.blocked = 0
        GROUP BY e.id ORDER BY notes DESC, e.name LIMIT ?""", (limit,))


def relations_of(eid):
    return db.query("""SELECT DISTINCT a.name f, r.kind, b.name t FROM entity_relations r
        JOIN entities a ON a.id = r.from_id JOIN entities b ON b.id = r.to_id
        WHERE (r.from_id = ? OR r.to_id = ?) AND a.blocked = 0 AND b.blocked = 0 LIMIT 40""", (eid, eid))


def block(eid):
    """The owner deletes a wrong entity: its mentions and relations go, and it isn't made again."""
    db.execute("UPDATE entities SET blocked = 1 WHERE id = ?", (eid,))
    db.execute("DELETE FROM entity_mentions WHERE entity_id = ?", (eid,))
    db.execute("DELETE FROM entity_relations WHERE from_id = ? OR to_id = ?", (eid, eid))


# ---------------------------------------------------------------- answering
def in_question(question):
    """Entities the question names (whole words; "stones" finds "stone")."""
    q = " " + norm(question) + " "
    if len(q) < 5:
        return []
    rows = db.query("SELECT id, name, norm FROM entities WHERE blocked = 0 AND id IN (SELECT entity_id FROM entity_mentions)")
    found = [r for r in rows if " " + r["norm"] + " " in q]
    # "keyhole gallbladder removal" beats "gallbladder" when both are named
    return [r for r in found if not any(r is not o and " " + r["norm"] + " " in " " + o["norm"] + " " for o in found)]


def hop(question, start_note_ids, exclude=(), limit=HOP_NOTES):
    """One step along the entity graph. From the entities the question names (or, if it names
    none, those its starting notes mention), follow their relations to the entities next to them,
    and return the notes that mention those, best connected first.

    Returns (note ids, fact lines like "gallstones is treated by keyhole gallbladder removal"):
    the relations of the question's entities, then what the related pages say about their neighbours."""
    seeds = {r["id"] for r in in_question(question)}
    if not seeds and start_note_ids:
        ph = ",".join("?" * len(start_note_ids))
        seeds = {r["entity_id"] for r in db.query(
            f"SELECT entity_id FROM entity_mentions WHERE note_id IN ({ph})", list(start_note_ids))}
    if not seeds:
        return [], []
    ph = ",".join("?" * len(seeds))
    rels = db.query(f"""SELECT r.from_id, r.kind, r.to_id, a.name f, b.name t, count(*) n FROM entity_relations r
        JOIN entities a ON a.id = r.from_id JOIN entities b ON b.id = r.to_id
        WHERE (r.from_id IN ({ph}) OR r.to_id IN ({ph})) AND a.blocked = 0 AND b.blocked = 0
        GROUP BY r.from_id, r.kind, r.to_id ORDER BY n DESC""", list(seeds) * 2)
    if not rels:
        return [], []
    near = {}
    for r in rels:
        for other in (r["to_id"], r["from_id"]):
            if other not in seeds:
                near[other] = near.get(other, 0) + r["n"]
    facts = [f'{r["f"]} {KIND_WORDS.get(r["kind"], r["kind"])} {r["t"]}' for r in rels[:MAX_FACTS]]
    if not near:
        return [], facts
    # notes that mention a neighbour entity, and more so the seed too
    ph2 = ",".join("?" * len(near))
    rows = db.query(f"SELECT entity_id, note_id FROM entity_mentions WHERE entity_id IN ({ph2})", list(near))
    seed_notes = {r["note_id"] for r in db.query(f"SELECT note_id FROM entity_mentions WHERE entity_id IN ({ph})", list(seeds))}
    score = {}
    for r in rows:
        if r["note_id"] in exclude:
            continue
        score[r["note_id"]] = score.get(r["note_id"], 0) + near[r["entity_id"]] + (1 if r["note_id"] in seed_notes else 0)
    best = sorted(score, key=lambda i: (-score[i], i))[:limit]
    if best and len(facts) < MAX_FACTS:   # and what those pages say about the things next to the question's
        ph3, ph4 = ",".join("?" * len(best)), ",".join("?" * len(near))
        more = db.query(f"""SELECT DISTINCT a.name f, r.kind, b.name t FROM entity_relations r
            JOIN entities a ON a.id = r.from_id JOIN entities b ON b.id = r.to_id
            WHERE r.note_id IN ({ph3}) AND (r.from_id IN ({ph4}) OR r.to_id IN ({ph4}))
            AND a.blocked = 0 AND b.blocked = 0""", best + list(near) * 2)
        for r in more:
            line = f'{r["f"]} {KIND_WORDS.get(r["kind"], r["kind"])} {r["t"]}'
            if line not in facts and len(facts) < MAX_FACTS:
                facts.append(line)
    return best, facts
