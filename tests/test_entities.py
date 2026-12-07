"""The entity graph: the AI lists what the pages talk about and how it relates; Emma hops one step."""
import re

from assistant import brain, db, entities, updater
from tests.test_app import H, client, login  # noqa: F401
from tests.test_learning import page

# What the fake AI "finds" in each page, by title
FOUND = {
    "Jaundice": {"entities": [{"name": "Jaundice", "type": "symptom"}, {"name": "bile duct stones", "type": "condition"}],
                 "relations": [{"from": "bile duct stones", "kind": "causes", "to": "jaundice"}]},
    "ERCP": {"entities": [{"name": "Bile duct stone", "type": "condition"}, {"name": "ERCP", "type": "procedure"}],
             "relations": [{"from": "bile duct stone", "kind": "treated_by", "to": "ERCP"},
                           {"from": "ERCP", "kind": "related_to", "to": "nothing named on this page"}]},
    "Knee replacement": {"entities": [{"name": "knee arthritis", "type": "condition"}, {"name": "surgery", "type": "other"}],
                         "relations": []},
}


def liver_site():
    return {
        "jaundice": page("/jaundice/", "Jaundice", "Yellow skin and eyes. Often bile duct stones block the bile."),
        "ercp": page("/ercp/", "ERCP", "A camera through the mouth clears the bile duct. Stones are pulled out with a basket."),
        "knee": page("/knee/", "Knee replacement", "Robotic knee replacement for arthritis."),
    }


def fake_ai(calls):
    def fake(s, system, hist, user, schema=brain.ANSWER_SCHEMA):
        calls.append((schema, user))
        if schema is entities.SCHEMA:
            pages = re.findall(r'<page id="(\d+)" title="([^"]*)"', user)
            return {"notes": [{"id": int(i), **FOUND.get(t, {"entities": [], "relations": []})} for i, t in pages]}
        return {"intent": "answer", "answer": "Stones in the bile duct.", "sources": []}
    return fake


def test_the_ai_reads_notes_into_entities_and_relations(fresh_db, monkeypatch):
    db.set_settings({"anthropic_api_key": "k"})
    ids = liver_site()
    calls = []
    monkeypatch.setitem(brain.PROVIDERS, "anthropic", fake_ai(calls))
    assert entities.run(log=lambda *_: None) == 3
    c = entities.counts()
    # "bile duct stones" and "Bile duct stone" are one entity; the relation to a name the page
    # didn't list is dropped
    assert c["unread"] == 0 and c["relations"] == 2
    names = {e["name"]: e for e in entities.top()}
    assert "Jaundice" in names and "ERCP" in names and names["bile duct stones"]["notes"] == 2
    # nothing changed: no AI call; a note changes: only it is read again
    n = len(calls)
    assert entities.run(log=lambda *_: None) == 0 and len(calls) == n
    db.execute("UPDATE notes SET body = body || ' More.' WHERE id = ?", (ids["ercp"],))
    assert entities.run(log=lambda *_: None) == 1
    # a deleted note takes its mentions with it; an entity nobody mentions goes
    db.execute("DELETE FROM notes WHERE id = ?", (ids["knee"],))
    entities.run(log=lambda *_: None)
    assert "knee arthritis" not in {e["name"] for e in entities.top()}


def test_no_ai_key_reads_nothing(fresh_db):
    liver_site()
    assert entities.run(log=lambda *_: None) == 0 and entities.counts()["entities"] == 0


def test_emma_hops_to_a_related_page_with_the_facts(fresh_db, monkeypatch):
    db.set_settings({"anthropic_api_key": "k"})
    ids = liver_site()
    calls = []
    monkeypatch.setitem(brain.PROVIDERS, "anthropic", fake_ai(calls))
    entities.run(log=lambda *_: None)
    path = brain.find_path("What causes jaundice?")
    assert [n["id"] for n in path["matched"]] == [ids["jaundice"]]
    # the ERCP page has none of the question's words and no link: the entity graph finds it
    assert [n["id"] for n in path["related"]] == [ids["ercp"]] and path["by"][ids["ercp"]] == "entity"
    assert "bile duct stones causes Jaundice" in path["facts"]
    assert "bile duct stones is treated by ERCP" in path["facts"]
    out = brain.ask("What causes jaundice?")
    user = calls[-1][1]
    assert f'<note id="{ids["ercp"]}" found="related"' in user and "<facts>" in user
    assert out["path"]["related"] == [ids["ercp"]] and "facts" not in out["path"]


def test_a_deleted_entity_stays_deleted(fresh_db, monkeypatch):
    db.set_settings({"anthropic_api_key": "k"})
    ids = liver_site()
    monkeypatch.setitem(brain.PROVIDERS, "anthropic", fake_ai([]))
    entities.run(log=lambda *_: None)
    eid = db.one("SELECT id FROM entities WHERE norm = 'bile duct stone'")["id"]
    entities.block(eid)   # the step from jaundice to the ERCP page is gone
    assert brain.find_path("What causes jaundice?")["related"] == []
    db.execute("UPDATE notes SET body = body || ' Again.' WHERE id = ?", (ids["ercp"],))
    entities.run(log=lambda *_: None)
    assert "bile duct stones" not in {e["name"] for e in entities.top()}
    assert brain.find_path("What causes jaundice?")["related"] == []


def test_a_broken_entity_graph_never_breaks_an_answer(fresh_db, monkeypatch):
    ids = liver_site()

    def boom(*a, **k):
        raise RuntimeError("bad table")
    monkeypatch.setattr(entities, "hop", boom)
    path = brain.find_path("What causes jaundice?")
    assert [n["id"] for n in path["matched"]] == [ids["jaundice"]] and path["related"] == []


def test_owner_sees_and_deletes_entities_in_admin(client, monkeypatch):
    db.set_settings({"anthropic_api_key": "k"})
    liver_site()
    monkeypatch.setitem(brain.PROVIDERS, "anthropic", fake_ai([]))
    login(client)
    j = client.get("/admin/api/learning").json()["entities"]
    assert j["unread"] == 3 and j["entities"] == 0 and j["on"]
    entities.run(log=lambda *_: None)
    j = client.get("/admin/api/learning").json()["entities"]
    assert j["unread"] == 0 and j["entities"] >= 3
    stone = [e for e in j["list"] if e["name"] == "bile duct stones"][0]
    d = client.get(f"/admin/api/entities/{stone['id']}").json()
    assert {"from": "bile duct stones", "kind": "is treated by", "to": "ERCP"} in d["relations"]
    assert {n["title"] for n in d["notes"]} == {"Jaundice", "ERCP"}
    assert client.delete(f"/admin/api/entities/{stone['id']}", headers=H).status_code == 200
    assert client.delete(f"/admin/api/entities/{stone['id']}", headers=H).status_code == 200   # stays blocked
    assert "bile duct stones" not in {e["name"] for e in client.get("/admin/api/learning").json()["entities"]["list"]}
    assert client.post("/admin/api/settings", json={"entity_graph": "maybe"}, headers=H).status_code == 400
    assert client.post("/admin/api/settings", json={"entity_graph": "off"}, headers=H).status_code == 200
    # the visitor's answer never carries the facts
    r = client.post("/api/ask", json={"question": "What causes jaundice?"}).json()
    assert "facts" not in r


def test_an_update_reads_entities_unless_switched_off(fresh_db, monkeypatch):
    seen = []
    monkeypatch.setattr(entities, "run", lambda log=print: seen.append(1) or 2)
    monkeypatch.setattr(updater.webdata, "crawl", lambda *a, **k: {"pages": 0, "errors": 0})
    monkeypatch.setattr(updater.topics, "run", lambda log=print: 0)
    db.set_settings({"site_url": "https://clinic.test"})
    rid = updater.run_update()
    assert seen and "2 notes read for the entity graph" in db.one("SELECT message FROM runs WHERE id = ?", (rid,))["message"]
    db.set_settings({"entity_graph": "off"})
    seen.clear()
    updater.run_update()
    assert not seen
