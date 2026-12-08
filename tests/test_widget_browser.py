"""The orb script in a real browser: where it sits on the page.

By default the orb floats in a corner of the screen. With data-mount="#some-element" on the script tag it sits inside
that element instead, as part of the page.

These tests need Playwright and a Chrome or Chromium:  pip install playwright  and either
`playwright install chromium` or WIDGET_TEST_CHROME=/path/to/chrome. Where either is missing (the Windows build, for
one) they are skipped, not failed.
"""
import functools
import http.server
import os
import threading
import time

import pytest

sync_api = pytest.importorskip("playwright.sync_api")

from assistant import app as appmod  # noqa: E402

PAGE = """<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<style>body{{margin:0;font-family:sans-serif}} main{{padding:16px}} #emma{{margin:24px 0}}</style>{head}</head>
<body><main><h1 id="before">Ask about your surgery</h1><div id="emma"></div><p id="after">Text after the orb.</p></main>
{foot}</body></html>"""


class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass


@pytest.fixture()
def orb_server(fresh_db, monkeypatch):
    """The assistant itself, on a real local port."""
    import uvicorn
    from assistant import auth
    monkeypatch.setattr(auth, "_setup_code", None)
    monkeypatch.setattr(auth, "SETUP_CODE_PATH", str(fresh_db.DB_PATH) + ".code")
    server = uvicorn.Server(uvicorn.Config(appmod.app, host="127.0.0.1", port=0, log_level="error"))
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    for _ in range(400):   # up to 20 s
        if server.started and server.servers:
            break
        time.sleep(0.05)
    else:
        pytest.skip("the assistant did not start in time for the browser tests")
    port = server.servers[0].sockets[0].getsockname()[1]
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    t.join(timeout=5)


@pytest.fixture()
def website(tmp_path, orb_server):
    """A small website on another port that carries the script tag three ways."""
    tag = lambda attrs: f'<script src="{orb_server}/widget.js" {attrs}></script>'
    pages = {"floating.html": ("", tag("defer")), "inpage.html": ("", tag('data-mount="#emma" defer')),
             "missing.html": ("", tag('data-mount="#not-on-this-page" defer')),
             # no defer, and above the element it names: the script runs before that element exists
             "early.html": (tag('data-mount="#emma"'), "")}
    for name, (head, foot) in pages.items():
        (tmp_path / name).write_text(PAGE.format(head=head, foot=foot))
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=str(tmp_path)))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()


@pytest.fixture()
def browser():
    with sync_api.sync_playwright() as p:
        try:
            b = p.chromium.launch(executable_path=os.environ.get("WIDGET_TEST_CHROME") or None)
        except Exception as e:   # no browser on this machine
            pytest.skip(f"no Chrome/Chromium for the browser tests: {str(e)[:80]}")
        yield b
        b.close()


# The orb's host element is the one with a shadow root; these read where it is and how it is placed.
HOST = "[...document.querySelectorAll('body *')].find(e => e.shadowRoot)"
WHERE = """() => {
  const host = %s;
  if (!host) return null;
  const box = e => { const r = e.getBoundingClientRect(); return {x: r.x, y: r.y, w: r.width, h: r.height, right: r.right, bottom: r.bottom}; };
  const root = host.shadowRoot, wrap = root.querySelector('.wrap'), cs = getComputedStyle(host);
  return {parent: host.parentElement.id || host.parentElement.tagName, position: cs.position, right: cs.right, bottom: cs.bottom,
          classes: [...wrap.classList].sort().join(' '),
          host: box(host), orb: box(root.querySelector('.orb')), panel: box(root.querySelector('.panel')),
          panelShown: getComputedStyle(root.querySelector('.panel')).display !== 'none',
          label: box(root.querySelector('.label')), labelText: root.querySelector('.l1').textContent,
          open: wrap.classList.contains('open'), full: wrap.classList.contains('full'),
          mount: box(document.getElementById('emma')), after: box(document.getElementById('after')), vw: innerWidth, vh: innerHeight,
          scrollW: document.documentElement.scrollWidth};
}""" % HOST
FLOAT = 6   # the orb bobs up and down by 5px (its "float" animation), so allow for it


def load(page, url, settled=True):
    """Open the page and wait until the orb is in it; settled: also until the assistant's settings have arrived (that is
    when the floating orb opens its panel by itself)."""
    with page.expect_response(lambda r: r.url.endswith("/api/config")) if settled else _nothing():
        page.goto(url)
    page.wait_for_function("() => %s" % HOST)
    if settled:
        page.wait_for_timeout(300)
    return page.evaluate(WHERE)


class _nothing:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_by_default_the_orb_floats_in_a_corner_of_the_screen_and_opens_its_panel_there(browser, website):
    page = browser.new_page(viewport={"width": 1000, "height": 700})
    w = load(page, f"{website}/floating.html")
    assert w["parent"] == "BODY" and w["position"] == "fixed" and w["right"] == "24px" and w["bottom"] == "24px"
    assert "inpage" not in w["classes"] and "center" not in w["classes"]
    assert w["mount"]["h"] == 0, "nothing was put inside the page element"
    # unchanged: the panel opens by itself, quietly, above the orb, and the page is not taken over
    assert w["open"] and w["panelShown"] and not w["full"]
    assert w["panel"]["bottom"] <= w["orb"]["y"] + FLOAT


def test_with_data_mount_the_orb_sits_inside_that_element_and_nothing_opens_by_itself(browser, website):
    page = browser.new_page(viewport={"width": 1000, "height": 700})
    w = load(page, f"{website}/inpage.html")
    assert w["parent"] == "emma" and w["position"] != "fixed" and "inpage" in w["classes"]
    # part of the page: centred in the element, and the text that follows starts below it
    assert abs((w["orb"]["x"] + w["orb"]["w"] / 2) - (w["mount"]["x"] + w["mount"]["w"] / 2)) < 2
    assert w["mount"]["y"] - FLOAT <= w["orb"]["y"] and w["orb"]["bottom"] <= w["mount"]["bottom"] + FLOAT
    assert w["after"]["y"] >= w["orb"]["bottom"]
    # only the orb and its label: no message box in the page, so the page does not jump when the settings arrive
    assert not w["open"] and not w["panelShown"] and not w["full"]
    assert w["label"]["bottom"] <= w["orb"]["y"] + FLOAT and w["labelText"].endswith("\u2193")


def test_in_the_page_a_tap_on_the_orb_opens_the_full_page_view_and_closing_puts_the_orb_back(browser, website):
    page = browser.new_page(viewport={"width": 360, "height": 740})
    before = load(page, f"{website}/inpage.html")
    assert before["scrollW"] <= 360
    page.locator(".orb").dispatch_event("click")
    w = page.evaluate(WHERE)
    assert w["open"] and w["full"] and w["panelShown"] and w["position"] == "fixed"
    assert w["host"]["x"] == 0 and w["host"]["y"] == 0 and w["host"]["w"] == w["vw"] and w["host"]["h"] == w["vh"]
    # the page keeps the orb's place while it is away, so nothing has moved when the visitor comes back
    assert abs(w["mount"]["h"] - before["mount"]["h"]) <= 1 and abs(w["after"]["y"] - before["after"]["y"]) <= 1
    # a question keeps the full-page view
    page.evaluate("""() => { const r = %s.shadowRoot; r.querySelector('input').value = 'How long is recovery after hernia surgery?';
        r.querySelector('form').dispatchEvent(new Event('submit', {cancelable: true})); }""" % HOST)
    assert page.evaluate(WHERE)["full"]
    page.locator(".shut").dispatch_event("click")
    w = page.evaluate(WHERE)
    assert not w["full"] and not w["open"] and not w["panelShown"] and w["parent"] == "emma" and w["position"] != "fixed"
    assert w["mount"]["y"] - FLOAT <= w["orb"]["y"] and w["orb"]["bottom"] <= w["mount"]["bottom"] + FLOAT
    # and the orb opens it again
    page.locator(".orb").dispatch_event("click")
    assert page.evaluate(WHERE)["full"]


def test_a_data_mount_that_matches_nothing_falls_back_to_the_floating_orb(browser, website):
    page = browser.new_page(viewport={"width": 1000, "height": 700})
    w = load(page, f"{website}/missing.html")
    assert w["parent"] == "BODY" and w["position"] == "fixed" and w["right"] == "24px" and "inpage" not in w["classes"]
    assert w["open"] and w["panelShown"]


def test_a_script_tag_placed_above_its_element_still_finds_it(browser, website):
    page = browser.new_page(viewport={"width": 1000, "height": 700})
    w = load(page, f"{website}/early.html")
    assert w["parent"] == "emma" and w["position"] != "fixed"


def test_in_the_page_a_tap_before_her_settings_arrive_still_gets_her_own_name_and_greeting(browser, website, fresh_db):
    fresh_db.set_settings({"assistant_name": "Asha", "greeting": "Namaste, I am Asha."})
    page = browser.new_page(viewport={"width": 1000, "height": 700})
    held = []
    page.route("**/api/config", lambda r: held.append(r))   # a slow connection: her settings are held back until the test lets them go
    page.goto(f"{website}/inpage.html")
    page.wait_for_function("() => %s" % HOST)
    page.locator(".orb").dispatch_event("click")
    w = page.evaluate(WHERE)
    assert w["full"], "the full-page view opens at once"
    assert not w["open"], "but she waits for her own name and greeting before she opens her message box"
    held[0].continue_()
    page.wait_for_function("() => %s.shadowRoot.querySelector('.wrap').classList.contains('open')" % HOST)
    said = page.evaluate("() => { const r = %s.shadowRoot; return [r.querySelector('.title').textContent, r.querySelector('.log').textContent]; }" % HOST)
    assert said[0] == "Asha" and "Namaste, I am Asha." in said[1]
    # closing before a late opening must not leave the message box open with the page back in view
    page.locator(".shut").dispatch_event("click")
    w = page.evaluate(WHERE)
    assert not w["full"] and not w["open"]


def test_a_streamed_answer_is_spoken_sentence_by_sentence_and_shown_whole(browser, website, monkeypatch, fresh_db):
    """The local model streams: the orb starts speaking the first sentence before the answer is finished."""
    from assistant import brain

    def slow_ask(question, history=None, on_text=None):
        text = ""
        for word in "Recovery takes about two weeks. Most people walk the same day. ".split(" "):
            text += word + " "
            if on_text:
                on_text(text)
            time.sleep(0.05)
        return {"answer": "Recovery takes about two weeks. Most people walk the same day. Avoid lifting for a month.",
                "intent": "small_talk", "sources": [], "path": None}
    monkeypatch.setattr(brain, "ask", slow_ask)
    fresh_db.set_settings({"allowed_origins": website})
    monkeypatch.setattr(appmod.voice, "enabled", lambda s: True)   # Emma's own voice; /api/speak is answered in the page
    page = browser.new_page(viewport={"width": 1000, "height": 700})
    load(page, f"{website}/floating.html")
    page.evaluate("""() => { window.__said = [];
        const real = window.fetch;
        window.fetch = (u, o) => { if (String(u).endsWith('/api/speak')) { window.__said.push(JSON.parse(o.body).text);
            return Promise.resolve(new Response(null, {status: 204})); } return real(u, o); }; }""")
    page.evaluate("""() => { const r = %s.shadowRoot; r.querySelector('input').value = 'Recovery time?';
        r.querySelector('form').dispatchEvent(new Event('submit', {cancelable: true})); }""" % HOST)
    page.wait_for_function("() => %s.shadowRoot.querySelector('.log').textContent.includes('Avoid lifting for a month.')" % HOST)
    page.wait_for_timeout(300)
    full = "Recovery takes about two weeks. Most people walk the same day. Avoid lifting for a month."
    said = [t for t in page.evaluate("() => window.__said") if t in full]   # leave out the filler lines
    assert " ".join(said).split() == full.split(), said
    assert len(said) >= 3, "each sentence went to the voice as it arrived"
