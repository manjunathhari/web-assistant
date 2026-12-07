import functools
import http.server
import os
import sys
import threading

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ["NO_SCHEDULER"] = "1"
os.environ.setdefault("MEANING_SEARCH", "off")   # tests that use meaning search turn it on with a small fake model
os.environ["ALLOW_PRIVATE_SITES"] = "1"   # the test website runs on 127.0.0.1

SITE = {
    "/index.html": "<html><head><title>Home | Demo Clinic</title></head><body><nav>Menu Home About</nav>"
                   "<main><h1>Demo Clinic</h1><p>We offer robotic knee replacement surgery in Bangalore. "
                   "Our clinic is open Monday to Saturday, 9 am to 6 pm.</p></main><footer>Copyright</footer></body></html>",
    "/about/index.html": "<html><head><title>About</title></head><body><article><h1>About Dr Rao</h1>"
                         "<p>Dr Rao has performed over 2000 robotic surgeries and trained in London. "
                         "Recovery after robotic knee surgery usually takes four to six weeks.</p></article>"
                         "<script>var secret='do not index';</script></body></html>",
    "/contact/index.html": "<html><body><h1>Contact</h1><p>Call 080-1234 to book an appointment at the clinic reception.</p>"
                           "<a href='/about/'>About</a></body></html>",
}


@pytest.fixture()
def site(tmp_path):
    """A tiny local website with a sitemap, served over HTTP."""
    for path, html in SITE.items():
        p = tmp_path / path.lstrip("/")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(html)
    handler = functools.partial(QuietHandler, directory=str(tmp_path))
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    base = f"http://127.0.0.1:{srv.server_port}"
    (tmp_path / "sitemap.xml").write_text(
        '<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        + "".join(f"<url><loc>{base}{u}</loc></url>" for u in ["/", "/about/", "/contact/"]) + "</urlset>")
    (tmp_path / "robots.txt").write_text(f"User-agent: *\nAllow: /\nSitemap: {base}/sitemap.xml\n")
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield base, tmp_path
    srv.shutdown()


class QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass


@pytest.fixture()
def fresh_db(tmp_path, monkeypatch):
    from assistant import db, notes, secrets_store
    secrets_store.reset()
    db.connect(str(tmp_path / "test.db"))
    monkeypatch.setattr(notes, "NOTES_DIR", str(tmp_path / "notes"))
    monkeypatch.setattr(notes.export_galaxy, "__defaults__", (str(tmp_path / "notes"),))
    yield db
