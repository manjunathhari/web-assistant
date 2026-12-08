"""Each AI provider is called the way its API expects (SDK clients are faked; no network)."""
import json
import types as pytypes

import pytest

from assistant import brain, db

ANSWER = json.dumps({"intent": "answer", "answer": "Open 9 to 6.", "sources": []})


class Recorder:
    def __init__(self):
        self.calls = []


@pytest.fixture()
def settings(fresh_db):
    db.set_settings({"anthropic_api_key": "sk-ant-k", "openai_api_key": "sk-proj-k", "gemini_api_key": "AIza-k",
                     "vertex_api_key": "AIza-v"})
    return db.get_settings


def fake_anthropic(monkeypatch, rec):
    import anthropic

    def create(**kw):
        rec.calls.append(kw)
        return pytypes.SimpleNamespace(stop_reason="end_turn", content=[pytypes.SimpleNamespace(type="text", text=ANSWER)])

    class Client:
        def __init__(self, **kw):
            rec.client = kw
            self.messages = pytypes.SimpleNamespace(create=create)
            self.beta = pytypes.SimpleNamespace(messages=pytypes.SimpleNamespace(create=create))
    monkeypatch.setattr(anthropic, "Anthropic", Client)


@pytest.mark.parametrize("model,fallback", [("claude-opus-5-5", True), ("claude-sonnet-5-5", True),
                                            ("claude-fable-5-2", True), ("claude-haiku-5-5", False)])
def test_claude_models_and_effort(settings, monkeypatch, model, fallback):
    rec = Recorder()
    fake_anthropic(monkeypatch, rec)
    db.set_settings({"anthropic_model": model, "anthropic_effort": "high"})
    out = brain.ask_anthropic(settings(), "system", [("q1", "a1")], "question")
    kw = rec.calls[0]
    assert out["answer"] == "Open 9 to 6."
    assert kw["model"] == model and kw["output_config"]["effort"] == "high"
    assert kw["output_config"]["format"]["type"] == "json_schema"
    assert "thinking" not in kw and "temperature" not in kw
    assert ("fallbacks" in kw) is fallback
    assert [m["role"] for m in kw["messages"]] == ["user", "assistant", "user"]


def test_openai_responses_api(settings, monkeypatch):
    import openai
    rec = Recorder()

    class Client:
        def __init__(self, **kw):
            rec.client = kw
            self.responses = pytypes.SimpleNamespace(create=lambda **kw: rec.calls.append(kw) or pytypes.SimpleNamespace(
                output=[pytypes.SimpleNamespace(content=[pytypes.SimpleNamespace(type="output_text", text=ANSWER)])],
                output_text=ANSWER))
    monkeypatch.setattr(openai, "OpenAI", Client)
    db.set_settings({"openai_model": "gpt-6.2-astra", "openai_effort": "medium"})
    out = brain.ask_openai(settings(), "system", [], "question")
    kw = rec.calls[0]
    assert out["intent"] == "answer"
    assert kw["model"] == "gpt-6.2-astra" and kw["reasoning"] == {"effort": "medium"}
    assert kw["store"] is False and kw["instructions"] == "system"
    assert kw["text"]["format"]["type"] == "json_schema" and kw["text"]["format"]["strict"] is True
    assert rec.client["api_key"] == "sk-proj-k"
    db.set_settings({"openai_effort": "default"})
    brain.ask_openai(settings(), "system", [], "question")
    assert "reasoning" not in rec.calls[1]


def test_openai_refusal(settings, monkeypatch):
    import openai

    class Client:
        def __init__(self, **kw):
            self.responses = pytypes.SimpleNamespace(create=lambda **kw: pytypes.SimpleNamespace(
                output=[pytypes.SimpleNamespace(content=[pytypes.SimpleNamespace(type="refusal", refusal="no")])], output_text=""))
    monkeypatch.setattr(openai, "OpenAI", Client)
    assert brain.ask_openai(settings(), "s", [], "q")["intent"] == "not_covered"


def fake_genai(monkeypatch, rec):
    from google import genai

    class Models:
        def generate_content(self, **kw):
            rec.calls.append(kw)
            return pytypes.SimpleNamespace(text=ANSWER)

    class Client:
        def __init__(self, **kw):
            rec.client = kw
            self.models = Models()
    monkeypatch.setattr(genai, "Client", Client)


def test_gemini_api_key_and_thinking(settings, monkeypatch):
    rec = Recorder()
    fake_genai(monkeypatch, rec)
    db.set_settings({"gemini_model": "gemini-4-argon", "gemini_thinking": "high"})
    assert brain.ask_gemini(settings(), "system", [("q", "a")], "question")["intent"] == "answer"
    kw = rec.calls[0]
    assert rec.client == {"api_key": "AIza-k"}
    assert kw["model"] == "gemini-4-argon"
    assert kw["config"].thinking_config.thinking_level.value == "HIGH"
    assert kw["config"].response_mime_type == "application/json"
    assert [c.role for c in kw["contents"]] == ["user", "model", "user"]


def test_vertex_express_and_service_account(settings, monkeypatch):
    rec = Recorder()
    fake_genai(monkeypatch, rec)
    db.set_settings({"vertex_auth": "api_key", "vertex_thinking": "default"})
    brain.ask_vertex(settings(), "s", [], "q")
    assert rec.client == {"vertexai": True, "api_key": "AIza-v"}
    assert rec.calls[0]["config"].thinking_config is None

    from google.oauth2 import service_account
    monkeypatch.setattr(service_account.Credentials, "from_service_account_info",
                        classmethod(lambda cls, info, scopes: ("creds", info["client_email"], scopes)))
    sa = {"type": "service_account", "project_id": "my-proj", "client_email": "bot@my-proj.iam", "private_key": "x"}
    db.set_settings({"vertex_auth": "service_account", "vertex_service_account": json.dumps(sa), "vertex_location": "us-central1"})
    brain.ask_vertex(settings(), "s", [], "q")
    assert rec.client["vertexai"] is True and rec.client["project"] == "my-proj"
    assert rec.client["location"] == "us-central1" and rec.client["credentials"][1] == "bot@my-proj.iam"


def test_missing_keys_say_what_to_do(fresh_db):
    s = db.get_settings()
    for fn, word in [(brain.ask_anthropic, "Anthropic"), (brain.ask_openai, "OpenAI"),
                     (brain.ask_gemini, "Gemini"), (brain.ask_vertex, "Google Cloud")]:
        with pytest.raises(brain.BrainError, match=word):
            fn(s, "s", [], "q")


def test_long_page_sends_the_matching_passages():
    from assistant import brain
    body = "Dr Rao, robotic surgeon.\n" + "\n".join(f"Filler paragraph {i} about the clinic garden." for i in range(400)) \
        + "\nAwards: Dr Rao won the national surgery award in 2024.\n" + "\n".join(f"More filler {i}." for i in range(200))
    out = brain.best_passages(body, "Which award did Dr Rao win?")
    assert len(out) <= brain.NOTE_CHARS + 100
    assert out.startswith("Dr Rao, robotic surgeon.") and "national surgery award" in out
    assert brain.best_passages("short note", "anything") == "short note"


class FakeResponse:
    def __init__(self, status, payload):
        self.status_code, self._payload = status, payload
        self.text = json.dumps(payload)

    def json(self):
        return self._payload

    # as a stream (answers are streamed): the whole reply as one line
    def read(self):
        return self.text

    def iter_lines(self):
        yield json.dumps({**self._payload, "done": True})

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def fake_ollama(monkeypatch, replies):
    import httpx
    calls = []

    def post(url, json=None, timeout=None, **kw):
        calls.append({"url": url, "json": dict(json), "timeout": timeout, **kw})
        return replies.pop(0)
    monkeypatch.setattr(httpx, "post", post)
    monkeypatch.setattr(httpx, "stream", lambda method, url, json=None, timeout=None, **kw: post(url, json, timeout, **kw))
    return calls


def test_local_ollama_chat(fresh_db, monkeypatch):
    calls = fake_ollama(monkeypatch, [FakeResponse(200, {"message": {"content": "<think>hm</think>" + ANSWER}})])
    db.set_settings({"provider": "local", "local_url": "http://ollama:11434/", "local_model": "qwen3:4b"})
    s = db.get_settings()
    assert brain.ready(s)
    out = brain.ask_local(s, "system", [("q1", "a1")], "question")
    c = calls[0]
    assert out["answer"] == "Open 9 to 6."
    assert c["url"] == "http://ollama:11434/api/chat"
    assert c["json"]["model"] == "qwen3:4b" and c["json"]["think"] is False and c["json"]["stream"] is True
    assert c["json"]["options"]["num_predict"] == brain.LOCAL_ANSWER_TOKENS
    assert c["json"]["format"] == brain.ANSWER_SCHEMA
    assert [m["role"] for m in c["json"]["messages"]] == ["system", "user", "assistant", "user"]
    assert c["timeout"] == brain.ANSWER_TIMEOUT and "auth" not in c and "headers" not in c


def test_local_basic_auth_retry_without_think_and_errors(fresh_db, monkeypatch):
    calls = fake_ollama(monkeypatch, [FakeResponse(400, {"error": "model does not support thinking"}),
                                      FakeResponse(200, {"message": {"content": ANSWER}})])
    db.set_settings({"provider": "local", "local_url": "https://o.example/api/chat", "local_model": "m",
                     "local_user": "u", "local_api_key": "pw", "local_thinking": "on"})
    out = brain.write(db.get_settings(), "sys", "make it", {"type": "object"})
    assert out["intent"] == "answer"
    assert calls[0]["json"]["think"] is True and "think" not in calls[1]["json"]
    assert calls[1]["url"] == "https://o.example/api/chat" and calls[1]["auth"] == ("u", "pw")
    assert calls[1]["timeout"] == brain.WRITE_TIMEOUT
    fake_ollama(monkeypatch, [FakeResponse(404, {"error": "model 'm' not found"})])
    with pytest.raises(brain.BrainError, match="ollama pull m"):
        brain.ask_local(db.get_settings(), "s", [], "q")
    db.set_settings({"local_model": ""})
    assert not brain.ready(db.get_settings())


def test_local_sends_fewer_shorter_notes(fresh_db, monkeypatch):
    seen = {}

    def fake(s, system, hist, user, schema=brain.ANSWER_SCHEMA):
        seen["user"] = user
        return {"intent": "answer", "answer": "ok", "sources": []}
    monkeypatch.setitem(brain.PROVIDERS, "local", fake)
    db.set_settings({"provider": "local", "local_notes": "2"})
    path = {"matched": [{"id": i, "title": f"T{i}", "body": "word " * 2000} for i in range(1, 4)],
            "linked": [], "related": [], "also": [], "topic": None, "facts": [], "by": {}}
    monkeypatch.setattr(brain, "find_path", lambda q, h: path)
    brain.ask("word?")
    assert seen["user"].count("<note ") == 2
    assert len(seen["user"]) < 2 * (brain.LOCAL_NOTE_CHARS + 400)


def fake_openrouter(monkeypatch, rec, chunks=None):
    import openai

    def create(**kw):
        rec.calls.append(kw)
        if kw.get("stream"):
            return [pytypes.SimpleNamespace(choices=[pytypes.SimpleNamespace(delta=pytypes.SimpleNamespace(content=c))])
                    for c in chunks]
        return pytypes.SimpleNamespace(choices=[pytypes.SimpleNamespace(message=pytypes.SimpleNamespace(content=ANSWER))])

    class Client:
        def __init__(self, **kw):
            rec.client = kw
            self.chat = pytypes.SimpleNamespace(completions=pytypes.SimpleNamespace(create=create))
    monkeypatch.setattr(openai, "OpenAI", Client)


def test_openrouter_json_schema_and_headers(fresh_db, monkeypatch):
    rec = Recorder()
    fake_openrouter(monkeypatch, rec)
    db.set_settings({"provider": "openrouter", "openrouter_api_key": "sk-or-k", "site_url": "https://example.com"})
    s = db.get_settings()
    assert brain.ready(s)
    out = brain.ask_openrouter(s, "system", [("q1", "a1")], "question")
    kw = rec.calls[0]
    assert out["answer"] == "Open 9 to 6."
    assert rec.client["base_url"] == brain.OPENROUTER_URL and rec.client["api_key"] == "sk-or-k"
    assert rec.client["default_headers"]["HTTP-Referer"] == "https://example.com"
    assert kw["model"] == "google/gemini-3.8-flash" and kw["response_format"]["type"] == "json_schema"
    assert kw["extra_body"]["provider"]["require_parameters"] is True
    assert [m["role"] for m in kw["messages"]] == ["system", "user", "assistant", "user"]


def test_openrouter_streams(fresh_db, monkeypatch):
    rec = Recorder()
    fake_openrouter(monkeypatch, rec, ['{"intent": "answer", "answer": "Open', ' 9 to 6."', ', "sources": []}'])
    db.set_settings({"provider": "openrouter", "openrouter_api_key": "k"})
    seen = []
    out = brain.ask_openrouter(db.get_settings(), "s", [], "q", on_text=seen.append)
    assert rec.calls[0]["stream"] is True and seen[-1] == "Open 9 to 6." and out["answer"] == "Open 9 to 6."


def test_openrouter_without_key_says_what_to_do(fresh_db):
    db.set_settings({"provider": "openrouter"})
    assert not brain.ready(db.get_settings())
    with pytest.raises(brain.BrainError, match="OpenRouter API key"):
        brain.ask_openrouter(db.get_settings(), "s", [], "q")


def test_deepseek_json_mode_thinking_off_and_stream(fresh_db, monkeypatch):
    rec = Recorder()
    fake_openrouter(monkeypatch, rec, ['{"intent": "answer", "answer": "Open 9', ' to 6.", "sources": []}'])
    db.set_settings({"provider": "deepseek", "deepseek_api_key": "sk-ds"})
    s = db.get_settings()
    assert brain.ready(s)
    seen = []
    out = brain.ask_deepseek(s, "system", [], "q", on_text=seen.append)
    kw = rec.calls[0]
    assert rec.client["base_url"] == brain.DEEPSEEK_URL and kw["model"] == "deepseek-flash"
    assert kw["response_format"] == {"type": "json_object"} and kw["extra_body"] == {"thinking": {"type": "disabled"}}
    assert "JSON schema" in kw["messages"][0]["content"] and kw["stream"] is True
    assert out["answer"] == "Open 9 to 6." and seen[-1] == "Open 9 to 6."
    db.set_settings({"deepseek_thinking": "high"})
    brain.ask_deepseek(db.get_settings(), "system", [], "q")
    assert rec.calls[1]["extra_body"] == {"thinking": {"type": "enabled"}, "reasoning_effort": "high"}
