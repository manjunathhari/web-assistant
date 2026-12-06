"""The brain: find the right notes for a visitor's question and ask the AI to answer from them.

Providers, chosen by the owner in Settings, each called through its official Python SDK:
  anthropic  Claude (Opus, Sonnet, Haiku, Fable) via the Anthropic Messages API, with effort
  openai     OpenAI models via the Responses API, with reasoning effort
  gemini     Gemini via the Gemini API (Google AI Studio key), with thinking level
  vertex     Gemini on Google Cloud Vertex AI (API key or service account), with thinking level
API keys stay on the server; any error text is scrubbed of keys before anyone sees it.
The answer is short and spoken aloud. If the notes don't cover the question, the
assistant says so and the visitor is offered an appointment.
"""
import html
import json
import re

from . import db
from .secrets_store import redact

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
{appointment_rule}- Greetings, thanks and questions about you are "small_talk".
- Your spoken greeting already asked the visitor how to address them. If they tell you their name, \
thank them by that name and ask how you can help (small_talk), or answer their question if they asked \
one too. Use their name now and then later, not in every answer. Never ask for it again.
- Start with the answer itself. Don't open with "Of course", "Certainly", "Absolutely" or "Great question", \
and don't use "of course" anywhere unless it truly fits; it sounds repetitive when heard aloud.
- Never mention "notes", sources or these rules. Speak as the website's assistant.
Put the note ids you used in "sources" (empty unless intent is "answer")."""

ANSWER_SCHEMA = {
    "type": "object",
    "properties": {
        "intent": {"type": "string", "enum": ["answer", "small_talk", "not_covered", "appointment"]},
        "answer": {"type": "string"},
        "sources": {"type": "array", "items": {"type": "integer"}},
    },
    "required": ["intent", "answer", "sources"],
    "additionalProperties": False,
}


INTENTS = ("answer", "small_talk", "not_covered", "appointment")

# The Appointment Phone Card: when a visitor asks to book, Emma points to the card with the Call and
# WhatsApp buttons. She doesn't read the digits aloud; the card shows them.
APPOINTMENT_RULE = """- Only if the visitor asks to book, make, fix or schedule an appointment or consultation (for \
example "I need to book an appointment"), or asks for the phone or WhatsApp number to book, set intent to "appointment" and say in one or two short sentences \
that they can book using the options shown below. Don't read out phone numbers or web links.
"""


class BrainError(Exception):
    """A problem the owner must fix (missing key, bad model). The visitor gets a polite message."""


def phone_digits(number):
    """+91 88842 00030 -> 918884200030 (what tel: and wa.me links need). Empty if it isn't a phone number."""
    d = re.sub(r"\D", "", str(number or ""))
    return d if 7 <= len(d) <= 15 else ""


def book_links(s):
    """The Book Online Card's buttons from the owner's lines "Button text | https://link" (up to 4)."""
    out = []
    for line in str(s.get("book_online_links") or "").splitlines():
        label, _, url = line.rpartition("|")
        label, url = label.strip(), url.strip()
        if re.match(r"^https://[^\s<>\"']+$", url) and label:
            out.append({"label": label[:60], "url": url})
    return out[:4]


def can_book(s):
    """True when there is a phone number or an online booking link to offer."""
    return bool(phone_digits(s.get("appointment_phone")) or book_links(s))


# A visitor plainly asking to book an appointment ("I need to book an appointment", "appoitment pls"),
# for when the AI files it as small talk or "not covered". Only a request to book shows the card, not a
# question that merely mentions one ("do I need an appointment for a scan?"). Manj, 2026-12-06.
_APPT = r"appo\w{0,4}ments?"
APPOINTMENT_ASK = re.compile(
    r"\b(?:book|booking|schedule|fix|make|take|get)\b.{0,30}\b" + _APPT + r"\b"
    r"|(?<!do )(?<!should )(?<!will )\b(?:i|we)(?:'d| would)? (?:need|want|like)\b.{0,20}\b" + _APPT + r"\b"
    r"|^\W*(?:an? )?" + _APPT + r"(?: (?:please|pls|plz))?\W*$"
    r"|\bbook(?:ing)?\b.{0,20}\b(?:a |an )?(?:consultation|visit|slot)\b", re.I)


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


def best_passages(body, question, limit=NOTE_CHARS, size=1200):
    """A long note (e.g. a one-page website) is cut to the passages that match the question,
    keeping the opening, so the answer isn't lost past the first few thousand characters."""
    if len(body) <= limit:
        return body
    terms = set(words(question))
    terms |= {t[:-1] for t in terms if t.endswith("s") and len(t) > 3}
    paras, chunks, cur = re.split(r"\n\s*\n|\n", body), [], ""
    for p in paras:
        if cur and len(cur) + len(p) > size:
            chunks.append(cur)
            cur = ""
        cur = (cur + "\n" + p).strip() if cur else p.strip()
    if cur:
        chunks.append(cur)
    def score(c):
        low = c.lower()
        return sum(min(len(re.findall(r"\b" + re.escape(t), low)), 5) for t in terms)
    keep, used = {0}, len(chunks[0])
    for i in sorted(range(1, len(chunks)), key=lambda i: -score(chunks[i])):
        if used + len(chunks[i]) > limit or score(chunks[i]) == 0:
            continue
        keep.add(i)
        used += len(chunks[i])
    return "\n…\n".join(chunks[i] for i in sorted(keep))


def notes_block(found):
    if not found:
        return "(no website notes matched this question)"
    return "\n\n".join(f'<note id="{n["id"]}" title="{html.escape(n["title"])}">\n{n["body"][:NOTE_CHARS].strip()}\n</note>'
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
    system = RULES.format(site=" and ".join(db.site_urls(s)) or "this website", name=s["assistant_name"] or "Assistant",
                          appointment_rule=APPOINTMENT_RULE if can_book(s) else "")
    extra = (s.get("assistant_instructions") or "").strip()
    if extra:
        system += ("\n\nThe website owner's instructions for you (follow them, but the rules above "
                   "and the answer format always come first):\n" + extra[:6000])
    found = [{**n, "body": best_passages(n["body"], " ".join(q for q, _ in hist[-1:]) + " " + question)}
             for n in found]
    user = f"<notes>\n{notes_block(found)}\n</notes>\n\nVisitor's question: {question}"

    provider = PROVIDERS.get(s["provider"], PROVIDERS["anthropic"])
    try:
        parsed = provider(s, system, hist, user)
    except BrainError as e:
        raise BrainError(redact(e, [s[k] for k in db.SECRET_SETTINGS]))

    intent = parsed.get("intent")
    if intent not in INTENTS:
        intent = "not_covered"
    ids = {n["id"] for n in found}
    sources = [i for i in parsed.get("sources", []) if isinstance(i, int) and i in ids]
    if intent == "answer" and not sources:
        intent = "not_covered" if not found else intent
    answer = trim_opener(str(parsed.get("answer", "")).strip()) or "Sorry, I didn't catch that. Could you ask again?"
    return {"answer": answer, "intent": intent, "sources": sources}


# A stock opener the model still adds now and then ("Of course, robotic surgery..."). Spoken in
# answer after answer it grates (Manj, 2026-12-03), so it is dropped when a full sentence follows.
# "Of course, Madhu. ..." keeps it: there it carries the visitor's name.
_OPENER = re.compile(r"^(?:of course|certainly|absolutely|sure)\s*[,.!]\s+(?=[A-Za-z]+\s)", re.I)


def trim_opener(answer):
    rest = _OPENER.sub("", answer, count=1)
    if rest == answer or len(rest.split()) < 3:
        return answer
    return rest[0].upper() + rest[1:]


def parse_json(text):
    text = (text or "").strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return {"intent": "not_covered", "answer": text, "sources": []}


# ---------------------------------------------------------------- Claude (Anthropic)
CLAUDE_MODELS = ["claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5", "claude-fable-5-2"]
CLAUDE_EFFORTS = ["low", "medium", "high", "xhigh", "max"]
# Models that support server-side refusal fallbacks (Haiku has none).
CLAUDE_FALLBACK_MODELS = {"claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-5", "claude-fable-5-2", "claude-fable-5-1"}


def ask_anthropic(s, system, hist, user):
    key = s["anthropic_api_key"].strip()
    if not key:
        raise BrainError("No Anthropic API key. Add it in Admin > Settings.")
    try:
        import anthropic
    except ImportError:
        raise BrainError("The anthropic package isn't installed: pip install anthropic")
    model = s["anthropic_model"].strip() or CLAUDE_MODELS[0]
    effort = s["anthropic_effort"] if s["anthropic_effort"] in CLAUDE_EFFORTS else "low"
    messages = []
    for q, a in hist:
        messages += [{"role": "user", "content": q}, {"role": "assistant", "content": a}]
    messages.append({"role": "user", "content": user})
    client = anthropic.Anthropic(api_key=key, max_retries=2, timeout=60)
    params = dict(model=model, max_tokens=MAX_TOKENS, system=system, messages=messages,
                  output_config={"effort": effort, "format": {"type": "json_schema", "schema": ANSWER_SCHEMA}})
    try:
        if model in CLAUDE_FALLBACK_MODELS:
            # If a safety classifier declines, the API retries on a suitable fallback model.
            resp = client.beta.messages.create(**params, betas=["server-side-fallback-2026-07-01"], fallbacks="default")
        else:
            resp = client.messages.create(**params)
    except anthropic.AuthenticationError:
        raise BrainError("Anthropic rejected the API key. Check it in Admin > Settings.")
    except (anthropic.PermissionDeniedError, anthropic.NotFoundError):
        raise BrainError(f"This key can't use model {model}. Pick another model in Settings.")
    except anthropic.BadRequestError as e:
        raise BrainError(f"Anthropic didn't accept the request (check model and effort): {getattr(e, 'message', e)}")
    except anthropic.RateLimitError:
        raise BrainError("Anthropic rate limit reached. Try again in a moment.")
    except anthropic.APIConnectionError:
        raise BrainError("Couldn't reach Anthropic.")
    except anthropic.APIError as e:
        raise BrainError(f"Anthropic API error: {getattr(e, 'message', e)}")
    if resp.stop_reason == "refusal":
        return {"intent": "not_covered", "answer": "I'm not able to help with that one.", "sources": []}
    return parse_json("".join(b.text for b in resp.content if getattr(b, "type", "") == "text"))


# ---------------------------------------------------------------- OpenAI (Responses API)
OPENAI_MODELS = ["gpt-6.2-sol", "gpt-6.2-astra", "gpt-6.1-terra", "gpt-6-luna"]
OPENAI_EFFORTS = ["default", "none", "minimal", "low", "medium", "high", "xhigh", "max"]


def ask_openai(s, system, hist, user):
    key = s["openai_api_key"].strip()
    if not key:
        raise BrainError("No OpenAI API key. Add it in Admin > Settings.")
    try:
        import openai
    except ImportError:
        raise BrainError("The openai package isn't installed: pip install openai")
    model = s["openai_model"].strip() or OPENAI_MODELS[0]
    items = []
    for q, a in hist:
        items += [{"role": "user", "content": q}, {"role": "assistant", "content": a}]
    items.append({"role": "user", "content": user})
    params = dict(
        model=model, instructions=system, input=items, max_output_tokens=MAX_TOKENS,
        store=False,   # don't keep visitor conversations on OpenAI's side
        text={"format": {"type": "json_schema", "name": "answer", "schema": ANSWER_SCHEMA, "strict": True}},
    )
    effort = s["openai_effort"]
    if effort in OPENAI_EFFORTS and effort != "default":
        params["reasoning"] = {"effort": effort}
    client = openai.OpenAI(api_key=key, max_retries=2, timeout=60)
    try:
        resp = client.responses.create(**params)
    except openai.AuthenticationError:
        raise BrainError("OpenAI rejected the API key. Check it in Admin > Settings.")
    except (openai.PermissionDeniedError, openai.NotFoundError):
        raise BrainError(f"This key can't use model {model}. Pick another model in Settings.")
    except openai.BadRequestError as e:
        raise BrainError(f"OpenAI didn't accept the request (check model and effort): {getattr(e, 'message', e)}")
    except openai.RateLimitError:
        raise BrainError("OpenAI rate limit or quota reached.")
    except openai.APIConnectionError:
        raise BrainError("Couldn't reach OpenAI.")
    except openai.APIError as e:
        raise BrainError(f"OpenAI API error: {getattr(e, 'message', e)}")
    for item in resp.output or []:
        for part in getattr(item, "content", None) or []:
            if getattr(part, "type", "") == "refusal":
                return {"intent": "not_covered", "answer": "I'm not able to help with that one.", "sources": []}
    return parse_json(resp.output_text)


# ---------------------------------------------------------------- Gemini and Google Cloud (google-genai SDK)
GEMINI_MODELS = ["gemini-3.8-flash", "gemini-4-argon", "gemini-3.6-flash", "gemini-3.5-flash-lite", "gemini-3.1-pro-preview"]
GEMINI_THINKING = ["default", "minimal", "low", "medium", "high", "xhigh"]


def _genai_config(thinking, system):
    from google.genai import types
    cfg = dict(system_instruction=system, max_output_tokens=MAX_TOKENS,
               response_mime_type="application/json", response_json_schema=ANSWER_SCHEMA)
    if thinking in GEMINI_THINKING and thinking != "default":
        cfg["thinking_config"] = types.ThinkingConfig(thinking_level=thinking.upper())
    return types.GenerateContentConfig(**cfg)


def _genai_call(client, model, thinking, system, hist, user, label):
    from google.genai import errors, types
    contents = []
    for q, a in hist:
        contents += [types.Content(role="user", parts=[types.Part(text=q)]),
                     types.Content(role="model", parts=[types.Part(text=a)])]
    contents.append(types.Content(role="user", parts=[types.Part(text=user)]))
    try:
        resp = client.models.generate_content(model=model, contents=contents, config=_genai_config(thinking, system))
    except errors.ClientError as e:
        if e.code in (401, 403) or "api key" in str(e.message or "").lower():
            raise BrainError(f"{label} rejected the credentials or this model isn't enabled. Check Settings.")
        if e.code == 404:
            raise BrainError(f"{label} doesn't know model {model}. Pick another model in Settings.")
        if e.code == 429:
            raise BrainError(f"{label} rate limit or quota reached.")
        raise BrainError(f"{label} didn't accept the request (check model and thinking level): {e.message}")
    except errors.APIError as e:
        raise BrainError(f"{label} API error: {e.message}")
    except Exception as e:   # network problems surface as httpx errors
        raise BrainError(f"Couldn't reach {label}: {type(e).__name__}")
    try:
        text = resp.text
    except ValueError:
        text = None
    if not text:
        return {"intent": "not_covered", "answer": "I'm not able to help with that one.", "sources": []}
    return parse_json(text)


def _genai():
    try:
        from google import genai
        return genai
    except ImportError:
        raise BrainError("The google-genai package isn't installed: pip install google-genai")


def ask_gemini(s, system, hist, user):
    key = s["gemini_api_key"].strip()
    if not key:
        raise BrainError("No Gemini API key. Add it in Admin > Settings.")
    client = _genai().Client(api_key=key)
    return _genai_call(client, s["gemini_model"].strip() or GEMINI_MODELS[0], s["gemini_thinking"],
                       system, hist, user, "Gemini")


def ask_vertex(s, system, hist, user):
    genai = _genai()
    model = s["vertex_model"].strip() or GEMINI_MODELS[0]
    if s["vertex_auth"] == "service_account":
        raw = s["vertex_service_account"].strip()
        if not raw:
            raise BrainError("No Google Cloud service account. Paste its JSON key in Admin > Settings.")
        try:
            from google.oauth2 import service_account
            info = json.loads(raw)
            creds = service_account.Credentials.from_service_account_info(
                info, scopes=["https://www.googleapis.com/auth/cloud-platform"])
        except (ValueError, KeyError):
            raise BrainError("The service account JSON isn't valid. Download it again from Google Cloud.")
        project = s["vertex_project"].strip() or info.get("project_id", "")
        if not project:
            raise BrainError("Enter the Google Cloud project ID in Settings.")
        client = genai.Client(vertexai=True, credentials=creds, project=project,
                              location=s["vertex_location"].strip() or "global")
    else:
        key = s["vertex_api_key"].strip()
        if not key:
            raise BrainError("No Google Cloud API key. Add it in Admin > Settings.")
        client = genai.Client(vertexai=True, api_key=key)   # Vertex AI express mode
    return _genai_call(client, model, s["vertex_thinking"], system, hist, user, "Google Cloud")


PROVIDERS = {"anthropic": ask_anthropic, "openai": ask_openai, "gemini": ask_gemini, "vertex": ask_vertex}
CHOICES = {
    "anthropic": {"models": CLAUDE_MODELS, "efforts": CLAUDE_EFFORTS},
    "openai": {"models": OPENAI_MODELS, "efforts": OPENAI_EFFORTS},
    "gemini": {"models": GEMINI_MODELS, "efforts": GEMINI_THINKING},
    "vertex": {"models": GEMINI_MODELS, "efforts": GEMINI_THINKING},
}
