"""Admin login wall, settings, notes API, and the public orb API."""
import os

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


def test_keys_never_leave_the_server(client):
    login(client)
    keys = {"anthropic_api_key": "sk-ant-secret-1234", "openai_api_key": "sk-proj-openai-5678",
            "gemini_api_key": "AIzaGeminiKeyValue0000000000009999", "vertex_api_key": "AIzaVertexKeyValue000000000000777"}
    client.post("/admin/api/settings", json={**keys, "site_url": "https://example.com"}, headers=H)
    r = client.get("/admin/api/settings")
    for v in keys.values():
        assert v not in r.text and v[:-4] not in r.text
    s = r.json()
    assert s["key_hints"]["anthropic_api_key"] == "saved, ends …1234"
    assert "secret_key" not in s and "anthropic_api_key" not in s
    client.post("/admin/api/settings", json={"anthropic_api_key": "", "greeting": "Hello"}, headers=H)   # blank keeps it
    assert db.get_setting("anthropic_api_key") == "sk-ant-secret-1234"
    for path in ["/api/config", "/widget.js", "/admin/api/status"]:
        assert "secret" not in client.get(path).text
    client.post("/admin/api/clear-key", json={"which": "openai_api_key"}, headers=H)
    assert db.get_setting("openai_api_key") == ""


def test_keys_are_encrypted_on_disk(client):
    login(client)
    client.post("/admin/api/settings", json={"anthropic_api_key": "sk-ant-secret-1234"}, headers=H)
    raw = db.one("SELECT value FROM settings WHERE key = 'anthropic_api_key'")["value"]
    assert raw.startswith("enc:v1:") and "secret" not in raw
    with open(db.DB_PATH, "rb") as f:
        assert b"sk-ant-secret" not in f.read()


def test_old_plain_keys_get_encrypted(client):
    db.execute("INSERT OR REPLACE INTO settings(key, value) VALUES('gemini_api_key', 'AIzaPlainOldKey00000000000000000')")
    db.encrypt_old_secrets()
    assert db.one("SELECT value FROM settings WHERE key = 'gemini_api_key'")["value"].startswith("enc:v1:")
    assert db.get_setting("gemini_api_key") == "AIzaPlainOldKey00000000000000000"


def test_settings_validation(client):
    login(client)
    assert client.post("/admin/api/settings", json={"provider": "evil"}, headers=H).status_code == 400
    assert client.post("/admin/api/settings", json={"anthropic_effort": "turbo"}, headers=H).status_code == 400
    assert client.post("/admin/api/settings", json={"vertex_service_account": "not json"}, headers=H).status_code == 400
    sa = '{"type": "service_account", "private_key": "-----BEGIN PRIVATE KEY-----x-----END PRIVATE KEY-----", "project_id": "p"}'
    assert client.post("/admin/api/settings", json={"provider": "vertex", "vertex_auth": "service_account",
                                                   "vertex_service_account": sa}, headers=H).status_code == 200
    s = client.get("/admin/api/settings").json()
    assert s["key_hints"]["vertex_service_account"] == "saved" and "PRIVATE" not in str(s)
    assert set(s["choices"]) == {"anthropic", "openai", "gemini", "vertex", "local", "openrouter", "deepseek"}


def test_password_change_ends_other_sessions(client):
    login(client)
    other = TestClient(appmod.app, base_url="https://testserver")
    other.cookies.set(auth.COOKIE, client.cookies.get(auth.COOKIE), path="/admin")
    assert other.get("/admin/api/settings").status_code == 200
    r = client.post("/admin/api/password", json={"current": "correct horse", "new": "new battery staple"}, headers=H)
    assert r.status_code == 200
    assert client.get("/admin/api/settings").status_code == 200      # this browser stays logged in
    assert other.get("/admin/api/settings").status_code == 401       # the old session is gone


def test_admin_security_headers(client):
    r = client.get("/admin/login")
    assert "frame-ancestors 'none'" in r.headers["content-security-policy"]
    assert r.headers["x-frame-options"] == "DENY"
    assert "max-age" in r.headers["strict-transport-security"]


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
    monkeypatch.setitem(brain.PROVIDERS, "anthropic", fake)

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


def test_provider_errors_are_scrubbed(client, monkeypatch):
    db.set_settings({"openai_api_key": "sk-proj-verysecretvalue", "provider": "openai"})

    def leaky(s, *a):
        raise brain.BrainError("bad key sk-proj-verysecretvalue and AIzaSomeOtherGoogleKey123456789")
    monkeypatch.setitem(brain.PROVIDERS, "openai", leaky)
    login(client)
    r = client.post("/admin/api/test-ask", json={"question": "hi"}, headers=H).text
    assert "verysecret" not in r and "AIzaSome" not in r and "[hidden]" in r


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
    assert "data-mount" in r.text   # the in-the-page option (its behaviour is tested in test_widget_browser.py)


def test_oversized_requests_are_refused(client):
    r = client.post("/api/ask", content=b"x" * (appmod.MAX_REQUEST + 1), headers={"Content-Type": "application/json"})
    assert r.status_code == 413


@pytest.mark.skipif(os.name == "nt", reason="Windows has no POSIX file modes; chmod 0600 can't apply there")
def test_database_and_key_files_are_private(client):
    import stat
    from assistant import secrets_store
    login(client)
    client.post("/admin/api/settings", json={"anthropic_api_key": "sk-ant-x1234"}, headers=H)
    for path in [db.DB_PATH, secrets_store.key_path()]:
        assert stat.S_IMODE(os.stat(path).st_mode) == 0o600, path


def test_orb_graph_is_public_without_note_text(client):
    from assistant import notes
    notes.add_note("Knee surgery", "Secret price list 12345", "page", "https://x.test/knee/")
    notes.add_upload("prices.txt", b"Private upload text 999")
    r = client.get("/api/graph")
    assert r.status_code == 200
    assert "12345" not in r.text and "999" not in r.text and "prices" not in r.text
    labels = {n["group"]: n["label"] for n in r.json()["nodes"]}
    assert labels == {"website": "Knee surgery", "files": ""}


def test_owner_instructions_reach_the_model_and_aria_is_default(client, monkeypatch):
    from assistant import brain, db, notes
    seen = {}
    def fake(s, system, hist, user):
        seen["system"] = system
        return {"intent": "not_covered", "answer": "I couldn't find that. Would you like to book an appointment?", "sources": []}
    monkeypatch.setitem(brain.PROVIDERS, "anthropic", fake)
    notes.add_note("Knee", "Robotic knee surgery.", "page", "https://x.test/knee/")
    assert client.get("/api/config").json()["name"] == "Emma"
    r = client.post("/api/ask", json={"question": "Do you treat migraines?"}).json()
    assert "doctor or your surgeon" in seen["system"] and "robotic surgery" in seen["system"]
    assert r["answer"].count("ppointment") == 1   # no second appointment offer tacked on
    db.set_settings({"assistant_instructions": "Always say hello in Kannada."})
    client.post("/api/ask", json={"question": "Knee?"})
    assert "Kannada" in seen["system"] and "doctor or your surgeon" not in seen["system"]


def test_aria_switch_keeps_the_owners_own_name(fresh_db):
    from assistant import db
    db.execute("INSERT INTO settings(key, value) VALUES('assistant_name', 'Dr Rao Bot')")
    db.execute("INSERT INTO settings(key, value) VALUES('greeting', 'How may I help you?')")
    db.apply_persona_once()
    s = db.get_settings()
    assert s["assistant_name"] == "Dr Rao Bot" and s["greeting"] == "How may I help you?"


def test_aria_switch_renames_a_default_install_once(fresh_db):
    from assistant import db
    db.execute("INSERT INTO settings(key, value) VALUES('assistant_name', 'Assistant')")
    db.execute("INSERT INTO settings(key, value) VALUES('greeting', 'How may I help you?')")
    db.apply_persona_once()
    s = db.get_settings()
    assert s["assistant_name"] == "Emma" and s["greeting"].startswith("Hi, I'm Emma")
    db.set_settings({"assistant_name": "Assistant"})
    db.apply_persona_once()   # runs only once: the owner's later choice stays
    assert db.get_settings()["assistant_name"] == "Assistant"


def test_aria_install_becomes_emma_but_an_edited_greeting_stays(fresh_db):
    from assistant import db
    db.set_settings({"persona_version": "1", "assistant_name": "Aria",
                     "greeting": "Hello, I'm Aria. How may I help you?"})
    db.apply_persona_once()
    s = db.get_settings()
    assert s["assistant_name"] == "Emma" and "How may I address you" in s["greeting"]
    db.set_settings({"persona_version": "1", "assistant_name": "Aria", "greeting": "Namaste! Ask me anything."})
    db.apply_persona_once()
    s = db.get_settings()
    assert s["assistant_name"] == "Emma" and s["greeting"] == "Namaste! Ask me anything."


def test_unedited_old_prompt_is_upgraded_but_an_edited_one_stays(fresh_db):
    from assistant import db
    db.set_settings({"assistant_instructions": db.OLD_ARIA_INSTRUCTIONS[0] + "\n"})
    db.upgrade_default_prompt()
    new = db.get_settings()["assistant_instructions"]
    assert new == db.ARIA_INSTRUCTIONS and "concerned doctor" not in new and "doctor or your surgeon" in new
    db.set_settings({"assistant_instructions": "Speak Kannada. Mention the concerned doctor."})
    db.upgrade_default_prompt()
    assert db.get_settings()["assistant_instructions"].startswith("Speak Kannada")


def test_greeting_is_readable_from_any_site_but_questions_are_not(client):
    db.set_settings({"site_url": "https://example.com"})
    r = client.get("/api/config", headers={"Origin": "https://preview.builder.test"})
    assert r.headers.get("access-control-allow-origin") == "*"
    r = client.options("/api/ask", headers={"Origin": "https://preview.builder.test"})
    assert "access-control-allow-origin" not in r.headers
    r = client.options("/api/ask", headers={"Origin": "https://example.com"})
    assert r.headers.get("access-control-allow-origin") == "https://example.com"


def test_voice_log_records_event_names(client, capsys):
    r = client.post("/api/voice-log", json={"events": "open sr=true sr-start@1.0 <script>", "page": "example.com", "ua": "Chrome"})
    assert r.json() == {"ok": True}
    out = capsys.readouterr().out
    assert "voice example.com | open sr=true sr-start@1.0 script" in out


def test_stock_opener_is_dropped_but_a_name_is_kept():
    from assistant import brain
    assert brain.trim_opener("Of course, robotic surgery means smaller cuts.") == "Robotic surgery means smaller cuts."
    assert brain.trim_opener("Of course! the clinic opens at nine.") == "The clinic opens at nine."
    assert brain.trim_opener("Of course, Madhu. Colon surgery aims to remove the tumour.") == \
        "Of course, Madhu. Colon surgery aims to remove the tumour."
    assert brain.trim_opener("Of course.") == "Of course."
    assert brain.trim_opener("Yes, it is.") == "Yes, it is."
    assert "Of course" in brain.RULES


def test_appointment_phone_card(client, monkeypatch):
    """A visitor who asks for an appointment gets the Appointment Phone Card: Call and WhatsApp links."""
    db.set_settings({"anthropic_api_key": "k"})
    seen = {}

    def fake(s, system, hist, user):
        seen["system"] = system
        if "book" in user.lower():
            return {"intent": "appointment", "answer": "You can call or WhatsApp us to book.", "sources": [3]}
        return {"intent": "not_covered", "answer": "I don't have that information.", "sources": []}
    monkeypatch.setitem(brain.PROVIDERS, "anthropic", fake)

    r = client.post("/api/ask", json={"question": "Can I book a consultation?"}).json()
    assert '"appointment"' in seen["system"]
    assert r["intent"] == "appointment" and r["sources"] == []
    assert r["appointment_card"]["phone"] == "+91 8884200030"
    assert r["appointment_card"]["tel"] == "tel:+918884200030"
    assert r["appointment_card"]["whatsapp"].startswith("https://wa.me/918884200030?text=")
    assert "Would you like" not in r["answer"]   # no extra offer tacked on
    # the Book Online Card comes with it: button text only, full links behind them
    assert [l["label"] for l in r["appointment_card"]["online"]] == ["Practo Link for Appointment", "Manipal Whitefield Appointment"]
    assert r["appointment_card"]["online"][0]["url"] == "https://www.practo.com/bangalore/doctor/manjunath-haridas-gastrointestinal-surgeon"

    # the AI filed it as "not covered", but the visitor plainly asked: the card still shows
    r = client.post("/api/ask", json={"question": "I need an appoitment"}).json()
    assert r["intent"] == "appointment" and "appointment_card" in r
    # a question that only mentions an appointment is not a request to book one
    for q in ("Do I need an appointment for a scan?", "What is the consultation fee?"):
        r = client.post("/api/ask", json={"question": q}).json()
        assert r["intent"] == "not_covered" and "appointment_card" not in r, q
    # other unknowns keep the old behaviour
    r = client.post("/api/ask", json={"question": "Do you sell car insurance?"}).json()
    assert r["intent"] == "not_covered" and "appointment_card" not in r

    # the owner's own numbers, WhatsApp on a different line
    login(client)
    assert client.post("/admin/api/settings", json={"appointment_phone": "+91 80 1234 5678",
                                                     "appointment_whatsapp": "+91 99000 11122"}, headers=H).status_code == 200
    c = client.post("/api/ask", json={"question": "book an appointment"}).json()["appointment_card"]
    assert c["tel"] == "tel:+918012345678" and c["whatsapp"].startswith("https://wa.me/919900011122?")

    # no number: only the Book Online Card
    db.set_settings({"appointment_phone": ""})
    c = client.post("/api/ask", json={"question": "book an appointment"}).json()["appointment_card"]
    assert "tel" not in c and len(c["online"]) == 2
    # bad lines are skipped (not https, no button text)
    db.set_settings({"book_online_links": "Clinic | https://clinic.example/book\nnot a link\nEvil | javascript:alert(1)\n | https://x.example"})
    c = client.post("/api/ask", json={"question": "book an appointment"}).json()["appointment_card"]
    assert c["online"] == [{"label": "Clinic", "url": "https://clinic.example/book"}]
    # nothing to offer: no card, and the AI is not told about it
    db.set_settings({"book_online_links": ""})
    r = client.post("/api/ask", json={"question": "book an appointment"}).json()
    assert r["intent"] == "not_covered" and "appointment_card" not in r
    assert '"appointment"' not in seen["system"]
