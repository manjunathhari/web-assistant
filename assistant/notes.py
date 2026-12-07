"""Notes: the assistant's knowledge.

- Every website page in the pages table becomes one note (source = page).
- Uploaded files become notes too (source = upload), split into parts if long.
- The owner can add, edit and delete notes. An edited note is never overwritten by an
  update, and a deleted page note is not recreated (its page is marked excluded).
- export_galaxy() writes the notes as .md files to notes/ and runs build.py, so the
  Knowledge Galaxy shows the same knowledge.
"""
import io
import os
import re
import urllib.parse
import shutil
import sys

from . import db

ROOT = db.ROOT
NOTES_DIR = os.environ.get("ASSISTANT_NOTES_DIR") or os.path.join(ROOT, "notes")
MIN_PAGE_CHARS = 40        # pages with less text than this don't make a note
UPLOAD_PART_CHARS = 6000   # long uploads are split into parts of about this size
UPLOAD_EXTS = {".txt", ".md", ".pdf", ".html", ".htm", ".csv", ".docx"}
MAX_UPLOAD_BYTES = 20_000_000
MAX_PDF_PAGES = 1000


# ---------------------------------------------------------------- pages -> notes
def sync_from_pages():
    """Create or refresh one note per good page. Returns (added, changed)."""
    added = changed = 0
    pages = db.query("SELECT url, title, text FROM pages WHERE status = 'ok' AND excluded = 0")
    for p in pages:
        if len(p["text"]) < MIN_PAGE_CHARS:
            continue
        body = f"Source: {p['url']}\n\n{p['text']}"
        note = db.one("SELECT id, title, body, edited FROM notes WHERE source = 'page' AND source_ref = ?", (p["url"],))
        if note is None:
            db.execute("INSERT INTO notes(source, source_ref, title, body, updated_at) VALUES('page', ?, ?, ?, ?)",
                       (p["url"], p["title"], body, db.now()))
            added += 1
        elif not note["edited"] and (note["body"] != body or note["title"] != p["title"]):
            db.execute("UPDATE notes SET title = ?, body = ?, updated_at = ? WHERE id = ?",
                       (p["title"], body, db.now(), note["id"]))
            changed += 1
    return added, changed


def remove_gone_page_notes():
    """Delete website notes whose page is gone from the site (or was spam). Notes the owner
    edited are kept. Returns how many notes were removed."""
    gone = db.query("SELECT n.id FROM notes n WHERE n.source = 'page' AND n.edited = 0 AND NOT EXISTS "
                    "(SELECT 1 FROM pages p WHERE p.url = n.source_ref AND p.status = 'ok')")
    db.execute_many([("DELETE FROM notes WHERE id = ?", (r["id"],)) for r in gone])
    return len(gone)


# ---------------------------------------------------------------- owner edits
def list_notes(search=""):
    sql = "SELECT id, source, source_ref, title, edited, updated_at, length(body) AS chars FROM notes"
    args = ()
    if search:
        sql += " WHERE title LIKE ? OR body LIKE ? OR source_ref LIKE ?"
        args = (f"%{search}%",) * 3
    return db.query(sql + " ORDER BY source, title", args)


def get_note(note_id):
    return db.one("SELECT * FROM notes WHERE id = ?", (note_id,))


def add_note(title, body, source="manual", source_ref=""):
    title = (title or "").strip()[:200] or "Untitled"
    return db.execute("INSERT INTO notes(source, source_ref, title, body, edited, updated_at) VALUES(?, ?, ?, ?, ?, ?)",
                      (source, source_ref, title, body or "", 1 if source == "manual" else 0, db.now()))


def edit_note(note_id, title, body):
    db.execute("UPDATE notes SET title = ?, body = ?, edited = 1, updated_at = ? WHERE id = ?",
               ((title or "").strip()[:200] or "Untitled", body or "", db.now(), note_id))


def delete_note(note_id):
    note = get_note(note_id)
    if not note:
        return False
    if note["source"] == "page":
        db.execute("UPDATE pages SET excluded = 1 WHERE url = ?", (note["source_ref"],))
    db.execute("DELETE FROM notes WHERE id = ?", (note_id,))
    return True


def restore_page(url):
    """Undo a delete: let updates make a note for this page again."""
    db.execute("UPDATE pages SET excluded = 0 WHERE url = ?", (url,))
    sync_from_pages()


# ---------------------------------------------------------------- uploads -> notes
def file_to_text(name, data):
    ext = os.path.splitext(name)[1].lower()
    if ext not in UPLOAD_EXTS:
        raise ValueError(f"Unsupported file type {ext or '(none)'}. Use: {', '.join(sorted(UPLOAD_EXTS))}")
    if ext == ".pdf":
        try:
            from pypdf import PdfReader
        except ImportError:
            raise ValueError("Reading PDFs needs the pypdf package: pip install pypdf")
        try:
            reader = PdfReader(io.BytesIO(data))
            n_pages = len(reader.pages)
        except Exception:
            raise ValueError("That PDF couldn't be read. Is it damaged or password protected?")
        if n_pages > MAX_PDF_PAGES:
            raise ValueError(f"PDF has more than {MAX_PDF_PAGES} pages. Split it into smaller files.")
        return "\n\n".join((page.extract_text() or "") for page in reader.pages).strip()
    if ext == ".docx":
        import zipfile
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                if z.getinfo("word/document.xml").file_size > MAX_UPLOAD_BYTES * 5:
                    raise ValueError("That Word file is too large once unpacked.")
                xml = z.read("word/document.xml").decode("utf-8", "replace")
        except (zipfile.BadZipFile, KeyError):
            raise ValueError("That isn't a readable Word (.docx) file.")
        xml = re.sub(r"</w:p>", "\n", xml)
        return re.sub(r"<[^>]+>", "", xml).strip()
    text = data.decode("utf-8", "replace")
    if ext in (".html", ".htm"):
        from .webdata import parse_page
        return parse_page(text, "")[1]
    return text.strip()


def split_parts(text, size=UPLOAD_PART_CHARS):
    paras, parts, cur = re.split(r"\n\s*\n", text), [], ""
    for p in paras:
        while len(p) > size:                    # one giant paragraph
            parts.append((cur + "\n\n" + p[:size]).strip()) if cur else parts.append(p[:size])
            cur, p = "", p[size:]
        if len(cur) + len(p) + 2 > size and cur:
            parts.append(cur.strip())
            cur = ""
        cur += ("\n\n" if cur else "") + p
    if cur.strip():
        parts.append(cur.strip())
    return parts


def add_upload(name, data):
    """Turn an uploaded file into one or more notes. Returns the new note ids."""
    if len(data) > MAX_UPLOAD_BYTES:
        raise ValueError("File is too large (20 MB max)")
    name = os.path.basename(name or "upload.txt")
    text = file_to_text(name, data)
    if len(text) < 5:
        raise ValueError("No readable text found in that file (scanned PDFs need OCR first)")
    db.execute("DELETE FROM notes WHERE source = 'upload' AND source_ref = ?", (name,))   # re-upload replaces
    stem = os.path.splitext(name)[0]
    parts = split_parts(text)
    ids = []
    for i, part in enumerate(parts, 1):
        title = stem if len(parts) == 1 else f"{stem} (part {i} of {len(parts)})"
        ids.append(add_note(title, f"Source: uploaded file {name}\n\n{part}", "upload", name))
    return ids


# ---------------------------------------------------------------- Knowledge Galaxy export
def safe_filename(title, note_id):
    t = re.sub(r'[<>:"/\\|?*\x00-\x1f#\[\]]', "", title).strip(" .")[:60].strip(" .") or "Note"
    return f"{t} ({note_id}).md"


def export_galaxy(notes_dir=NOTES_DIR):
    """Write notes as .md files (one folder per source) and rebuild the galaxy data."""
    tmp = notes_dir + ".tmp"
    shutil.rmtree(tmp, ignore_errors=True)
    rows = db.query("SELECT id, source, title, body FROM notes ORDER BY id")
    for r in rows:
        folder = os.path.join(tmp, {"page": "website", "upload": "uploads"}.get(r["source"], "owner"))
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, safe_filename(r["title"], r["id"])), "w", encoding="utf-8") as f:
            f.write(f"# {r['title']}\n\n{r['body']}\n")
    # approved topic summaries are notes of their own in the galaxy, linked to the pages they cover
    from . import topics
    titles = {r["id"]: r["title"] for r in rows}
    for t in topics.approved():
        folder = os.path.join(tmp, "summaries")
        os.makedirs(folder, exist_ok=True)
        covers = "\n".join(f"- [[{titles[i]}]]" for i in t["note_ids"] if i in titles)
        with open(os.path.join(folder, safe_filename(t["title"], f"summary {t['id']}")), "w", encoding="utf-8") as f:
            f.write(f"# {t['title']}\n\n{t['body']}\n\nWritten from:\n{covers}\n")
    os.makedirs(tmp, exist_ok=True)
    shutil.rmtree(notes_dir, ignore_errors=True)
    os.replace(tmp, notes_dir)
    if not rows:
        return 0
    if ROOT not in sys.path:
        sys.path.insert(0, ROOT)
    import build   # Knowledge Galaxy indexer
    build.GRAPH_JS = os.path.join(ROOT, "viewer", "graph-data.js")   # write next to our data, even in the .exe
    build.NOTES_JSON = os.path.join(ROOT, "data", "notes.json")
    build.META_JSON = os.path.join(ROOT, "data", "meta.json")
    build.ROOT = ROOT
    paths = build.find_notes(notes_dir)
    nodes, full = [], []
    for i, path in enumerate(paths):
        node, rec = build.read_note(path, notes_dir, i)
        nodes.append(node)
        full.append(rec)
    build.write_outputs(nodes, build.compute_links(full), full, notes_dir)
    return len(nodes)


# ---------------------------------------------------------------- public graph for the orb
# Enough for every note on a normal install. If there are more, the owner's own notes (uploads,
# manual) are kept and the extra website pages are left out, so a new upload always gets a dot.
MAX_GRAPH_NODES = 2000
_graph_cache = {"key": None, "graph": None}


def public_graph():
    """Dots and lines for the visitor orb: one dot per note, lines = the site's own links.

    Only page titles are shown (pages are public anyway). Uploaded and owner notes are
    unlabelled dots, and no note text ever leaves the server."""
    stamp = db.one("SELECT COUNT(*) n, MAX(updated_at) t FROM notes")
    key = (stamp["n"], stamp["t"], db.one("SELECT COUNT(*) n FROM page_links")["n"], tuple(db.site_urls()))
    if _graph_cache["key"] == key:
        return _graph_cache["graph"]
    rows = db.query("SELECT id, source, source_ref, title, body FROM notes "
                    "ORDER BY CASE WHEN source = 'page' THEN 1 ELSE 0 END, id LIMIT ?", (MAX_GRAPH_NODES,))
    rows.sort(key=lambda r: r["id"])
    by_url = {}
    for r in rows:
        if r["source"] == "page":
            by_url[r["source_ref"].rstrip("/")] = r["id"]
    edges = set()
    pairs = [(by_url.get(l["from_url"].rstrip("/")), by_url.get(l["to_url"].rstrip("/")))
             for l in db.query("SELECT from_url, to_url FROM page_links")]
    pairs = [(a, b) for a, b in pairs if a and b and a != b]

    # Menus are filtered by the crawler, but some sites repeat links in the content too:
    # a page linked from most pages is a hub, so only the home page keeps its line to it.
    # Each website is checked on its own, with its own home page.
    sites = {}
    for url, nid in by_url.items():
        sites.setdefault(urllib.parse.urlsplit(url).netloc.lower().removeprefix("www."), {})[url] = nid
    inbound = {}
    for a, b in pairs:
        inbound.setdefault(b, set()).add(a)
    hubs, homes = set(), set()
    for urls in sites.values():
        if len(urls) >= 6:
            ids = set(urls.values())
            hubs |= {b for b in ids if len(inbound.get(b, ())) > 0.6 * len(urls)}
            homes.add(urls[min(urls, key=len)])
    pairs = [(a, b) for a, b in pairs if b not in hubs or a in homes]
    for a, b in pairs:
        edges.add((min(a, b), max(a, b)))

    # Uploaded files: chain their parts, and link a note to the pages whose title it names.
    titled = [(r["id"], re.compile(r"(?<!\w)" + re.escape(r["title"].lower()) + r"(?!\w)"))
              for r in rows if r["source"] == "page" and len(r["title"]) >= 5]
    prev = {}
    for r in rows:
        if r["source"] == "page":
            continue
        ref = r["source_ref"] or r["title"]
        if ref in prev:
            edges.add((prev[ref], r["id"]))
        prev[ref] = r["id"]
        body = r["body"].lower()
        for pid, pat in titled:
            if pat.search(body):
                edges.add((min(pid, r["id"]), max(pid, r["id"])))

    # Each website gets its own colour in the orb: "site" names it, and "sites" lists them
    # from most pages to fewest (Manj: most = light blue, middle = deeper blue, fewest = gold).
    # Ties keep the order the owner typed them in Settings.
    def host(url):
        return urllib.parse.urlsplit(url if "//" in url else "https://" + url).netloc.lower().removeprefix("www.")
    order = list(dict.fromkeys(host(u) for u in db.site_urls()))
    counts = {}
    for r in rows:
        if r["source"] == "page":
            h = host(r["source_ref"])
            counts[h] = counts.get(h, 0) + 1
            if h not in order:
                order.append(h)
    order.sort(key=lambda h: -counts.get(h, 0))
    graph = {
        "nodes": [{"id": r["id"], "label": r["title"][:80] if r["source"] == "page" else "",
                   "group": "website" if r["source"] == "page" else "files",
                   "site": host(r["source_ref"]) if r["source"] == "page" else "",
                   # the page's own public address, so the galaxy can show where an answer came from
                   "url": r["source_ref"] if r["source"] == "page" and re.match(r"https?://", r["source_ref"] or "") else ""}
                  for r in rows],
        "links": [{"source": a, "target": b} for a, b in sorted(edges)],
        "sites": order,
    }
    _graph_cache.update(key=key, graph=graph)
    return graph


def orb_graph():
    """public_graph() plus one dot for each topic summary the owner approved, joined to the
    notes it was written from. Only its title is shown. (Link-following in brain.find_path
    uses the plain graph, so a summary dot is never mistaken for a page.)"""
    from . import topics
    g = public_graph()
    have = {n["id"] for n in g["nodes"]}
    nodes, links = list(g["nodes"]), list(g["links"])
    for t in topics.approved():
        nid = topics.node_id(t["id"])
        nodes.append({"id": nid, "label": t["title"][:80], "group": "summary", "site": "", "url": ""})
        links += [{"source": i, "target": nid} for i in t["note_ids"] if i in have]
    return {**g, "nodes": nodes, "links": links}


def adjacency():
    """Which notes each note is joined to: the same lines the galaxy draws, so the path Emma
    follows to an answer is the path visitors see light up."""
    adj = {}
    for l in public_graph()["links"]:
        adj.setdefault(l["source"], set()).add(l["target"])
        adj.setdefault(l["target"], set()).add(l["source"])
    return adj


HUB_LINKS = 8      # a note joined to more notes than this, and to HUB_SHARE of all notes, is a hub
HUB_SHARE = 0.2


def hubs(adj, total):
    """Notes like the home page that link to nearly everything: a way around the site, not a
    topic. Emma doesn't follow links into them, and topic summaries leave them out."""
    limit = max(HUB_LINKS, HUB_SHARE * total)
    return {i for i, nbs in adj.items() if len(nbs) > limit}
