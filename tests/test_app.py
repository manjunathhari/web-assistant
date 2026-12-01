"""Admin login wall, settings, notes API, and the public orb API."""
import pytest
from fastapi.testclient import TestClient

from assistant import app as appmod, auth, brain, db

H = {"X-Admin": "1"}


@pytest.fixture()
def client(fresh_db, monkeypatch):
    monkeypatch.setattr(auth, "_setup_code", None)
    monkeypatch.setattr(auth, "SETUP_CODE_PATH", str(fresh_db.DB_PATH) + ".code")
    auth._fails.clear()
    appmod._ask_hits.clear()
    with TestClient(appmod.app, base_url="https://testserver") as c:
        yield c


def login(c):
    code = auth.setup_code()
    r = c.post("/admin/api/setup", json={"code": code, "username": "owner", "password": "correct horse"}, headers=H)
    assert r.status_code == 200, r.text


def test_everything_admin_is_behind_login(client):
    assert client.get("/admin", follow_redirects=False).headers["location"] == "/admin/setup"
    for path in ["/admin/api/settings", "/admin/api/notes", "/admin/api/pages", "/admin/api/status", "/admin/api/runs"]:
        assert client.get(path).status_code == 401, path
    assert client.post("/admin/api/update", headers=H).status_code == 401
    assert client.get("/admin/galaxy/index.html", follow_redirects=False).status_code == 303
    assert client.get("/admin/preview", follow_redirects=False).status_code == 303


def test_setup_needs_code_then_login_works(client):
    auth.setup_code()
    r = client.post("/admin/api/setup", json={"code": "WRONG", "username": "x", "password": "longpassword1"}, headers=H)
    assert r.status_code == 403
    login(client)
    assert client.get("/admin").status_code == 200
    assert client.post("/admin/api/setup", json={"code": "x", "username": "y", "password": "longpassword1"}, headers=H).status_code == 400
    client.post("/admin/api/logout", headers=H)
    client.cookies.clear()
    assert client.get("/admin/api/settings").status_code == 401
    assert client.post("/admin/api/login", json={"username": "owner", "password": "nope"}, headers=H).status_code == 401
    assert client.post("/admin/api/login", json={"username": "owner", "password": "correct horse"}, headers=H).status_code == 200
    assert client.get("/admin/api/settings").json()["user"] == "owner"


def test_login_lockout(client):
    login(client)
    client.cookies.clear()
    for _ in range(auth.MAX_FAILS):
        client.post("/admin/api/login", json={"username": "owner", "password": "bad"}, headers=H)
    r = client.post("/admin/api/login", json={"username": "owner", "password": "correct horse"}, headers=H)
    assert r.status_code == 429


def test_admin_writes_need_header(client):
    login(client)
    assert client.post("/admin/api/settings", json={"greeting": "Hi"}).status_code == 403


def test_keys_are_masked_and_kept(client):
    login(client)
    client.post("/admin/api/settings", json={"anthropic_api_key": "sk-ant-secret-1234", "site_url": "https://example.com"}, headers=H)
    s = client.get("/admin/api/settings").json()
    assert s["anthropic_api_key"].endswith("1234") and "secret" not in s["anthropic_api_key"]
    assert "secret_key" not in s
    client.post("/admin/api/settings", json={"anthropic_api_key": s["anthropic_api_key"], "greeting": "Hello"}, headers=H)
    assert db.get_setting("anthropic_api_key") == "sk-ant-secret-1234"
    assert "secret" not in client.get("/api/config").text


def test_notes_crud_and_upload(client):
    login(client)
    nid = client.post("/admin/api/notes", json={"title": "Hours", "body": "Open 9 to 6"}, headers=H).json()["id"]
    assert client.put(f"/admin/api/notes/{nid}", json={"title": "Hours", "body": "Open 8 to 8"}, headers=H).status_code == 200
    assert client.get(f"/admin/api/notes/{nid}").json()["body"] == "Open 8 to 8"
    r = client.post("/admin/api/upload", files=[("files", ("faq.txt", b"Parking is free for patients.", "text/plain"))], headers=H)
    assert r.json()["results"][0]["ok"]
    assert len(client.get("/admin/api/notes?search=parking").json()) == 1
    assert client.delete(f"/admin/api/notes/{nid}", headers=H).status_code == 200
    assert client.get(f"/admin/api/notes/{nid}").status_code == 404


def test_orb_answers_and_offers_appointment(client, monkeypatch):
    db.set_settings({"site_url": "https://clinic.example", "anthropic_api_key": "k",
                     "appointment_text": "Would you like to book an appointment?", "appointment_url": "https://clinic.example/book"})
    from assistant import notes
    nid = notes.add_note("Clinic hours", "The clinic is open Monday to Saturday, 9 am to 6 pm.", "page", "https://clinic.example/")
    seen = {}

    def fake(s, system, hist, user):
        seen["user"] = user
        if "hours" in user.lower() or "open" in user.lower():
            return {"intent": "answer", "answer": "We're open Monday to Saturday, 9 to 6.", "sources": [nid]}
        return {"intent": "not_covered", "answer": "I don't have that information.", "sources": []}
    monkeypatch.setattr(brain, "ask_anthropic", fake)

    r = client.post("/api/ask", json={"question": "When are you open?"}, headers={"Origin": "https://clinic.example"})
    assert r.status_code == 200
    assert r.json()["intent"] == "answer" and "Monday" in r.json()["answer"]
    assert "Clinic hours" in seen["user"]
    assert r.headers["access-control-allow-origin"] == "https://clinic.example"

    r = client.post("/api/ask", json={"question": "Do you sell car insurance?"}).json()
    assert r["intent"] == "not_covered"
    assert r["appointment_url"] == "https://clinic.example/book"
    assert "book an appointment" in r["answer"]


def test_orb_cors_only_for_the_owners_site(client):
    db.set_settings({"site_url": "https://www.clinic.example"})
    ok = client.options("/api/ask", headers={"Origin": "https://clinic.example", "Access-Control-Request-Method": "POST"})
    assert ok.headers.get("access-control-allow-origin") == "https://clinic.example"
    bad = client.options("/api/ask", headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "POST"})
    assert "access-control-allow-origin" not in bad.headers


def test_setup_problem_is_hidden_from_visitors(client):
    db.set_settings({"anthropic_api_key": ""})
    r = client.post("/api/ask", json={"question": "hello"}).json()
    assert r["intent"] == "not_covered" and "setup_error" not in r and "API key" not in r["answer"]


def test_ask_rate_limit(client, monkeypatch):
    monkeypatch.setattr(brain, "ask", lambda q, h=None: {"answer": "ok", "intent": "small_talk", "sources": []})
    codes = [client.post("/api/ask", json={"question": "hi"}).status_code for _ in range(appmod.ASK_PER_MINUTE + 1)]
    assert codes[-1] == 429 and codes[0] == 200


def test_widget_is_public(client):
    r = client.get("/widget.js")
    assert r.status_code == 200 and "attachShadow" in r.text
