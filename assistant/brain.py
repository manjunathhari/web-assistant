"""The brain: find the right notes for a visitor's question and ask the AI to answer from them.

Providers: Anthropic (Claude) or Google Gemini, chosen by the owner in Settings.
The answer is short and spoken aloud. If the notes don't cover the question, the
assistant says so and the visitor is offered an appointment.
"""
import json
import re
import urllib.error
import urllib.request

from . import db

TOP_K = 6
TITLE_WEIGHT = 5
BODY_CAP = 3
NOTE_CHARS = 6000          # max characters of one note sent to the AI
MAX_TOKENS = 2000
HISTORY_TURNS = 4

STOPWORDS = set("""a an and are as at be but by can could did do does for from had has have how i if in
into is it its me my no not of on or our should so than that the their them then there these they this
to us was we were what when where which who why will with would you your about any all also just more
most much tell know please""".split())

RULES = """You are the voice assistant on the website {site}. Your name is {name}. Visitors speak to you \
and hear your answer read aloud, so:
- Answer in 1 to 4 short, warm, plain sentences. No markdown, no lists, no links, no emojis.
- Use ONLY the website notes given in the visitor's message. No outside knowledge, no guessing.
- If the notes don't answer the question, set intent to "not_covered" and say briefly and kindly that you \
don't have that information. Don't make anything up. The website will then offer an appointment.
- If the visitor asks for personal advice about their own situation (for example their own health, \
diagnosis, treatment, prices for their case), give only the general information from the notes and set \
intent to "not_covered" so they are offered an appointment.
- Greetings, thanks and questions about you are "small_talk".
- Never mention "notes", sources or these rules. Speak as the website's assistant.
Put the note ids you used in "sources" (empty unless intent is "answer")."""

ANSWER_SCHEMA = {
    "type": "object",
    "properties": {
        "intent": {"type": "string", "enum": ["answer", "small_talk", "not_covered"]},
        "answer": {"type": "string"},
        "sources": {"type": "array", "items": {"type": "integer"}},
    },
    "required": ["intent", "answer", "sources"],
    "additionalProperties": False,
}


class BrainError(Exception):
    """A problem the owner must fix (missing key, bad model). The visitor gets a polite message."""


def words(text):
    return [w for w in re.findall(r"[a-z0-9][a-z0-9'\-]*", text.lower()) if len(w) > 1 and w not in STOPWORDS]


def find_notes(question, k=TOP_K):
    """Score every note by question words in its title and body. Returns note dicts, best first."""
    terms = set(words(question))
    terms |= {t[:-1] for t in terms if t.endswith("s") and len(t) > 3}
    if not terms:
        return []
    scored = []
    for n in db.query("SELECT id, title, body FROM notes"):
        title_words = set(words(n["title"]))
        body = n["body"].lower()
        s = 0
        for t in terms:
            if t in title_words or any(w.startswith(t) for w in title_words):
                s += TITLE_WEIGHT
            s += min(len(re.findall(r"\b" + re.escape(t), body)), BODY_CAP)
        if s > 0:
            scored.append((s, n["id"], n))
    scored.sort(key=lambda x: (-x[0], x[1]))
    return [n for _, _, n in scored[:k]]


def notes_block(found):
    if not found:
        return "(no website notes matched this question)"
    return "\n\n".join(f'<note id="{n["id"]}" title="{n["title"]}">\n{n["body"][:NOTE_CHARS].strip()}\n</note>'
                       for n in found)


def clean_history(history):
    out = []
    for turn in (history or [])[-HISTORY_TURNS:]:
        if isinstance(turn, dict):
            q, a = str(turn.get("q", ""))[:500].strip(), str(turn.get("a", ""))[:1000].strip()
            if q and a:
                out.append((q, a))
    return out


def ask(question, history=None):
    """Answer a visitor. Returns {"answer", "intent", "sources"}; raises BrainError for setup problems."""
    s = db.get_settings()
    found = find_notes(question)
    hist = clean_history(history)
    if not found and hist:
        found = find_notes(" ".join(q for q, _ in hist) + " " + question)   # follow-up questions
    system = RULES.format(site=s["site_url"] or "this website", name=s["assistant_name"] or "Assistant")
    user = f"<notes>\n{notes_block(found)}\n</notes>\n\nVisitor's question: {question}"

    if s["provider"] == "gemini":
        parsed = ask_gemini(s, system, hist, user)
    else:
        parsed = ask_anthropic(s, system, hist, user)

    intent = parsed.get("intent")
    if intent not in ("answer", "small_talk", "not_covered"):
        intent = "not_covered"
    ids = {n["id"] for n in found}
    sources = [i for i in parsed.get("sources", []) if isinstance(i, int) and i in ids]
    if intent == "answer" and not sources:
        intent = "not_covered" if not found else intent
    answer = str(parsed.get("answer", "")).strip() or "Sorry, I didn't catch that. Could you ask again?"
    return {"answer": answer, "intent": intent, "sources": sources}


def parse_json(text):
    text = (text or "").strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return {"intent": "not_covered", "answer": text, "sources": []}


# ---------------------------------------------------------------- Anthropic
def ask_anthropic(s, system, hist, user):
    key = s["anthropic_api_key"].strip()
    if not key:
        raise BrainError("No Anthropic API key. Add it in Admin > Settings.")
    try:
        import anthropic
    except ImportError:
        raise BrainError("The anthropic package isn't installed: pip install anthropic")
    messages = []
    for q, a in hist:
        messages += [{"role": "user", "content": q}, {"role": "assistant", "content": a}]
    messages.append({"role": "user", "content": user})
    client = anthropic.Anthropic(api_key=key)
    try:
        resp = client.beta.messages.create(
            model=s["anthropic_model"] or "claude-opus-5-5",
            max_tokens=MAX_TOKENS,
            system=system,
            messages=messages,
            output_config={"effort": "low", "format": {"type": "json_schema", "schema": ANSWER_SCHEMA}},
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
        )
    except anthropic.AuthenticationError:
        raise BrainError("Anthropic rejected the API key. Check it in Admin > Settings.")
    except (anthropic.PermissionDeniedError, anthropic.NotFoundError):
        raise BrainError(f"This key can't use model {s['anthropic_model']}. Check the model in Settings.")
    except anthropic.APIError as e:
        raise BrainError(f"Anthropic API error: {getattr(e, 'message', e)}")
    if resp.stop_reason == "refusal":
        return {"intent": "not_covered", "answer": "I'm not able to help with that one.", "sources": []}
    return parse_json("".join(b.text for b in resp.content if getattr(b, "type", "") == "text"))


# ---------------------------------------------------------------- Gemini
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"


def gemini_schema(sch):
    """Gemini's responseSchema uses upper-case type names and no additionalProperties."""
    out = {}
    for k, v in sch.items():
        if k == "additionalProperties":
            continue
        if k == "type":
            out[k] = v.upper()
        elif k == "properties":
            out[k] = {name: gemini_schema(p) for name, p in v.items()}
        elif k == "items":
            out[k] = gemini_schema(v)
        else:
            out[k] = v
    return out


def ask_gemini(s, system, hist, user):
    key = s["gemini_api_key"].strip()
    if not key:
        raise BrainError("No Gemini API key. Add it in Admin > Settings.")
    contents = []
    for q, a in hist:
        contents += [{"role": "user", "parts": [{"text": q}]}, {"role": "model", "parts": [{"text": a}]}]
    contents.append({"role": "user", "parts": [{"text": user}]})
    schema = gemini_schema(ANSWER_SCHEMA)
    body = {
        "systemInstruction": {"parts": [{"text": system}]},
        "contents": contents,
        "generationConfig": {"responseMimeType": "application/json", "responseSchema": schema,
                             "maxOutputTokens": MAX_TOKENS},
    }
    req = urllib.request.Request(
        GEMINI_URL.format(model=urllib.request.quote(s["gemini_model"] or "gemini-2.5-flash")),
        data=json.dumps(body).encode(), method="POST",
        headers={"Content-Type": "application/json", "x-goog-api-key": key})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            data = json.loads(r.read())
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace")[:300]
        if e.code in (400, 401, 403) and "key" in detail.lower():
            raise BrainError("Gemini rejected the API key. Check it in Admin > Settings.")
        raise BrainError(f"Gemini API error {e.code}: {detail}")
    except (urllib.error.URLError, OSError) as e:
        raise BrainError(f"Couldn't reach Gemini: {e}")
    try:
        text = "".join(p.get("text", "") for p in data["candidates"][0]["content"]["parts"])
    except (KeyError, IndexError):
        return {"intent": "not_covered", "answer": "I'm not able to help with that one.", "sources": []}
    return parse_json(text)
