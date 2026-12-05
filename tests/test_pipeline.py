"""Website pages -> pages table -> notes -> owner edits -> updates."""
import datetime

from assistant import db, notes, updater, webdata


def test_crawl_fills_pages_table(site, fresh_db):
    base, _ = site
    stats = webdata.crawl(base, delay=0, log=lambda *_: None)
    assert stats["pages"] == 3 and stats["errors"] == 0
    rows = {r["url"]: r for r in db.query("SELECT * FROM pages")}
    home = rows[base + "/"]
    assert home["title"] == "Demo Clinic"
    assert "robotic knee replacement" in home["text"]
    assert "Menu" not in home["text"] and "Copyright" not in home["text"]   # nav/footer dropped
    assert "do not index" not in rows[base + "/about/"]["text"]            # scripts dropped


def test_crawl_without_sitemap_follows_links(site, fresh_db):
    base, path = site
    (path / "sitemap.xml").unlink()
    (path / "robots.txt").write_text("User-agent: *\nAllow: /\n")
    (path / "index.html").write_text("<html><body><h1>Home</h1><p>Welcome to the clinic home page text.</p>"
                                     "<a href='/contact/'>Contact</a><a href='https://elsewhere.example/'>x</a></body></html>")
    stats = webdata.crawl(base, delay=0, log=lambda *_: None)
    urls = {r["url"] for r in db.query("SELECT url FROM pages")}
    assert urls == {base + "/", base + "/contact/", base + "/about/"}
    assert stats["pages"] == 3


def test_notes_follow_pages_and_respect_owner(site, fresh_db):
    base, path = site
    webdata.crawl(base, delay=0, log=lambda *_: None)
    assert notes.sync_from_pages() == (3, 0)
    assert notes.sync_from_pages() == (0, 0)

    about = db.one("SELECT id FROM notes WHERE source_ref = ?", (base + "/about/",))["id"]
    contact = db.one("SELECT id FROM notes WHERE source_ref = ?", (base + "/contact/",))["id"]
    notes.edit_note(about, "About Dr Rao", "Owner wrote this.")
    notes.delete_note(contact)

    # The site changes, then an update runs.
    (path / "about" / "index.html").write_text("<html><body><h1>About</h1><p>Completely new text about the doctor here.</p></body></html>")
    webdata.crawl(base, delay=0, log=lambda *_: None)
    notes.sync_from_pages()
    assert notes.get_note(about)["body"] == "Owner wrote this."            # edits kept
    assert db.one("SELECT 1 AS x FROM notes WHERE source_ref = ?", (base + "/contact/",)) is None   # stays deleted
    notes.restore_page(base + "/contact/")
    assert db.one("SELECT 1 AS x FROM notes WHERE source_ref = ?", (base + "/contact/",)) is not None


def test_run_update_reports_updated_and_builds_galaxy(site, fresh_db, monkeypatch, tmp_path):
    import build
    for name in ("GRAPH_JS", "NOTES_JSON", "META_JSON", "ROOT"):
        monkeypatch.setattr(build, name, getattr(build, name))   # restored after the test
    monkeypatch.setattr(notes, "ROOT", str(tmp_path))
    monkeypatch.setattr(webdata, "POLITE_DELAY", 0)
    base, _ = site
    db.set_settings({"site_url": base})
    run_id = updater.run_update("manual", log=lambda *_: None)
    run = db.one("SELECT * FROM runs WHERE id = ?", (run_id,))
    assert run["status"] == "updated"
    assert run["message"].startswith("Updated: 3 pages read from 1 site, 3 new notes")
    assert (tmp_path / "notes" / "website").is_dir()
    assert (tmp_path / "viewer" / "graph-data.js").exists()


def test_site_urls_accepts_several_sites(fresh_db):
    db.set_settings({"site_url": "manjunathharidas.com, https://roboticssurgeon.in/\nhttps://roboticssurgeon.in"})
    assert db.site_urls() == ["manjunathharidas.com", "https://roboticssurgeon.in"]


def test_run_update_reads_every_site(site, fresh_db, monkeypatch, tmp_path):
    import build
    for name in ("GRAPH_JS", "NOTES_JSON", "META_JSON", "ROOT"):
        monkeypatch.setattr(build, name, getattr(build, name))
    monkeypatch.setattr(notes, "ROOT", str(tmp_path))
    base, _ = site
    other = base.replace("127.0.0.1", "localhost")   # same files, but a second site by name
    db.set_settings({"site_url": f"{base}, {other}"})
    monkeypatch.setattr(webdata, "POLITE_DELAY", 0)
    run = db.one("SELECT * FROM runs WHERE id = ?", (updater.run_update("manual", log=lambda *_: None),))
    assert run["status"] == "updated", run["message"]
    assert "from 2 sites" in run["message"]
    hosts = {r["url"].split("/")[2].split(":")[0] for r in db.query("SELECT url FROM pages WHERE status = 'ok'")}
    assert hosts == {"127.0.0.1", "localhost"}


def test_update_without_site_fails_cleanly(fresh_db):
    run = db.one("SELECT * FROM runs WHERE id = ?", (updater.run_update(log=lambda *_: None),))
    assert run["status"] == "failed" and "website address" in run["message"]


def test_uploads_become_notes(fresh_db):
    ids = notes.add_upload("prices.txt", b"Consultation fee is 800 rupees.\n\nFollow-up visits are free within 7 days.")
    assert len(ids) == 1
    n = notes.get_note(ids[0])
    assert n["title"] == "prices" and "800 rupees" in n["body"]
    big = ("A paragraph of text that keeps going. " * 40 + "\n\n") * 20
    assert len(notes.add_upload("guide.md", big.encode())) > 1
    assert len(notes.add_upload("prices.txt", b"Fee is now 900 rupees.")) == 1        # re-upload replaces
    assert len(db.query("SELECT id FROM notes WHERE source_ref = 'prices.txt'")) == 1
    try:
        notes.add_upload("virus.exe", b"MZ")
        assert False
    except ValueError as e:
        assert "Unsupported" in str(e)


def test_schedule(fresh_db):
    s = {**db.get_settings(), "schedule_mode": "daily", "schedule_time": "02:00"}
    now = datetime.datetime(2026, 12, 1, 10, 0)
    assert updater.last_due_time(s, now) == datetime.datetime(2026, 12, 1, 2, 0)
    assert updater.next_due_time(s, now) == datetime.datetime(2026, 12, 2, 2, 0)
    s.update(schedule_mode="weekly", schedule_weekday="0")   # Monday; 2026-12-01 is a Tuesday
    assert updater.last_due_time(s, now) == datetime.datetime(2026, 11, 30, 2, 0)
    assert updater.last_due_time({**s, "schedule_mode": "manual"}, now) is None


def test_schedule_tick_runs_once_per_slot(fresh_db, monkeypatch):
    started = []
    monkeypatch.setattr(updater, "start_update", lambda trigger: started.append(trigger) or True)
    now = datetime.datetime(2026, 12, 1, 10, 0)
    db.set_settings({"site_url": "https://example.com", "schedule_mode": "daily", "schedule_time": "02:00",
                     "schedule_set_at": str(datetime.datetime(2026, 11, 30, 9, 0).timestamp())})
    assert updater.schedule_tick(now) is True
    db.execute("INSERT INTO runs(trigger, status, started_at) VALUES('schedule', 'updated', ?)", (now.timestamp(),))
    assert updater.schedule_tick(now + datetime.timedelta(minutes=5)) is False
    # Saving a schedule after today's slot waits for tomorrow instead of running at once.
    db.execute("DELETE FROM runs")
    db.set_settings({"schedule_set_at": str(now.timestamp())})
    assert updater.schedule_tick(now) is False


def test_crawler_refuses_private_addresses(site, fresh_db, monkeypatch):
    base, _ = site
    monkeypatch.delenv("ALLOW_PRIVATE_SITES", raising=False)
    for url in [base + "/", "http://169.254.169.254/latest/meta-data/", "http://localhost:9/", "file:///etc/passwd"]:
        try:
            webdata.fetch(url)
            assert False, url
        except webdata.BlockedURL:
            pass
    stats = webdata.crawl(base, delay=0, log=lambda *_: None)
    assert stats["pages"] == 0


def test_uploads_reject_broken_files(fresh_db):
    import pytest
    with pytest.raises(ValueError, match="PDF"):
        notes.add_upload("bad.pdf", b"not a pdf at all")
    with pytest.raises(ValueError, match="Word"):
        notes.add_upload("bad.docx", b"not a zip")


def _tiny_pdf(text):
    """A one-page PDF with real text, built by hand (no extra test packages)."""
    stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode()
    objs = [b"<< /Type /Catalog /Pages 2 0 R >>",
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
            b"/Resources << /Font << /F1 5 0 R >> >> >>",
            b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    out, offs = b"%PDF-1.4\n", []
    for i, o in enumerate(objs, 1):
        offs.append(len(out))
        out += b"%d 0 obj\n" % i + o + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    out += b"".join(b"%010d 00000 n \n" % o for o in offs)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref)
    return out


def test_pdf_upload_becomes_a_note(fresh_db):
    ids = notes.add_upload("Resume.pdf", _tiny_pdf("Robotic surgery fellowship 2015"))
    assert len(ids) == 1
    assert "Robotic surgery fellowship" in notes.file_to_text("Resume.pdf", _tiny_pdf("Robotic surgery fellowship 2015"))


def test_site_links_become_the_orb_graph(site, fresh_db):
    base, _ = site
    webdata.crawl(base, delay=0, log=lambda *_: None)
    webdata.save_links(base + "/about/", [base + "/", base + "/about/"])   # a link to itself is dropped
    notes.sync_from_pages()
    links = db.query("SELECT from_url, to_url FROM page_links ORDER BY from_url")
    assert {(l["from_url"], l["to_url"]) for l in links} == {
        (base + "/contact/", base + "/about/"), (base + "/about/", base + "/")}
    g = notes.public_graph()
    ids = {n["label"]: n["id"] for n in g["nodes"]}
    assert {(l["source"], l["target"]) for l in g["links"]} == {
        tuple(sorted((ids["Contact"], ids["About Dr Rao"]))), tuple(sorted((ids["About Dr Rao"], ids["Demo Clinic"])))}
    assert all(set(n) == {"id", "label", "group", "site", "url"} for n in g["nodes"])   # no note text in the graph
    assert {n["label"]: n["url"] for n in g["nodes"]}["Contact"] == base + "/contact/"


def test_menu_hubs_do_not_tangle_the_graph(fresh_db):
    urls = [f"https://x.test/p{i}/" for i in range(8)]
    for u in urls:
        notes.add_note(u, "Source: " + u, "page", u)
    for u in urls[1:]:
        webdata.save_links(u, [urls[7]] + ([urls[0]] if u == urls[1] else []))
    webdata.save_links(urls[0], [urls[7]])
    g = notes.public_graph()
    hub = {l["source"] for l in g["links"] if l["target"] == 8} | {l["target"] for l in g["links"] if l["source"] == 8}
    assert len(hub) == 1   # only the home page keeps its line to a page every page links to


def test_each_website_is_named_in_the_graph_most_pages_first(fresh_db):
    db.set_settings({"site_url": "https://www.b.test, https://a.test"})
    notes.add_note("A", "Source: https://a.test/x/", "page", "https://a.test/x/")
    notes.add_note("A2", "Source: https://a.test/x2/", "page", "https://a.test/x2/")
    notes.add_note("B", "Source: https://www.b.test/y/", "page", "https://www.b.test/y/")
    notes.add_note("C", "Source: https://c.test/z/", "page", "https://c.test/z/")
    notes.add_note("Price list", "uploaded", "upload", "prices.pdf")
    g = notes.public_graph()
    assert g["sites"] == ["a.test", "b.test", "c.test"]   # most pages first; a tie keeps the typed order
    assert {n["label"] or "file": n["site"] for n in g["nodes"]} == {"A": "a.test", "A2": "a.test", "B": "b.test", "C": "c.test", "file": ""}
    assert {n["label"] or "file": n["url"] for n in g["nodes"]}["file"] == ""   # an uploaded file has no address


def test_new_uploads_keep_their_dot_when_the_graph_is_full(fresh_db, monkeypatch):
    monkeypatch.setattr(notes, "MAX_GRAPH_NODES", 3)
    for i in range(3):
        notes.add_note(f"P{i}", "page", "page", f"https://x.test/p{i}/")
    up = notes.add_note("Hernia", "uploaded later", "upload", "hernia.md")
    g = notes.public_graph()
    ids = [n["id"] for n in g["nodes"]]
    assert len(ids) == 3 and up in ids and ids == sorted(ids)   # the owner's note wins over an extra page


def test_blog_sitemaps_are_read_last(monkeypatch):
    maps = {
        "https://x.test/sitemap_index.xml": '<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
            '<sitemap><loc>https://x.test/post-sitemap.xml</loc></sitemap>'
            '<sitemap><loc>https://x.test/page-sitemap.xml</loc></sitemap></sitemapindex>',
        "https://x.test/post-sitemap.xml": '<urlset><url><loc>https://x.test/blog/a/</loc></url></urlset>',
        "https://x.test/page-sitemap.xml": '<urlset><url><loc>https://x.test/about/</loc></url></urlset>',
    }
    def fake_fetch(url):
        if url not in maps:
            raise OSError("missing")
        return url, "application/xml", maps[url].encode()
    monkeypatch.setattr(webdata, "fetch", fake_fetch)
    urls = webdata.sitemap_urls("https://x.test/", "Sitemap: https://x.test/sitemap_index.xml", lambda *_: None)
    assert urls == ["https://x.test/about/", "https://x.test/blog/a/"]


def test_restart_marks_unfinished_runs_failed(fresh_db):
    db.execute("INSERT INTO runs(trigger, status, started_at) VALUES('manual', 'running', ?)", (db.now(),))
    updater.mark_interrupted_runs()
    run = db.one("SELECT * FROM runs ORDER BY id DESC LIMIT 1")
    assert run["status"] == "failed" and "restarted" in run["message"]


def test_update_reports_progress(site, fresh_db, monkeypatch, tmp_path):
    monkeypatch.setattr(notes, "ROOT", str(tmp_path))
    base, _ = site
    seen = []
    webdata.crawl(base, delay=0, log=lambda *_: None, progress=lambda r, t: seen.append((r, t)))
    assert seen[0] == (0, 3) and seen[-1][0] == 2


def test_spam_words():
    assert webdata.is_spam("https://x.in/insta-casino-best-free-spins/", "")
    assert webdata.is_spam("https://x.in/p/", "Пинко казино отзывы")
    assert webdata.is_spam("https://x.in/p/", "Handicap", "betting casino jackpot roulette slots poker")
    assert not webdata.is_spam("https://x.in/which-ones-better-for-bariatric-surgery/",
                               "Which One's Better for Bariatric Surgery: Laparoscopy or Robotics?",
                               "Robotic surgery gives better recovery and a better view.")


def test_update_removes_gone_and_spam_pages(site, fresh_db):
    base, path = site
    webdata.crawl(base, delay=0, log=lambda *_: None)
    notes.sync_from_pages()
    # Spam that was read before the filter existed, and a post that has since been deleted.
    for url, title in ((base + "/slotoro-casino-guide/", "Slotoro Casino Guide"),
                       (base + "/whales/", "Whales: Giants of the Ocean")):
        db.execute("INSERT INTO pages(url, title, text) VALUES(?, ?, ?)", (url, title, "x" * 100))
    notes.sync_from_pages()
    whales = db.one("SELECT id FROM notes WHERE source_ref = ?", (base + "/whales/",))["id"]
    about = db.one("SELECT id FROM notes WHERE source_ref = ?", (base + "/about/",))["id"]
    notes.edit_note(about, "About", "Owner wrote this.")
    assert db.one("SELECT count(*) n FROM notes")["n"] == 5

    # The site now also lists a live spam post: it must be skipped, not read.
    sm = (path / "sitemap.xml").read_text().replace(
        "</urlset>", f"<url><loc>{base}/insta-casino-free-spins/</loc></url></urlset>")
    (path / "sitemap.xml").write_text(sm)
    stats = webdata.crawl(base, delay=0, log=lambda *_: None)
    assert stats["spam"] == 1 and stats["removed"] == 2
    notes.sync_from_pages()
    assert notes.remove_gone_page_notes() == 2
    refs = {r["source_ref"] for r in db.query("SELECT source_ref FROM notes")}
    assert refs == {base + "/", base + "/about/", base + "/contact/"}
    assert notes.get_note(whales) is None and notes.get_note(about)["body"] == "Owner wrote this."


def test_site_down_keeps_notes(site, fresh_db, monkeypatch):
    base, _ = site
    webdata.crawl(base, delay=0, log=lambda *_: None)
    notes.sync_from_pages()
    def down(url):
        raise OSError("down")
    monkeypatch.setattr(webdata, "fetch", down)
    stats = webdata.crawl(base, delay=0, log=lambda *_: None)
    assert stats["removed"] == 0
    assert notes.remove_gone_page_notes() == 0
