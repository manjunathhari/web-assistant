"""webdata.py: read every page of a website into the pages table.

    python -m assistant.webdata https://example.com      (one-off run from the command line)

How it finds pages:
  1. Sitemaps (robots.txt "Sitemap:" lines, /sitemap.xml, /sitemap_index.xml, /wp-sitemap.xml),
     following sitemap indexes. WordPress sites (Yoast etc.) always have one.
  2. If there is no sitemap, it follows links from the home page, same site only.
It respects robots.txt, stays on the same host, and only reads HTML pages.
Standard library only.
"""
import ipaddress
import os
import re
import socket
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import urllib.robotparser
import xml.etree.ElementTree as ET
import zlib
from collections import deque
from html.parser import HTMLParser

from . import db

USER_AGENT = "WebAssistantBot/0.1 (+site notes for the site's own assistant)"
TIMEOUT = 15
MAX_BYTES = 3_000_000
POLITE_DELAY = 0.3        # seconds between page requests
SKIP_EXT = re.compile(r"\.(jpe?g|png|gif|webp|svg|ico|pdf|zip|rar|mp4|mp3|wav|avi|mov|docx?|xlsx?|pptx?|css|js|json|xml|woff2?|ttf)$", re.I)
LATE_SITEMAPS = re.compile(r"(post|blog|news|article|story|stories|tag|category|author|archive)[^/]*\.xml", re.I)
SITEMAP_PATHS = ("/sitemap.xml", "/sitemap_index.xml", "/wp-sitemap.xml")

# Hacked WordPress sites get gambling spam posts injected. These words in a page's address or
# title mark it as spam; in the text, it takes several of them. Plain "bet" is left out on
# purpose ("better"), and so is anything a clinic page would normally say.
SPAM_WORDS = re.compile(
    r"casino|casinò|kasino|kasyn|kazino|καζίνο|казино|gambl|gokkast|sportsbook|bookmaker|"
    r"betting|sportwetten|wettanbieter|scommess|apuestas|apostas|ставк|букмекер|free[ -]?spins|"
    r"jackpot|roulette|blackjack|baccarat|\bpoker\b|\bslots?\b|mostbet|1xbet|1хбет|\b1win\b|pinco|"
    r"пинко|pin[ -]?up|\baviator\b|non[ -]aams|\bigaming\b",
    re.I)
SPAM_TEXT_HITS = 6


def is_spam(url, title, text=""):
    """True for injected gambling/betting pages (hacked sites)."""
    if SPAM_WORDS.search(urllib.parse.unquote(url)) or SPAM_WORDS.search(title or ""):
        return True
    return len(SPAM_WORDS.findall(text or "")) >= SPAM_TEXT_HITS


# ---------------------------------------------------------------- fetching
class BlockedURL(ValueError):
    pass


def check_url(url):
    """Refuse URLs that point at this server's own network (localhost, private ranges,
    cloud metadata). Set ALLOW_PRIVATE_SITES=1 to crawl an intranet site on purpose."""
    p = urllib.parse.urlsplit(url)
    if p.scheme not in ("http", "https") or not p.hostname:
        raise BlockedURL(f"Not a web address: {url}")
    if os.environ.get("ALLOW_PRIVATE_SITES") == "1":
        return
    try:
        infos = socket.getaddrinfo(p.hostname, p.port or (443 if p.scheme == "https" else 80))
    except socket.gaierror as e:
        raise urllib.error.URLError(e)
    for info in infos:
        ip = ipaddress.ip_address(info[4][0].split("%")[0])
        if not ip.is_global:
            raise BlockedURL(f"{p.hostname} points to a private address; refusing to read it")


class SafeRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        check_url(newurl)   # a redirect can't send us to a private address either
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_opener = urllib.request.build_opener(SafeRedirects)


def fetch(url):
    """Return (final_url, content_type, bytes). Raises on HTTP/network errors."""
    check_url(url)
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "text/html,application/xml;q=0.9,*/*;q=0.5"})
    with _opener.open(req, timeout=TIMEOUT) as r:
        data = r.read(MAX_BYTES + 1)[:MAX_BYTES]
        if r.headers.get("Content-Encoding") == "gzip" or url.endswith(".gz"):
            try:
                d = zlib.decompressobj(16 + zlib.MAX_WBITS)
                data = d.decompress(data, MAX_BYTES)   # never inflate past the size limit
            except zlib.error:
                pass
        return r.geturl(), r.headers.get("Content-Type", ""), data


def decode(data, content_type=""):
    m = re.search(r"charset=([\w-]+)", content_type or "", re.I)
    for enc in ([m.group(1)] if m else []) + ["utf-8", "latin-1"]:
        try:
            return data.decode(enc)
        except (LookupError, UnicodeDecodeError):
            continue
    return data.decode("utf-8", "replace")


def normalize(url):
    p = urllib.parse.urlsplit(url)
    path = p.path or "/"
    return urllib.parse.urlunsplit((p.scheme.lower(), p.netloc.lower(), path, p.query, ""))


def same_site(url, host):
    h = urllib.parse.urlsplit(url).netloc.lower()
    return h == host or h == "www." + host or "www." + h == host


# ---------------------------------------------------------------- HTML -> text
class PageParser(HTMLParser):
    SKIP = {"script", "style", "noscript", "svg", "nav", "header", "footer", "form", "iframe", "template", "button", "select"}
    BLOCK = {"p", "div", "section", "article", "main", "li", "ul", "ol", "br", "tr", "table", "blockquote",
             "h1", "h2", "h3", "h4", "h5", "h6", "dd", "dt", "figcaption", "address"}

    def __init__(self, base_url):
        super().__init__(convert_charrefs=True)
        self.base = base_url
        self.title = ""
        self.h1 = ""
        self.links = []
        self.content_links = []   # links outside nav/header/footer: the page's own "wikilinks"
        self.all_parts, self.main_parts = [], []
        self._skip = 0
        self._main = 0
        self._in_title = self._in_h1 = False

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "a" and a.get("href"):
            self.links.append(urllib.parse.urljoin(self.base, a["href"]))
            if not self._skip:
                self.content_links.append(self.links[-1])
        if tag in self.SKIP:
            self._skip += 1
        if tag in ("main", "article"):
            self._main += 1
        if tag == "title":
            self._in_title = True
        if tag == "h1":
            self._in_h1 = True
        if tag in self.BLOCK:
            self._add("\n")
        if tag in ("h1", "h2", "h3", "h4") and not self._skip:
            self._add("\n" + "#" * int(tag[1]) + " ")

    def handle_endtag(self, tag):
        if tag in self.SKIP and self._skip:
            self._skip -= 1
        if tag in ("main", "article") and self._main:
            self._main -= 1
        if tag == "title":
            self._in_title = False
        if tag == "h1":
            self._in_h1 = False
        if tag in self.BLOCK:
            self._add("\n")

    def handle_data(self, data):
        if self._in_title:
            self.title += data
            return
        if self._skip:
            return
        if self._in_h1:
            self.h1 += data
        self._add(data)

    def _add(self, s):
        self.all_parts.append(s)
        if self._main:
            self.main_parts.append(s)

    def text(self):
        main = clean_text("".join(self.main_parts))
        return main if len(main) > 200 else clean_text("".join(self.all_parts))


def clean_text(s):
    s = re.sub(r"[ \t\r\f\v\xa0]+", " ", s)
    lines = [ln.strip() for ln in s.split("\n")]
    out, blank = [], False
    for ln in lines:
        if not ln or re.fullmatch(r"#+", ln):
            if out and not blank:
                out.append("")
            blank = True
            continue
        out.append(ln)
        blank = False
    return "\n".join(out).strip()


def parse_page(html, url):
    title, text, links, _ = parse_page_full(html, url)
    return title, text, links


def parse_page_full(html, url):
    """(title, text, all links, content links)."""
    p = PageParser(url)
    try:
        p.feed(html)
        p.close()
    except Exception:
        pass
    title = re.sub(r"\s+", " ", p.h1 or p.title).strip() or url
    return title[:200], p.text(), p.links, p.content_links


# ---------------------------------------------------------------- discovering pages
def sitemap_urls(base, robots_text, log):
    found, seen = [], set()
    queue = deque(re.findall(r"(?im)^\s*sitemap:\s*(\S+)", robots_text or ""))
    queue.extend(urllib.parse.urljoin(base, p) for p in SITEMAP_PATHS)
    while queue and len(seen) < 200:
        sm = queue.popleft()
        if sm in seen:
            continue
        seen.add(sm)
        try:
            _, _, data = fetch(sm)
            root = ET.fromstring(data)
        except Exception:
            continue
        tag = root.tag.split("}")[-1]
        locs = [el.text.strip() for el in root.iter() if el.tag.split("}")[-1] == "loc" and el.text]
        if tag == "sitemapindex":
            queue.extend(locs)
        elif tag == "urlset":
            log(f"Sitemap {sm}: {len(locs)} pages")
            found.append((sm, locs))
    # Main pages first, blog posts and stories last, so a page limit never crowds them out.
    found.sort(key=lambda f: bool(LATE_SITEMAPS.search(f[0])))
    return list(dict.fromkeys(u for _, locs in found for u in locs))


def load_robots(base):
    rp = urllib.robotparser.RobotFileParser()
    text = ""
    try:
        _, _, data = fetch(urllib.parse.urljoin(base, "/robots.txt"))
        text = decode(data)
        rp.parse(text.splitlines())
    except Exception:
        rp.parse([])
    return rp, text


# ---------------------------------------------------------------- main crawl
def crawl(site_url, max_pages=300, log=print, delay=POLITE_DELAY, progress=None):
    """Read the site into the pages table. Returns a summary dict.
    progress(read, total) is called after each page so the admin can show how far it is."""
    site_url = site_url.strip()
    if not re.match(r"https?://", site_url):
        site_url = "https://" + site_url
    base = normalize(site_url)
    host = urllib.parse.urlsplit(base).netloc.lower().removeprefix("www.")
    rp, robots_text = load_robots(base)
    allowed = lambda u: rp.can_fetch(USER_AGENT, u)

    candidates = [normalize(u) for u in sitemap_urls(base, robots_text, log) if same_site(u, host)]
    use_links = not candidates
    if use_links:
        log("No sitemap found, following links from the home page")
        candidates = [base]
    queue = deque(dict.fromkeys(candidates))
    seen = set(queue)
    stats = {"pages": 0, "errors": 0, "spam": 0, "removed": 0, "changed": [], "site": base}

    total = lambda: min(max_pages, stats["pages"] + len(queue))
    while queue and stats["pages"] < max_pages:
        if progress:
            progress(stats["pages"], total())
        url = queue.popleft()
        if SKIP_EXT.search(urllib.parse.urlsplit(url).path) or not allowed(url):
            continue
        if is_spam(url, ""):
            stats["spam"] += 1
            continue
        try:
            final, ctype, data = fetch(url)
            if "html" not in ctype.lower() or not same_site(final, host):
                continue
            title, text, links, content_links = parse_page_full(decode(data, ctype), final)
            if is_spam(final, title, text):
                stats["spam"] += 1
                log(f"Skipped spam page {url}")
                continue
            changed = save_page(url, title, text, "ok", "")
            save_links(url, [normalize(l) for l in content_links if same_site(l, host)])
            stats["pages"] += 1
            if changed:
                stats["changed"].append(url)
            if use_links:
                for link in links:
                    link = normalize(link)
                    if link not in seen and same_site(link, host) and link.startswith(("http://", "https://")):
                        seen.add(link)
                        queue.append(link)
        except (urllib.error.URLError, OSError, ValueError) as e:
            stats["errors"] += 1
            save_page(url, "", "", "error", str(getattr(e, "reason", e))[:300])
            log(f"Could not read {url}: {e}")
        if delay:
            time.sleep(delay)
    # Forget pages the site no longer lists (deleted posts, cleaned-up spam). Only after a
    # run that really read the site, so a site that is down never wipes its notes.
    finished = not queue   # not cut short by the page limit
    if stats["pages"] and stats["errors"] <= stats["pages"] and (not use_links or finished):
        keep = set(candidates) if not use_links else seen
        stats["removed"] = prune_pages(host, keep)
    log(f"Read {stats['pages']} pages ({stats['errors']} errors, {stats['spam']} spam skipped, "
        f"{stats['removed']} gone pages removed)")
    return stats


def prune_pages(host, keep):
    """Delete this site's pages that are not in keep (the URLs the site lists now) or are spam.
    Their notes go at the next notes sync. Returns how many pages were removed."""
    gone = [r["url"] for r in db.query("SELECT url, title FROM pages")
            if same_site(r["url"], host) and (r["url"] not in keep or is_spam(r["url"], r["title"]))]
    db.execute_many([(sql, (u, u) if sql.count("?") == 2 else (u,)) for u in gone for sql in (
        "DELETE FROM pages WHERE url = ?",
        "DELETE FROM page_links WHERE from_url = ? OR to_url = ?",
    )])
    return len(gone)


def save_page(url, title, text, status, error):
    """Upsert one row in the pages table. Returns True if the page's text is new or changed."""
    old = db.one("SELECT title, text, status FROM pages WHERE url = ?", (url,))
    if status == "error" and old and old["status"] == "ok":
        db.execute("UPDATE pages SET error = ?, fetched_at = ? WHERE url = ?", (error, db.now(), url))
        return False   # keep the last good copy if a page fails once
    db.execute(
        "INSERT INTO pages(url, title, text, status, error, fetched_at) VALUES(?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(url) DO UPDATE SET title = excluded.title, text = excluded.text, "
        "status = excluded.status, error = excluded.error, fetched_at = excluded.fetched_at",
        (url, title, text, status, error, db.now()))
    return status == "ok" and (not old or old["text"] != text or old["title"] != title)


def save_links(url, targets):
    """Replace the page's outgoing same-site links (used to draw the site's graph)."""
    targets = [t for t in dict.fromkeys(targets) if t != url][:200]
    db.execute_many([("DELETE FROM page_links WHERE from_url = ?", (url,))]
                    + [("INSERT OR IGNORE INTO page_links(from_url, to_url) VALUES(?, ?)", (url, t)) for t in targets])


if __name__ == "__main__":
    sites = sys.argv[1:] or db.site_urls()
    if not sites:
        sys.exit("Usage: python -m assistant.webdata https://example.com [https://another.com]")
    for site in sites:
        s = crawl(site, int(db.get_setting("max_pages") or 300))
        print(f"Done {site}: {s['pages']} pages, {len(s['changed'])} new or changed, {s['errors']} errors")
