"""The brain: find the right notes for a visitor's question and ask the AI to answer from them.

Providers, chosen by the owner in Settings, each called through its official Python SDK:
  anthropic  Claude (Opus, Sonnet, Haiku, Fable) via the Anthropic Messages API, with effort
  openai     OpenAI models via the Responses API, with reasoning effort
  gemini     Gemini via the Gemini API (Google AI Studio key), with thinking level
  vertex     Gemini on Google Cloud Vertex AI (API key or service account), with thinking level
  local      A model the owner runs on their own server through Ollama (for example Qwen), no API key
  openrouter Many models (Claude, Gemini, GPT, Llama...) with one OpenRouter key, OpenAI-compatible
  deepseek   DeepSeek's own API (platform.deepseek.com), OpenAI-compatible, JSON mode
API keys stay on the server; any error text is scrubbed of keys before anyone sees it.
The answer is short and spoken aloud. If the notes don't cover the question, the
assistant says so and the visitor is offered an appointment.
"""
import html
import json
import math
import re
import time

from . import db
from .secrets_store import redact

TOP_K = 6                  # notes sent to the AI at most
MATCHED = 3                # step 1: the best word matches, where the path starts
LINKED = 3                 # step 2: pages those link to, one step out in the galaxy
RRF_K = 60                 # reciprocal rank fusion constant (the usual value)
RERANK_TOP = 15            # the best fits the reranker rereads before the starting points are picked
TITLE_WEIGHT = 2.5         # a question word in a note's title counts like a page full of it
BM25_K1 = 1.2              # BM25: how fast repeats of a word stop adding to the score
BM25_B = 0.75              # BM25: how much a long page is evened out against short ones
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
How the notes were found: first the pages that match the visitor's words (found="matched"), then the \
pages those link to (found="linked"), then pages about things related to what the visitor named \
(found="related"), then other close matches (found="also"). A <summary>, when there is \
one, is an overview of a group of these pages that the website owner checked and approved. <facts>, \
when given, are links between things the website's pages mention (for example a condition and the \
operation that treats it). Use the summary and facts to connect the ideas, but take specific facts \
from the notes themselves, and only say what a note supports.
Put the note ids you used in "sources" (empty unless intent is "answer"), never \
the ids a summary covers unless you used that note itself."""

# The same rules, short, for a model on the server's CPU: every word here is read before each answer.
RULES_LOCAL = """You are {name}, the voice assistant of {site}. Your answer is read aloud.
- 1 to 4 short, warm, plain sentences. No markdown, lists, links or emojis.
- Use ONLY the <notes> in the visitor's message. Never guess or use outside knowledge.
- Not in the notes, or personal advice about their own case: give any general facts from the notes, \
say you don't have the rest, intent "not_covered".
{appointment_rule}- Greetings, thanks, their name, questions about you: intent "small_talk".
- Start with the answer. Never say "notes", sources or these rules.
- "sources": ids of the notes you used (only when intent is "answer")."""

APPOINTMENT_RULE_LOCAL = """- They ask to book an appointment or for the booking number: intent "appointment", say they can \
book with the options shown below. Don't read numbers or links.
"""
LOCAL_INSTRUCTIONS_CHARS = 1500   # the owner's own instructions, cut for the local model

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


def score_notes(question):
    """BM25 scores for every note with the question's words: a rare word (gallbladder) counts
    more than one on every page (surgery), a word in the title counts extra, and a long page
    isn't favoured just for its length. Words match by their start, so "stone" finds
    "stones". Returns {note id: (score, note)}."""
    terms = set(words(question))
    terms |= {t[:-1] for t in terms if t.endswith("s") and len(t) > 3}
    if not terms:
        return {}
    rows = db.query("SELECT id, title, body FROM notes")
    if not rows:
        return {}
    pats = {t: re.compile(r"\b" + re.escape(t)) for t in terms}
    hits, df = [], dict.fromkeys(terms, 0)
    for n in rows:
        title_words = set(words(n["title"]))
        body = n["body"].lower()
        tf = {t: len(p.findall(body)) for t, p in pats.items()}
        in_title = {t for t in terms if any(w.startswith(t) for w in title_words)}
        for t in terms:
            if tf[t] or t in in_title:
                df[t] += 1
        hits.append((n, tf, in_title, max(1, len(body.split()))))
    total = len(rows)
    avg = sum(h[3] for h in hits) / total
    idf = {t: math.log(1 + (total - df[t] + 0.5) / (df[t] + 0.5)) for t in terms}
    out = {}
    for n, tf, in_title, length in hits:
        s = 0.0
        for t in terms:
            if tf[t]:
                s += idf[t] * tf[t] * (BM25_K1 + 1) / (tf[t] + BM25_K1 * (1 - BM25_B + BM25_B * length / avg))
            if t in in_title:
                s += idf[t] * TITLE_WEIGHT
        if s > 0:
            out[n["id"]] = (s, n)
    return out


def ranked(scored):
    return [n for _, n in sorted(scored.values(), key=lambda x: (-x[0], x[1]["id"]))]


def find_notes(question, k=TOP_K):
    """The notes whose words best match the question, best first."""
    return ranked(score_notes(question))[:k]


def fuse(*rankings):
    """Reciprocal rank fusion: merge ranked lists of note ids. A note near the top of either
    list (word score or meaning) rises, and one on both rises most. Returns {id: score}."""
    out = {}
    for ranking in rankings:
        for r, i in enumerate(ranking):
            out[i] = out.get(i, 0.0) + 1.0 / (RRF_K + r + 1)
    return out


def find_path(question, history=()):
    """The defined way Emma looks for an answer, in the order the AI is told:

    1. matched  the notes that best fit the question: word scores (BM25) and meaning search
                (a small local model) merged by reciprocal rank fusion, then the best 15
                reranked by a cross-encoder that reads each with the question. The starting points.
    2. linked   notes those pages link to, one step out along the galaxy's lines, best fit
                first (a page linked from two or more starting points counts even if it
                didn't fit the question by itself). Hubs like the home page are skipped.
    3. related  pages about the things next to what the question names in the entity graph
                (for example the operation that treats a condition), with the relation lines
                ("facts") that led there. Up to 2 notes, added on top.
    4. also     other good fits, to fill the places left (up to TOP_K notes besides the related ones)
    5. topic    the approved topic summary that covers the most of these notes, if any

    Returns {"matched", "linked", "related", "also": [notes], "facts": [lines], "topic": topic or None,
    "by": {id: how found}}."""
    from . import entities, notes, topics, vectors
    scored = score_notes(question)
    meaning = vectors.search(question)
    if not scored and not meaning and history:   # a follow-up like "how long does it take?"
        q = " ".join(q for q, _ in history) + " " + question
        scored, meaning = score_notes(q), vectors.search(q)
    path = {"matched": [], "linked": [], "related": [], "also": [], "facts": [], "topic": None, "by": {}}
    fit = fuse([n["id"] for n in ranked(scored)], list(meaning))
    if not fit:
        return path
    for i in fit:
        path["by"][i] = "words and meaning" if i in scored and i in meaning else "words" if i in scored else "meaning"
    order = sorted(fit, key=lambda i: (-fit[i], i))
    # rerank: a small model reads the question with each of the best few notes and puts the
    # ones that answer it best first (the rest keep their fused order behind them)
    top = order[:RERANK_TOP]
    top_rows = db.query(f"SELECT id, title, body FROM notes WHERE id IN ({','.join('?' * len(top))})", top)
    scores = vectors.rerank(question, top_rows)
    if scores:
        order = sorted(top, key=lambda i: (-scores.get(i, float("-inf")), top.index(i))) + order[RERANK_TOP:]
        path["reranked"] = True
    matched = order[:MATCHED]
    taken = set(matched)
    adj = notes.adjacency()
    hubs = notes.hubs(adj, db.one("SELECT count(*) n FROM notes")["n"])   # the home page links everywhere
    links_in = {}
    for i in matched:
        for nb in adj.get(i, ()):
            if nb not in taken and nb not in hubs:
                links_in[nb] = links_in.get(nb, 0) + 1
    near = [nb for nb in links_in if nb in fit or links_in[nb] >= 2]
    near.sort(key=lambda nb: (-fit.get(nb, 0), -links_in[nb], nb))
    linked = near[:LINKED]
    taken |= set(linked)
    try:
        related, path["facts"] = entities.hop(question, matched, exclude=taken)
    except Exception:   # the entity graph is extra: an answer never fails because of it
        related = []
    also = [i for i in order if i not in taken and i not in related][:max(0, TOP_K - len(taken))]
    taken |= set(related)
    want = matched + linked + related + also
    rows = {r["id"]: r for r in db.query(
        f"SELECT id, title, body FROM notes WHERE id IN ({','.join('?' * len(want))})", want)}
    for key, ids in (("matched", matched), ("linked", linked), ("related", related), ("also", also)):
        path[key] = [rows[i] for i in ids if i in rows]
    for i in linked:
        path["by"][i] = "link"
    for i in related:
        path["by"][i] = "entity"
    path["topic"] = topics.best_for([n["id"] for n in path["matched"] + path["linked"]])
    return path


def path_ids(path):
    """The path as the orb's galaxy lights it: ids only, never note text."""
    from . import topics
    t = path.get("topic")
    return {"matched": [n["id"] for n in path["matched"]], "linked": [n["id"] for n in path["linked"]],
            "related": [n["id"] for n in path.get("related", [])], "also": [n["id"] for n in path["also"]],
            "by": {str(n["id"]): path["by"].get(n["id"], "") for n in path["matched"]},   # words, meaning or both
            "topic": {"title": t["title"], "notes": t["note_ids"], "node": topics.node_id(t["id"])} if t else None}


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
    return "\n…\n".join(chunks[i] for i in sorted(keep))[:limit]   # an opening with no line breaks is cut too


def notes_block(found, topic=None, facts=()):
    """found: [(note, how it was found)]. The topic summary, when there is one, comes first,
    then the entity graph's facts that led to the related notes."""
    if not found:
        return "(no website notes matched this question)"
    out = []
    if facts:
        out.append("<facts>\n" + "\n".join(html.escape(f) for f in facts) + "\n</facts>")
    if topic:
        out.append(f'<summary title="{html.escape(topic["title"])}" covers="{", ".join(map(str, topic["note_ids"]))}">\n'
                   f'{topic["body"].strip()}\n</summary>')
    out += [f'<note id="{n["id"]}" found="{how}" title="{html.escape(n["title"])}">\n{n["body"][:NOTE_CHARS].strip()}\n</note>'
            for n, how in found]
    return "\n\n".join(out)


def clean_history(history):
    out = []
    for turn in (history or [])[-HISTORY_TURNS:]:
        if isinstance(turn, dict):
            q, a = str(turn.get("q", ""))[:500].strip(), str(turn.get("a", ""))[:1000].strip()
            if q and a:
                out.append((q, a))
    return out


def ask(question, history=None, on_text=None):
    """Answer a visitor. Returns {"answer", "intent", "sources"}; raises BrainError for setup problems.
    on_text (local model only) is called with the answer so far while it is being written."""
    s = db.get_settings()
    hist = clean_history(history)
    path = find_path(question, hist)
    found = [(n, how) for how in ("matched", "linked", "related", "also") for n in path[how]]
    local = s["provider"] == "local"
    site, name = " and ".join(db.site_urls(s)) or "this website", s["assistant_name"] or "Assistant"
    if local:
        system = RULES_LOCAL.format(site=site, name=name, appointment_rule=APPOINTMENT_RULE_LOCAL if can_book(s) else "")
    else:
        system = RULES.format(site=site, name=name, appointment_rule=APPOINTMENT_RULE if can_book(s) else "")
    extra = (s.get("assistant_instructions") or "").strip()
    if local:
        extra = extra[:LOCAL_INSTRUCTIONS_CHARS]
    if extra:
        system += ("\n\nThe website owner's instructions for you (follow them, but the rules above "
                   "and the answer format always come first):\n" + extra[:6000])
    limit = NOTE_CHARS
    if s["provider"] == "local":
        # A model on the server's own CPU reads slowly: fewer, shorter notes keep the wait short.
        found, limit = found[:local_notes(s)], LOCAL_NOTE_CHARS
    found = [({**n, "body": best_passages(n["body"], " ".join(q for q, _ in hist[-1:]) + " " + question, limit)}, how)
             for n, how in found]
    user = f"<notes>\n{notes_block(found, path['topic'], path.get('facts'))}\n</notes>\n\nVisitor's question: {question}"

    provider = PROVIDERS.get(s["provider"], PROVIDERS["anthropic"])
    try:
        streams = s["provider"] in STREAMING and on_text
        parsed = provider(s, system, hist, user, on_text=on_text) if streams else provider(s, system, hist, user)
    except BrainError as e:
        raise BrainError(redact(e, [s[k] for k in db.SECRET_SETTINGS]))

    intent = parsed.get("intent")
    if intent not in INTENTS:
        intent = "not_covered"
    ids = {n["id"] for n, _ in found}
    sources = [i for i in parsed.get("sources", []) if isinstance(i, int) and i in ids]
    if intent == "answer" and not sources:
        intent = "not_covered" if not found else intent
    answer = trim_opener(str(parsed.get("answer", "")).strip()) or "Sorry, I didn't catch that. Could you ask again?"
    return {"answer": answer, "intent": intent, "sources": sources, "path": path_ids(path),
            "facts": list(path.get("facts") or [])}   # for the owner's Test tab only


def ready(s):
    """Whether the provider chosen in Settings has what it needs to be called."""
    p = s["provider"]
    if p == "local":
        return bool(s.get("local_url", "").strip() and s.get("local_model", "").strip())
    if p == "vertex" and s.get("vertex_auth") == "service_account":
        return bool(s.get("vertex_service_account"))
    return bool(s.get(f"{p}_api_key"))


def write(s, system, user, schema):
    """A one-off writing job for the owner's side (topic summaries), on the provider set in Settings."""
    provider = PROVIDERS.get(s["provider"], PROVIDERS["anthropic"])
    try:
        return provider(s, system, [], user, schema=schema)
    except BrainError as e:
        raise BrainError(redact(e, [s[k] for k in db.SECRET_SETTINGS]))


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


def ask_anthropic(s, system, hist, user, schema=ANSWER_SCHEMA):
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
                  output_config={"effort": effort, "format": {"type": "json_schema", "schema": schema}})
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


def ask_openai(s, system, hist, user, schema=ANSWER_SCHEMA):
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
        text={"format": {"type": "json_schema", "name": "answer", "schema": schema, "strict": True}},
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


def _genai_config(thinking, system, schema=ANSWER_SCHEMA):
    from google.genai import types
    cfg = dict(system_instruction=system, max_output_tokens=MAX_TOKENS,
               response_mime_type="application/json", response_json_schema=schema)
    if thinking in GEMINI_THINKING and thinking != "default":
        cfg["thinking_config"] = types.ThinkingConfig(thinking_level=thinking.upper())
    return types.GenerateContentConfig(**cfg)


def _genai_call(client, model, thinking, system, hist, user, label, schema=ANSWER_SCHEMA):
    from google.genai import errors, types
    contents = []
    for q, a in hist:
        contents += [types.Content(role="user", parts=[types.Part(text=q)]),
                     types.Content(role="model", parts=[types.Part(text=a)])]
    contents.append(types.Content(role="user", parts=[types.Part(text=user)]))
    try:
        resp = client.models.generate_content(model=model, contents=contents, config=_genai_config(thinking, system, schema))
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


def ask_gemini(s, system, hist, user, schema=ANSWER_SCHEMA):
    key = s["gemini_api_key"].strip()
    if not key:
        raise BrainError("No Gemini API key. Add it in Admin > Settings.")
    client = _genai().Client(api_key=key)
    return _genai_call(client, s["gemini_model"].strip() or GEMINI_MODELS[0], s["gemini_thinking"],
                       system, hist, user, "Gemini", schema)


def ask_vertex(s, system, hist, user, schema=ANSWER_SCHEMA):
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
    return _genai_call(client, model, s["vertex_thinking"], system, hist, user, "Google Cloud", schema)


# ---------------------------------------------------------------- Local model (Ollama on the owner's server)
# Ollama's own chat API: it takes the answer's JSON schema ("format"), lets Qwen's thinking be turned
# off, and never sends visitor questions off the server.
LOCAL_MODELS = ["qwen3.5:4b", "qwen3:4b", "qwen3:1.7b", "qwen2.5:3b-instruct"]
LOCAL_THINKING = ["off", "on", "default"]
LOCAL_NOTE_CHARS = 900        # per note; on this server's CPU a 4B model reads ~50 tokens a second
LOCAL_NOTES_DEFAULT = 3
LOCAL_ANSWER_TOKENS = 350     # a spoken answer is ~80 tokens; this stops a model that runs on
ANSWER_TIMEOUT = 120          # a visitor is waiting
WRITE_TIMEOUT = 900           # owner-side jobs (summaries, entity graph) may take minutes on a CPU


def local_notes(s):
    try:
        return max(1, min(TOP_K + 6, int(s.get("local_notes") or LOCAL_NOTES_DEFAULT)))
    except ValueError:
        return LOCAL_NOTES_DEFAULT


def _local_auth(s):
    user, secret = s.get("local_user", "").strip(), s.get("local_api_key", "").strip()
    if user and secret:
        return {"auth": (user, secret)}            # basic auth, e.g. Ollama behind Traefik
    if secret:
        return {"headers": {"Authorization": f"Bearer {secret}"}}
    return {}


def local_base(s):
    url = s.get("local_url", "").strip().rstrip("/")
    if not url:
        raise BrainError("No server address for the local model. Add it in Admin > Settings.")
    if not re.match(r"^https?://", url):
        url = "http://" + url
    return re.sub(r"/api(/chat)?$", "", url)


def local_models(s):
    """Models the Ollama server has pulled (for the Settings list)."""
    import httpx
    try:
        r = httpx.get(local_base(s) + "/api/tags", timeout=10, **_local_auth(s))
        r.raise_for_status()
        return sorted(m.get("name", "") for m in r.json().get("models", []) if m.get("name"))
    except httpx.HTTPError as e:
        raise BrainError(f"Couldn't list the local models: {type(e).__name__}")


_PARTIAL_ANSWER = re.compile(r'"answer"\s*:\s*"((?:[^"\\]|\\.)*)')


def partial_answer(text):
    """The "answer" string from JSON that is still being written ("" until it starts)."""
    m = _PARTIAL_ANSWER.search(text)
    if not m:
        return ""
    raw = re.sub(r"\\(u[0-9a-fA-F]{0,3})?$", "", m.group(1))   # an escape cut in half waits for the next piece
    try:
        return json.loads('"' + raw + '"')
    except json.JSONDecodeError:
        return ""


def _complete_json(text):
    try:
        json.loads(text)
        return True
    except ValueError:
        return False


def _stream_local(base, body, timeout, auth, on_text):
    """Ollama streams the JSON a few characters at a time; on_text gets the answer so far."""
    import httpx
    text = ""
    with httpx.stream("POST", base + "/api/chat", json={**body, "stream": True}, timeout=timeout, **auth) as r:
        if r.status_code >= 400:
            r.read()
            return r, None
        for line in r.iter_lines():
            if not line.strip():
                continue
            try:
                piece = json.loads(line)
            except ValueError:
                continue
            if piece.get("error"):
                raise BrainError(f"The local model server said: {piece['error']}")
            text += (piece.get("message") or {}).get("content", "")
            so_far = partial_answer(text)
            if so_far:
                on_text(so_far)
            if piece.get("done") or (text.rstrip().endswith("}") and _complete_json(text)):
                break   # closing the stream also stops Ollama writing (some models run on after the JSON)
    return r, text


def ask_local(s, system, hist, user, schema=ANSWER_SCHEMA, on_text=None):
    import httpx
    base = local_base(s)
    model = s.get("local_model", "").strip()
    if not model:
        raise BrainError("No local model name. Add it in Admin > Settings (for example qwen3:4b).")
    messages = [{"role": "system", "content": system}]
    for q, a in hist:
        messages += [{"role": "user", "content": q}, {"role": "assistant", "content": a}]
    messages.append({"role": "user", "content": user})
    answering = schema is ANSWER_SCHEMA
    if answering and not on_text:
        on_text = lambda so_far: None   # streamed anyway, so it can be cut off once the JSON is complete
    body = {"model": model, "messages": messages, "stream": False, "format": schema,
            "options": {"temperature": 0.3, "num_predict": LOCAL_ANSWER_TOKENS if answering else MAX_TOKENS}}
    thinking = s.get("local_thinking", "off")
    if thinking in ("on", "off"):
        body["think"] = thinking == "on"
    timeout = ANSWER_TIMEOUT if answering else WRITE_TIMEOUT
    started = time.time()
    auth, streamed = _local_auth(s), None

    def call():
        if on_text:
            return _stream_local(base, body, timeout, auth, on_text)
        return httpx.post(base + "/api/chat", json=body, timeout=timeout, **auth), None
    try:
        r, streamed = call()
        if r.status_code == 400 and "think" in r.text.lower() and "think" in body:
            body.pop("think")   # a model without a thinking switch
            r, streamed = call()
    except httpx.TimeoutException:
        raise BrainError(f"The local model took longer than {timeout} s. Try a smaller model or fewer notes.")
    except httpx.HTTPError as e:
        raise BrainError(f"Couldn't reach the local model server at {base}: {type(e).__name__}")
    if r.status_code in (401, 403):
        raise BrainError("The local model server refused the user name or password. Check Settings.")
    if r.status_code == 404:
        raise BrainError(f"The local server doesn't have model {model}. Pull it with: ollama pull {model}")
    if r.status_code >= 400:
        try:
            detail = r.json().get("error", "")
        except ValueError:
            detail = r.text[:200]
        raise BrainError(f"The local model server said: {detail or r.status_code}")
    text = streamed
    if text is None:
        try:
            text = (r.json().get("message") or {}).get("content", "")
        except ValueError:
            raise BrainError("The local model server sent something that isn't Ollama's answer. Check the address.")
    text = re.sub(r"(?s)^\s*<think>.*?</think>", "", text)   # a model that thinks out loud anyway
    print(f"[assistant] local model {model}: {time.time() - started:.1f} s, {len(user)} chars in, "
          f"{len(text)} chars out", flush=True)
    return parse_json(text)


# ---------------------------------------------------------------- OpenRouter (OpenAI-compatible chat completions)
OPENROUTER_URL = "https://openrouter.ai/api/v1"
# Fast, cheap models suit a voice assistant; "List models" in Settings shows what OpenRouter has today.
OPENROUTER_MODELS = ["google/gemini-3.8-flash", "anthropic/claude-haiku-5-5", "openai/gpt-6-luna",
                     "google/gemini-3.5-flash-lite", "qwen/qwen3.5-35b-a3b"]


def _openrouter_client(s, timeout):
    key = s.get("openrouter_api_key", "").strip()
    if not key:
        raise BrainError("No OpenRouter API key. Add it in Admin > Settings.")
    try:
        import openai
    except ImportError:
        raise BrainError("The openai package isn't installed: pip install openai")
    site = (db.site_urls(s) or [""])[0]
    headers = {"X-Title": s.get("assistant_name") or "Website assistant"}
    if site:
        headers["HTTP-Referer"] = site   # shows on the owner's OpenRouter activity page
    return openai, openai.OpenAI(api_key=key, base_url=OPENROUTER_URL, default_headers=headers,
                                 max_retries=1, timeout=timeout)


def openrouter_models(s):
    """Model ids OpenRouter offers that can return a JSON schema (for the Settings list)."""
    openai, client = _openrouter_client(s, 20)
    try:
        page = client.models.list()
    except openai.APIError as e:
        raise BrainError(f"Couldn't list OpenRouter models: {getattr(e, 'message', e)}")
    out = []
    for m in page.data:
        params = (getattr(m, "model_extra", None) or {}).get("supported_parameters") or []
        if not params or "structured_outputs" in params or "response_format" in params:
            out.append(m.id)
    return sorted(out)


def ask_openrouter(s, system, hist, user, schema=ANSWER_SCHEMA, on_text=None):
    answering = schema is ANSWER_SCHEMA
    openai, client = _openrouter_client(s, 60 if answering else WRITE_TIMEOUT)
    model = s.get("openrouter_model", "").strip() or OPENROUTER_MODELS[0]
    messages = [{"role": "system", "content": system}]
    for q, a in hist:
        messages += [{"role": "user", "content": q}, {"role": "assistant", "content": a}]
    messages.append({"role": "user", "content": user})
    params = dict(model=model, messages=messages, max_tokens=600 if answering else MAX_TOKENS, temperature=0.3,
                  response_format={"type": "json_schema",
                                   "json_schema": {"name": "answer", "strict": True, "schema": schema}},
                  extra_body={"provider": {"require_parameters": True}})   # only providers that honour the schema
    try:
        if on_text:
            text = ""
            for chunk in client.chat.completions.create(**params, stream=True):
                if chunk.choices and chunk.choices[0].delta and chunk.choices[0].delta.content:
                    text += chunk.choices[0].delta.content
                    so_far = partial_answer(text)
                    if so_far:
                        on_text(so_far)
        else:
            resp = client.chat.completions.create(**params)
            text = resp.choices[0].message.content or "" if resp.choices else ""
    except openai.AuthenticationError:
        raise BrainError("OpenRouter rejected the API key. Check it in Admin > Settings.")
    except openai.PermissionDeniedError as e:
        raise BrainError(f"OpenRouter refused the request: {getattr(e, 'message', e)}")
    except openai.NotFoundError:
        raise BrainError(f"OpenRouter has no model {model} that can answer in the required format. "
                         "Pick another with 'List models' in Settings.")
    except openai.BadRequestError as e:
        raise BrainError(f"OpenRouter didn't accept the request (check the model): {getattr(e, 'message', e)}")
    except openai.RateLimitError:
        raise BrainError("OpenRouter rate limit reached, or the account is out of credit.")
    except openai.APIConnectionError:
        raise BrainError("Couldn't reach OpenRouter.")
    except openai.APIError as e:
        msg = str(getattr(e, "message", e))
        if getattr(e, "status_code", None) == 402 or "credit" in msg.lower():
            raise BrainError("The OpenRouter account is out of credit. Top it up on openrouter.ai.")
        raise BrainError(f"OpenRouter error: {msg}")
    return parse_json(text)


# ---------------------------------------------------------------- DeepSeek (platform.deepseek.com)
DEEPSEEK_URL = "https://api.deepseek.com"
DEEPSEEK_MODELS = ["deepseek-flash", "deepseek-v4-pro"]
DEEPSEEK_THINKING = ["off", "low", "high"]   # "off" answers fastest, which suits a voice assistant


def ask_deepseek(s, system, hist, user, schema=ANSWER_SCHEMA, on_text=None):
    """DeepSeek has JSON mode but no JSON schema, so the schema goes into the instructions."""
    key = s.get("deepseek_api_key", "").strip()
    if not key:
        raise BrainError("No DeepSeek API key. Add it in Admin > Settings.")
    try:
        import openai
    except ImportError:
        raise BrainError("The openai package isn't installed: pip install openai")
    answering = schema is ANSWER_SCHEMA
    client = openai.OpenAI(api_key=key, base_url=DEEPSEEK_URL, max_retries=1, timeout=60 if answering else WRITE_TIMEOUT)
    model = s.get("deepseek_model", "").strip() or DEEPSEEK_MODELS[0]
    system += ("\n\nReply with only a JSON object that matches this JSON schema, nothing before or after it:\n"
               + json.dumps(schema))
    messages = [{"role": "system", "content": system}]
    for q, a in hist:
        messages += [{"role": "user", "content": q}, {"role": "assistant", "content": a}]
    messages.append({"role": "user", "content": user})
    thinking = s.get("deepseek_thinking", "off")
    extra = ({"thinking": {"type": "disabled"}} if thinking not in ("low", "high")
             else {"thinking": {"type": "enabled"}, "reasoning_effort": thinking})
    params = dict(model=model, messages=messages, max_tokens=600 if answering else MAX_TOKENS,
                  response_format={"type": "json_object"}, extra_body=extra)
    try:
        if on_text:
            text = ""
            for chunk in client.chat.completions.create(**params, stream=True):
                if chunk.choices and chunk.choices[0].delta and chunk.choices[0].delta.content:
                    text += chunk.choices[0].delta.content
                    so_far = partial_answer(text)
                    if so_far:
                        on_text(so_far)
        else:
            resp = client.chat.completions.create(**params)
            text = (resp.choices[0].message.content or "") if resp.choices else ""
    except openai.AuthenticationError:
        raise BrainError("DeepSeek rejected the API key. Check it in Admin > Settings.")
    except openai.NotFoundError:
        raise BrainError(f"DeepSeek doesn't know model {model}. Pick another in Settings.")
    except openai.BadRequestError as e:
        raise BrainError(f"DeepSeek didn't accept the request (check the model): {getattr(e, 'message', e)}")
    except openai.RateLimitError:
        raise BrainError("DeepSeek rate limit reached. Try again in a moment.")
    except openai.APIConnectionError:
        raise BrainError("Couldn't reach DeepSeek.")
    except openai.APIError as e:
        msg = str(getattr(e, "message", e))
        if getattr(e, "status_code", None) == 402 or "balance" in msg.lower():
            raise BrainError("The DeepSeek account has no balance left. Top it up on platform.deepseek.com.")
        raise BrainError(f"DeepSeek error: {msg}")
    return parse_json(text)


PROVIDERS = {"anthropic": ask_anthropic, "openai": ask_openai, "gemini": ask_gemini, "vertex": ask_vertex,
             "local": ask_local, "openrouter": ask_openrouter, "deepseek": ask_deepseek}
STREAMING = {"local", "openrouter", "deepseek"}   # these send the answer a sentence at a time
CHOICES = {
    "anthropic": {"models": CLAUDE_MODELS, "efforts": CLAUDE_EFFORTS},
    "openai": {"models": OPENAI_MODELS, "efforts": OPENAI_EFFORTS},
    "gemini": {"models": GEMINI_MODELS, "efforts": GEMINI_THINKING},
    "vertex": {"models": GEMINI_MODELS, "efforts": GEMINI_THINKING},
    "local": {"models": LOCAL_MODELS, "efforts": LOCAL_THINKING},
    "openrouter": {"models": OPENROUTER_MODELS, "efforts": []},
    "deepseek": {"models": DEEPSEEK_MODELS, "efforts": DEEPSEEK_THINKING},
}
