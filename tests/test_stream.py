"""The local model's answer is spoken a sentence at a time; server env settings; the short rules."""
import json

import pytest
from fastapi.testclient import TestClient

from assistant import app as appmod, auth, brain, db


@pytest.fixture()
def client(fresh_db, monkeypatch):
    monkeypatch.setattr(auth, "_setup_code", None)
    monkeypatch.setattr(auth, "SETUP_CODE_PATH", str(fresh_db.DB_PATH) + ".code")
    appmod._ask_hits.clear()
    with TestClient(appmod.app, base_url="https://testserver") as c:
        yield c


def test_partial_answer_reads_json_still_being_written():
    assert brain.partial_answer('{"intent": "answer", "ans') == ""
    assert brain.partial_answer('{"intent": "answer", "answer": "Dr. Haridas \\"Manj') == 'Dr. Haridas "Manj'
    assert brain.partial_answer('{"answer": "caf\\u00') == "caf"
    assert brain.partial_answer('{"answer": "line\\') == "line"


def test_whole_sentences_skip_titles():
    t = "Dr. Haridas operates on Monday. He also sees patients"
    assert appmod.whole_sentences(t, 0) == len("Dr. Haridas operates on Monday.")
    assert appmod.whole_sentences("No sentence ends yet", 0) == 0
    assert appmod.rest_after("One. Two. Three.", "One. Two.") == "Three."
    assert appmod.rest_after("Changed text.", "Something else.") == "Changed text."


def test_ask_stream_sends_sentences_then_the_rest(client, monkeypatch):
    def fake_ask(question, history=None, on_text=None):
        for so_far in ["Of course, robotic", "Of course, robotic surgery uses small cuts. ",
                       "Of course, robotic surgery uses small cuts. Recovery is faster. Most"]:
            on_text(so_far)
        return {"answer": "Robotic surgery uses small cuts. Recovery is faster. Most go home in a day.",
                "intent": "answer", "sources": [], "path": None, "facts": ["x"]}
    monkeypatch.setattr(brain, "ask", fake_ask)
    r = client.post("/api/ask-stream", json={"question": "What is robotic surgery?"})
    lines = [json.loads(l) for l in r.text.splitlines() if l.strip()]
    assert [l["say"] for l in lines if "say" in l] == ["Robotic surgery uses small cuts.", "Recovery is faster."]
    done = lines[-1]
    assert done["rest"] == "Most go home in a day."
    assert done["done"]["answer"].startswith("Robotic surgery") and "facts" not in done["done"]


def test_ask_stream_without_streaming_provider_sends_everything_at_the_end(client, monkeypatch):
    monkeypatch.setattr(brain, "ask", lambda q, history=None, on_text=None:
                        {"answer": "Hello there.", "intent": "small_talk", "sources": [], "path": None})
    lines = [json.loads(l) for l in client.post("/api/ask-stream", json={"question": "hi"}).text.splitlines()]
    assert len(lines) == 1 and lines[0]["rest"] == "Hello there."
    assert client.post("/api/ask-stream", json={"question": ""}).status_code == 400


def test_local_stream_calls_on_text(fresh_db, monkeypatch):
    import httpx
    chunks = ['{"intent": "answer", ', '"answer": "Open 9', ' to 6. Closed Sunday."', ', "sources": []}']

    class Resp:
        status_code = 200
        def iter_lines(self):
            for i, c in enumerate(chunks):
                yield json.dumps({"message": {"content": c}, "done": i == len(chunks) - 1})
        def __enter__(self): return self
        def __exit__(self, *a): return False
    sent = {}
    monkeypatch.setattr(httpx, "stream", lambda method, url, json=None, **kw: (sent.update(json), Resp())[1])
    db.set_settings({"provider": "local", "local_model": "qwen3.5:4b"})
    seen = []
    out = brain.ask_local(db.get_settings(), "s", [], "q", on_text=seen.append)
    assert sent["stream"] is True and out["answer"] == "Open 9 to 6. Closed Sunday."
    assert seen[-1] == "Open 9 to 6. Closed Sunday." and seen[0] == "Open 9"


def test_env_settings_win(fresh_db, monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "ollama")
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://ollama-s9os-ollama-1:11434")
    monkeypatch.setenv("OLLAMA_MODEL", "qwen3.5:4b")
    db.set_settings({"provider": "anthropic", "local_model": "other"})
    s = db.get_settings()
    assert (s["provider"], s["local_url"], s["local_model"]) == ("local", "http://ollama-s9os-ollama-1:11434", "qwen3.5:4b")
    monkeypatch.setenv("LLM_PROVIDER", "claude")
    assert db.get_settings()["provider"] == "anthropic"


def test_local_gets_the_short_rules(fresh_db, monkeypatch):
    seen = {}

    def fake(s, system, hist, user, schema=brain.ANSWER_SCHEMA, on_text=None):
        seen["system"] = system
        return {"intent": "small_talk", "answer": "Hi.", "sources": []}
    monkeypatch.setitem(brain.PROVIDERS, "local", fake)
    db.set_settings({"provider": "local", "assistant_instructions": "x" * 5000})
    brain.ask("hello")
    assert len(seen["system"]) < len(brain.RULES) + brain.LOCAL_INSTRUCTIONS_CHARS
    assert "found=" not in seen["system"]


def test_local_stream_stops_once_the_json_is_complete(fresh_db, monkeypatch):
    import httpx
    read = []

    class Resp:
        status_code = 200
        def iter_lines(self):
            for c in ['{"intent": "small_talk", "answer": "Hi.", "sources": []}', "\n\n", "\n\n\n"]:
                read.append(c)
                yield json.dumps({"message": {"content": c}, "done": False})
        def __enter__(self): return self
        def __exit__(self, *a): return False
    monkeypatch.setattr(httpx, "stream", lambda method, url, json=None, **kw: Resp())
    db.set_settings({"provider": "local"})
    out = brain.ask_local(db.get_settings(), "s", [], "q")
    assert out["answer"] == "Hi." and len(read) == 1
