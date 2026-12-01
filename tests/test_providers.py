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
