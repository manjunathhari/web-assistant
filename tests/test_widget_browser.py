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
<style>body{{margin:0;font-family:sans-serif}} main{{padding:16px}} #emma{{margin:24px 0}}</style></head>
<body><main><h1 id="before">Ask about your surgery</h1><div id="emma"></div><p id="after">Text after the orb.</p></main>
<script src="{orb}/widget.js" {attrs} defer></script></body></html>"""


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
    for _ in range(100):
        if server.started and server.servers:
            break
        time.sleep(0.05)
    port = server.servers[0].sockets[0].getsockname()[1]
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    t.join(timeout=5)


@pytest.fixture()
def website(tmp_path, orb_server):
    """A small website on another port that carries the script tag three ways."""
    pages = {"floating.html": "", "inpage.html": 'data-mount="#emma"', "missing.html": 'data-mount="#not-on-this-page"'}
    for name, attrs in pages.items():
        (tmp_path / name).write_text(PAGE.format(orb=orb_server, attrs=attrs))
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
WHERE = """() => {
  const host = [...document.querySelectorAll('body *')].find(e => e.shadowRoot);
  if (!host) return null;
  const box = e => { const r = e.getBoundingClientRect(); return {x: r.x, y: r.y, w: r.width, h: r.height, right: r.right, bottom: r.bottom}; };
  const wrap = host.shadowRoot.querySelector('.wrap');
  return {parent: host.parentElement.id || host.parentElement.tagName, position: getComputedStyle(host).position,
          host: box(host), orb: box(host.shadowRoot.querySelector('.orb')), panel: box(host.shadowRoot.querySelector('.panel')),
          open: wrap.classList.contains('open'), full: wrap.classList.contains('full'),
          mount: document.getElementById('emma') ? box(document.getElementById('emma')) : null,
          after: box(document.getElementById('after')), vw: innerWidth, vh: innerHeight};
}"""


FLOAT = 6   # the orb bobs up and down by 5px (its "float" animation), so allow for it


def where(page, need_open=False):
    page.wait_for_function("() => [...document.querySelectorAll('body *')].some(e => e.shadowRoot)")
    if need_open:   # the panel opens by itself, quietly, once the assistant's settings have loaded
        page.wait_for_function("() => [...document.querySelectorAll('body *')].find(e => e.shadowRoot).shadowRoot.querySelector('.wrap').classList.contains('open')")
    return page.evaluate(WHERE)


def test_by_default_the_orb_floats_in_a_corner_of_the_screen(browser, website):
    page = browser.new_page(viewport={"width": 1000, "height": 700})
    page.goto(f"{website}/floating.html")
    w = where(page)
    assert w["parent"] == "BODY" and w["position"] == "fixed"
    assert w["mount"]["h"] == 0, "nothing was put inside the page element"


def test_with_data_mount_the_orb_sits_inside_that_element(browser, website):
    page = browser.new_page(viewport={"width": 1000, "height": 700})
    page.goto(f"{website}/inpage.html")
    w = where(page)
    assert w["parent"] == "emma" and w["position"] != "fixed"
    # part of the page: centred in the element, and the text that follows starts below it
    assert abs((w["orb"]["x"] + w["orb"]["w"] / 2) - (w["mount"]["x"] + w["mount"]["w"] / 2)) < 2
    assert w["mount"]["y"] - FLOAT <= w["orb"]["y"] and w["orb"]["bottom"] <= w["mount"]["bottom"] + FLOAT
    assert w["after"]["y"] >= w["orb"]["bottom"]


def test_in_the_page_the_open_panel_fits_a_narrow_phone_column(browser, website):
    page = browser.new_page(viewport={"width": 360, "height": 740})
    page.goto(f"{website}/inpage.html")
    w = where(page, need_open=True)
    assert w["open"] and w["panel"]["w"] > 200
    assert w["panel"]["x"] >= w["mount"]["x"] - 1 and w["panel"]["right"] <= w["mount"]["right"] + 1
    # in the page the orb leads and the panel opens under it, so the orb does not move when the panel opens
    assert w["orb"]["bottom"] <= w["panel"]["y"]
    assert w["panel"]["bottom"] <= w["after"]["y"]
    assert page.evaluate("document.documentElement.scrollWidth") <= 360


def test_a_question_opens_the_full_page_view_and_closing_puts_the_orb_back_in_the_page(browser, website):
    page = browser.new_page(viewport={"width": 1000, "height": 700})
    page.goto(f"{website}/inpage.html")
    where(page, need_open=True)
    page.evaluate("""() => { const r = [...document.querySelectorAll('body *')].find(e => e.shadowRoot).shadowRoot;
        r.querySelector('input').value = 'How long is recovery after hernia surgery?';
        r.querySelector('form').dispatchEvent(new Event('submit', {cancelable: true})); }""")
    w = page.evaluate(WHERE)
    assert w["full"] and w["position"] == "fixed"
    assert w["host"]["x"] == 0 and w["host"]["y"] == 0 and w["host"]["w"] == w["vw"] and w["host"]["h"] == w["vh"]
    page.evaluate("() => [...document.querySelectorAll('body *')].find(e => e.shadowRoot).shadowRoot.querySelector('.shut').click()")
    w = page.evaluate(WHERE)
    assert not w["full"] and w["parent"] == "emma" and w["position"] != "fixed"
    assert w["mount"]["y"] - FLOAT <= w["orb"]["y"] and w["orb"]["bottom"] <= w["mount"]["bottom"] + FLOAT


def test_a_data_mount_that_matches_nothing_falls_back_to_the_floating_orb(browser, website):
    page = browser.new_page(viewport={"width": 1000, "height": 700})
    page.goto(f"{website}/missing.html")
    w = where(page)
    assert w["parent"] == "BODY" and w["position"] == "fixed"
