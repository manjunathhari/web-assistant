"""Emma's defined answer path, topic summaries, and the unanswered-questions list."""
import json
import os
import re

import pytest

from fastapi.testclient import TestClient  # noqa: F401  (client fixture comes from test_app)

from assistant import brain, db, notes, questions, topics
from tests.test_app import H, client, login  # noqa: F401

SITE = "https://clinic.test"


def page(path, title, body):
    return notes.add_note(title, f"Source: {SITE}{path}\n\n{body}", "page", f"{SITE}{path}")


def link(a, b):
    db.execute("INSERT OR IGNORE INTO page_links(from_url, to_url) VALUES(?, ?)", (f"{SITE}{a}", f"{SITE}{b}"))


def gallbladder_site():
    """Three gallbladder pages linked together, a recovery page they both link to, and an unlinked page."""
    ids = {
        "stones": page("/gallstones/", "Gallstones", "Gallstones form in the gallbladder. Gallstones cause pain after "
                       "fatty meals. Gallbladder removal treats gallstones. Gallbladder surgery is keyhole surgery."),
        "lap": page("/lap-chole/", "Laparoscopic gallbladder removal", "Gallbladder removal by keyhole surgery. "
                    "The gallbladder comes out through small cuts. Gallstones do not come back after removal."),
        "robot": page("/robotic-gallbladder/", "Robotic gallbladder surgery", "Robotic gallbladder surgery uses small "
                      "cuts. Gallbladder removal with the robot is precise. Gallstones are the usual reason."),
        "care": page("/after-surgery/", "After your operation", "Most people go home the next day. "
                     "Walk a little every day. Return to work in one to two weeks."),
        "knee": page("/knee/", "Knee replacement", "Robotic knee replacement for arthritis of the knee."),
    }
    for a, b in [("/gallstones/", "/lap-chole/"), ("/gallstones/", "/robotic-gallbladder/"),
                 ("/lap-chole/", "/robotic-gallbladder/"), ("/lap-chole/", "/after-surgery/"),
                 ("/robotic-gallbladder/", "/after-surgery/")]:
        link(a, b)
    return ids


def test_path_starts_from_word_matches_then_follows_links(fresh_db):
    ids = gallbladder_site()
    path = brain.find_path("How is gallbladder removal for gallstones done?")
    matched = [n["id"] for n in path["matched"]]
    assert set(matched) == {ids["stones"], ids["lap"], ids["robot"]}
    # the recovery page has none of the question's words, but two starting pages link to it
    assert [n["id"] for n in path["linked"]] == [ids["care"]]
    assert ids["knee"] not in [n["id"] for k in ("matched", "linked", "also") for n in path[k]]
    assert path["topic"] is None   # no approved summary yet


def test_a_page_linked_once_needs_the_questions_words(fresh_db):
    a = page("/a/", "Hernia repair", "Hernia repair with mesh.")
    b = page("/b/", "Clinic photos", "Pictures of the building.")
    link("/a/", "/b/")
    path = brain.find_path("hernia repair")
    assert [n["id"] for n in path["matched"]] == [a] and path["linked"] == []
    assert b not in [n["id"] for n in path["also"]]


def test_the_ai_gets_labelled_notes_and_the_answer_carries_the_path(client, monkeypatch):
    db.set_settings({"site_url": SITE, "anthropic_api_key": "k"})
    ids = gallbladder_site()
    seen = {}

    def fake(s, system, hist, user):
        seen.update(system=system, user=user)
        return {"intent": "answer", "answer": "It is done through small cuts.", "sources": [ids["lap"]]}
    monkeypatch.setitem(brain.PROVIDERS, "anthropic", fake)
    r = client.post("/api/ask", json={"question": "How is gallbladder removal for gallstones done?"}).json()
    assert 'found="matched"' in seen["user"] and f'<note id="{ids["care"]}" found="linked"' in seen["user"]
    assert "found=\"linked\"" in seen["system"] and "<summary>" in seen["system"]
    assert r["sources"] == [ids["lap"]]
    assert r["path"]["linked"] == [ids["care"]] and set(r["path"]["matched"]) == {ids["stones"], ids["lap"], ids["robot"]}
    assert "Gallstones form" not in json.dumps(r["path"])   # ids only, never note text


def test_only_approved_summaries_reach_the_ai(fresh_db, monkeypatch):
    db.set_settings({"anthropic_api_key": "k"})
    ids = gallbladder_site()
    calls = []

    def fake(s, system, hist, user, schema=brain.ANSWER_SCHEMA):
        calls.append(user)
        if schema is topics.SCHEMA:
            return {"title": "Gallbladder surgery", "summary": "These pages explain gallstones and how the "
                    "gallbladder is removed by keyhole or robotic surgery.", "gap": "How much does it cost?"}
        return {"intent": "answer", "answer": "Small cuts.", "sources": [ids["lap"]]}
    monkeypatch.setitem(brain.PROVIDERS, "anthropic", fake)

    groups = topics.groups()
    assert sorted([ids["stones"], ids["lap"], ids["robot"]]) in [g[:3] if len(g) == 3 else g for g in groups] or \
        any({ids["stones"], ids["lap"], ids["robot"]} <= set(g) for g in groups)
    assert all(ids["knee"] not in g for g in groups)
    assert topics.draft_all(log=lambda *_: None) >= 1
    t = [t for t in topics.all_topics() if ids["lap"] in t["note_ids"]][0]
    assert t["status"] == "draft" and t["gap"] == "How much does it cost?"
    assert "Gallbladder surgery" not in brain.ask("gallbladder removal gallstones")["answer"]
    assert "<summary" not in calls[-1]          # a draft is not used

    topics.approve(t["id"])
    out = brain.ask("gallbladder removal gallstones")
    assert '<summary title="Gallbladder surgery"' in calls[-1]
    assert out["path"]["topic"]["title"] == "Gallbladder surgery"
    assert "How much does it cost" not in calls[-1]   # the gap is for the owner only

    # nothing changed: no new AI call; a page changes: back to draft for review
    n = len(calls)
    assert topics.draft_all(log=lambda *_: None) == 0 and len(calls) == n
    notes.edit_note(ids["lap"], "Laparoscopic gallbladder removal", "Changed text about gallbladder removal gallstones.")
    assert topics.draft_all(log=lambda *_: None) == 1
    assert topics.get(t["id"])["status"] == "draft"

    # an owner-edited summary is never rewritten
    topics.edit(t["id"], "My title", "My own words about gallbladder surgery on this site.")
    notes.edit_note(ids["stones"], "Gallstones", "Changed again about gallbladder removal gallstones.")
    topics.draft_all(log=lambda *_: None)
    assert topics.get(t["id"])["title"] == "My title"


def test_summaries_are_skipped_without_an_ai_key(fresh_db):
    gallbladder_site()
    assert topics.draft_all(log=lambda *_: None) == 0


def test_deleted_notes_leave_their_summary(fresh_db):
    ids = gallbladder_site()
    tid = db.execute("INSERT INTO topics(title, body, note_ids, status, updated_at) VALUES('T', 'B', ?, 'approved', 0)",
                     (json.dumps([ids["stones"], ids["lap"], ids["robot"]]),))
    notes.delete_note(ids["robot"])
    topics.prune()
    assert topics.get(tid) is None   # too few notes left and the owner never edited it


def test_unanswered_questions_are_listed_for_the_owner(client, monkeypatch):
    db.set_settings({"anthropic_api_key": "k", "appointment_text": "Would you like to book an appointment?"})
    monkeypatch.setitem(brain.PROVIDERS, "anthropic",
                        lambda *a, **k: {"intent": "not_covered", "answer": "I don't have that.", "sources": []})
    for q in ["Do you treat migraines?", "do you treat MIGRAINES", "Is parking free?"]:
        client.post("/api/ask", json={"question": q})
    login(client)
    client.post("/admin/api/test-ask", json={"question": "Owner testing something"}, headers=H)   # not logged
    j = client.get("/admin/api/learning").json()
    assert [(q["question"], q["asked"]) for q in j["questions"]] == [("Do you treat migraines?", 2), ("Is parking free?", 1)]
    assert client.get("/admin/api/status").json()["counts"]["questions"] == 2

    mig, park = j["questions"]
    nid = client.post(f"/admin/api/questions/{mig['id']}/note", headers=H).json()["id"]
    assert notes.get_note(nid)["title"] == "Do you treat migraines?"
    client.post(f"/admin/api/questions/{park['id']}/dismiss", headers=H)
    assert client.get("/admin/api/learning").json()["questions"] == []

    client.post("/api/ask", json={"question": "Is parking free?"})          # dismissed stays dismissed
    client.post("/api/ask", json={"question": "Do you treat migraines?"})   # the note didn't answer it
    assert [q["question"] for q in client.get("/admin/api/learning").json()["questions"]] == ["Do you treat migraines?"]


def test_answered_questions_are_not_logged(client, monkeypatch):
    nid = notes.add_note("Hours", "Open 9 to 6.", "page", f"{SITE}/")
    db.set_settings({"anthropic_api_key": "k"})
    monkeypatch.setitem(brain.PROVIDERS, "anthropic",
                        lambda *a, **k: {"intent": "answer", "answer": "Nine to six.", "sources": [nid]})
    client.post("/api/ask", json={"question": "What are your hours?"})
    assert questions.count_open() == 0


def test_owner_reviews_summaries_in_admin(client):
    ids = gallbladder_site()
    tid = db.execute("INSERT INTO topics(title, body, gap, note_ids, status, updated_at) VALUES('T', 'Body text', 'Gap?', ?, 'draft', 0)",
                     (json.dumps([ids["stones"], ids["lap"], ids["robot"]]),))
    assert client.get("/admin/api/learning").status_code == 401
    assert client.post(f"/admin/api/topics/{tid}/approve", json={}, headers=H).status_code == 401
    login(client)
    t = client.get("/admin/api/learning").json()["topics"][0]
    assert [n["title"] for n in t["notes"]] == ["Gallstones", "Laparoscopic gallbladder removal", "Robotic gallbladder surgery"]
    assert client.post(f"/admin/api/topics/{tid}/approve", json={"approved": True}, headers=H).status_code == 200
    assert topics.get(tid)["status"] == "approved"
    client.put(f"/admin/api/topics/{tid}", json={"title": "New", "body": "New body text"}, headers=H)
    assert topics.get(tid)["edited"] == 1 and topics.get(tid)["title"] == "New"
    assert client.post("/admin/api/topics/draft", headers=H).status_code == 400   # no AI key yet
    client.delete(f"/admin/api/topics/{tid}", headers=H)
    assert topics.get(tid) is None


class ConceptModel:
    """A stand-in for the bge model: each concept is one direction, and words that mean the same
    thing share it, so "keyhole" and "laparoscopic" land close together."""
    CONCEPTS = [{"keyhole", "laparoscopic", "laparoscopy", "minimally"}, {"gallbladder", "gallstones", "bile"},
                {"knee", "joint", "arthritis"}, {"parking", "car"}, {"home", "recovery", "walk", "work"}]

    def embed(self, texts):
        import numpy as np
        for t in texts:
            v = np.full(len(self.CONCEPTS) + 1, 0.05, dtype=np.float32)
            for w in re.findall(r"[a-z]+", t.lower()):
                for i, c in enumerate(self.CONCEPTS):
                    if w in c:
                        v[i] += 1
            yield v


def meaning_on(monkeypatch):
    """Meaning search with the stand-in model, so it runs where fastembed isn't installed
    (the Windows build). It still needs numpy."""
    pytest.importorskip("numpy")
    from assistant import vectors
    monkeypatch.setenv("MEANING_SEARCH", "on")
    monkeypatch.setattr(vectors, "enabled", lambda: True)
    monkeypatch.setattr(vectors, "model", lambda: ConceptModel())
    monkeypatch.setattr(vectors, "_matrix", {"key": None, "ids": None, "m": None})
    monkeypatch.setattr(vectors, "_broken", {"until": 0.0, "rerank_until": 0.0})
    monkeypatch.setattr(vectors, "reranker", no_reranker)   # tests that rerank put in their own
    return vectors


def no_reranker():
    raise RuntimeError("no reranker in this test")


def test_meaning_search_finds_pages_without_the_same_words(fresh_db, monkeypatch):
    meaning_on(monkeypatch)
    lap = page("/lap-hernia/", "Laparoscopic hernia repair", "A laparoscopic repair through small cuts.")
    page("/knee/", "Knee replacement", "Robotic knee replacement for arthritis.")
    assert brain.score_notes("Do you do keyhole operations?") == {}      # no page has the word "keyhole"
    found = brain.find_path("Do you do keyhole operations?")               # changed notes are embedded first
    assert [n["id"] for n in found["matched"]] == [lap] and found["by"][lap] == "meaning"


def test_words_and_meaning_together_lead(fresh_db, monkeypatch):
    meaning_on(monkeypatch)
    ids = gallbladder_site()
    p = brain.find_path("gallbladder removal")
    assert p["by"][p["matched"][0]["id"]] == "words and meaning"
    assert ids["knee"] not in [n["id"] for k in ("matched", "linked", "also") for n in p[k]]
    assert brain.path_ids(p)["by"][str(p["matched"][0]["id"])] == "words and meaning"


def test_meaning_search_follows_note_changes(fresh_db, monkeypatch):
    vectors = meaning_on(monkeypatch)
    nid = page("/p/", "Parking", "Car parking is free.")
    assert vectors.refresh(log=lambda *_: None) == 1 and vectors.refresh(log=lambda *_: None) == 0
    notes.edit_note(nid, "Knee", "Knee joint arthritis.")
    assert nid in vectors.search("arthritis of the joint")          # re-embedded when it changed
    notes.delete_note(nid)
    assert vectors.search("arthritis of the joint") == {}
    assert db.one("SELECT count(*) n FROM note_vectors")["n"] == 0


def test_meaning_search_off_or_broken_leaves_word_search(fresh_db, monkeypatch):
    from assistant import vectors
    ids = gallbladder_site()
    assert vectors.search("gallbladder") == {}                      # off in tests by default
    monkeypatch.setenv("MEANING_SEARCH", "on")

    def broken():
        raise RuntimeError("model file missing")
    monkeypatch.setattr(vectors, "model", broken)
    monkeypatch.setattr(vectors, "reranker", broken)
    monkeypatch.setattr(vectors, "_broken", {"until": 0.0, "rerank_until": 0.0})
    assert vectors.search("gallbladder") == {}
    assert ids["stones"] in [n["id"] for n in brain.find_path("gallstones")["matched"]]


def test_the_home_page_is_not_followed_or_summarised(fresh_db):
    ids = gallbladder_site()
    home = page("/", "Home", "Welcome. Gallbladder, hernia, knee and colon surgery.")
    for i in range(10):
        page(f"/other{i}/", f"Other {i}", "Something else entirely.")
    for path in ["/gallstones/", "/lap-chole/", "/robotic-gallbladder/", "/after-surgery/", "/knee/"] + \
            [f"/other{i}/" for i in range(10)]:
        link("/", path)
    p = brain.find_path("How is gallbladder removal for gallstones done?")
    assert home not in [n["id"] for n in p["linked"]]
    assert all(home not in g for g in topics.groups())
    assert any({ids["stones"], ids["lap"], ids["robot"]} <= set(g) for g in topics.groups())


def test_owner_asks_for_a_summary_on_a_topic_with_a_length(client, monkeypatch):
    db.set_settings({"anthropic_api_key": "k"})
    ids = gallbladder_site()
    seen = {}

    def fake(s, system, hist, user, schema=brain.ANSWER_SCHEMA):
        seen.update(system=system, user=user)
        return {"title": "Gallbladder recovery", "summary": "After keyhole or robotic gallbladder removal most "
                "people go home the next day and are back at work within two weeks.", "gap": "When can I drive?"}
    monkeypatch.setitem(brain.PROVIDERS, "anthropic", fake)
    login(client)
    r = client.post("/admin/api/topics/ask", json={"topic": "recovery after gallbladder removal", "words": 60}, headers=H)
    assert r.status_code == 200, r.text
    t = topics.get(r.json()["id"])
    assert t["status"] == "draft" and t["prompt"] == "recovery after gallbladder removal" and t["words"] == 60
    assert ids["lap"] in t["note_ids"] and ids["knee"] not in t["note_ids"]
    assert "about 60 words" in seen["system"] and "Synthesise, don't stitch" in seen["system"]
    assert '"recovery after gallbladder removal"' in seen["user"]
    assert client.post("/admin/api/topics/ask", json={"topic": "zebra"}, headers=H).status_code == 400   # nothing on it
    assert topics.word_limit(5000) == topics.MAX_WORDS and topics.word_limit("x") == 100

    # an update keeps an asked-for summary on its own topic, and redrafts it on that topic if its pages change
    notes.edit_note(ids["lap"], "Laparoscopic gallbladder removal", "Changed: gallbladder removal through small cuts.")
    seen.clear()
    topics.draft_all(log=lambda *_: None)
    assert topics.get(t["id"])["prompt"] == "recovery after gallbladder removal"


def test_approved_summaries_are_their_own_point_in_the_galaxy(client, monkeypatch, tmp_path):
    ids = gallbladder_site()
    tid = db.execute("INSERT INTO topics(title, body, note_ids, status, updated_at) VALUES('Gallbladder surgery', "
                     "'Secret summary body text', ?, 'draft', 0)", (json.dumps([ids["stones"], ids["lap"]]),))
    node = topics.node_id(tid)
    assert node not in {n["id"] for n in client.get("/api/graph").json()["nodes"]}   # drafts aren't shown
    login(client)
    client.post(f"/admin/api/topics/{tid}/approve", json={"approved": True}, headers=H)
    g = client.get("/api/graph").json()
    dot = [n for n in g["nodes"] if n["id"] == node][0]
    assert dot["group"] == "summary" and dot["label"] == "Gallbladder surgery"
    assert {(l["source"], l["target"]) for l in g["links"] if node in (l["source"], l["target"])} == \
        {(ids["stones"], node), (ids["lap"], node)}
    assert "Secret summary body" not in json.dumps(g)          # title only
    assert node not in notes.adjacency()                         # Emma's link-following never lands on it
    # an answer that uses it lights its dot
    assert brain.path_ids(brain.find_path("gallbladder removal gallstones"))["topic"]["node"] == node
    # and the admin Knowledge Galaxy gets it as a note of its own
    notes.export_galaxy()
    files = os.listdir(os.path.join(notes.NOTES_DIR, "summaries"))
    assert len(files) == 1 and "Gallbladder surgery" in files[0]


def test_old_databases_get_the_new_topic_columns(tmp_path):
    import sqlite3
    path = str(tmp_path / "old.db")
    c = sqlite3.connect(path)
    c.execute("CREATE TABLE topics (id INTEGER PRIMARY KEY, title TEXT NOT NULL, body TEXT NOT NULL, gap TEXT NOT NULL DEFAULT '', "
              "note_ids TEXT NOT NULL, fingerprint TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'draft', "
              "edited INTEGER NOT NULL DEFAULT 0, updated_at REAL NOT NULL)")
    c.commit(); c.close()
    db.connect(path)
    cols = {r["name"] for r in db.query("PRAGMA table_info(topics)")}
    assert {"prompt", "words"} <= cols


class WordOverlapReranker:
    """A stand-in cross-encoder: scores a note by how many of the question's words it has,
    with a big bonus for the word "answer", so the test can see the reranker's order win."""
    def rerank(self, query, docs):
        q = set(re.findall(r"[a-z]+", query.lower()))
        for d in docs:
            w = set(re.findall(r"[a-z]+", d.lower()))
            yield len(q & w) + (10 if "answer" in w else 0)


def test_the_reranker_picks_the_starting_pages(fresh_db, monkeypatch):
    vectors = meaning_on(monkeypatch)
    monkeypatch.setattr(vectors, "reranker", lambda: WordOverlapReranker())
    many = [page(f"/g{i}/", f"Gallbladder page {i}", "Gallbladder gallbladder gallbladder surgery.") for i in range(5)]
    best = page("/best/", "Recovery", "Gallbladder recovery answer: home the next day.")
    path = brain.find_path("gallbladder recovery")
    assert path["matched"][0]["id"] == best and path.get("reranked")
    assert len(many) == 5


def test_reranking_off_or_broken_keeps_the_fused_order(fresh_db, monkeypatch):
    vectors = meaning_on(monkeypatch)
    ids = gallbladder_site()
    plain = [n["id"] for n in brain.find_path("gallbladder removal")["matched"]]

    def broken():
        raise RuntimeError("no model")
    monkeypatch.setattr(vectors, "reranker", broken)
    p = brain.find_path("gallbladder removal")
    assert [n["id"] for n in p["matched"]] == plain and not p.get("reranked")
    monkeypatch.setenv("RERANK", "off")
    monkeypatch.setattr(vectors, "_broken", {"until": 0.0, "rerank_until": 0.0})
    assert vectors.rerank("x", [{"id": ids["lap"], "title": "t", "body": "b"}]) == {}


def test_long_notes_are_cut_into_overlapping_parts():
    from assistant import vectors
    body = "\n".join(f"Sentence number {i} about gallbladder surgery and recovery at home." for i in range(60))
    parts = vectors.parts({"title": "T", "body": body})
    assert len(parts) > 2
    first_end = parts[0].splitlines()[-1]
    assert first_end.split()[-1] in parts[1]   # the second part starts with the end of the first
