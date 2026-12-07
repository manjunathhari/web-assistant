"""Note updates: read the website, refresh the notes, rebuild the galaxy.

run_update() is used by the "Update now" button and by the scheduler. Each run is a row
in the runs table; when it finishes its status is "updated" (or "failed") with a message
like "Updated: 42 pages read, 3 new notes, 5 changed." The admin page shows it.
"""
import datetime
import threading
import time
import traceback

from . import db, entities, notes, topics, vectors, webdata

_run_lock = threading.Lock()
progress = {}   # what the running update is doing now, for the admin page


def mark_interrupted_runs():
    """A restart kills a running update; don't leave it showing "running" forever."""
    db.execute("UPDATE runs SET status = 'failed', finished_at = ?, "
               "message = 'Stopped because the server restarted. Press Update again.' "
               "WHERE status = 'running'", (db.now(),))


def is_running():
    return _run_lock.locked()


def run_update(trigger="manual", log=print):
    if not _run_lock.acquire(blocking=False):
        return None   # one update at a time
    run_id = db.execute("INSERT INTO runs(trigger, status, started_at) VALUES(?, 'running', ?)", (trigger, db.now()))
    try:
        s = db.get_settings()
        sites = db.site_urls(s)
        if not sites:
            raise ValueError("Set the website address in Settings first")
        stats = {"pages": 0, "errors": 0, "spam": 0}
        for i, site in enumerate(sites, 1):   # each site gets its own page limit
            def show(read, total, site=site, i=i):
                progress.update(site=site, site_no=i, sites=len(sites), read=read, total=total)
            one = webdata.crawl(site, int(s["max_pages"] or 300), log=log, progress=show)
            stats["pages"] += one["pages"]
            stats["errors"] += one["errors"]
            stats["spam"] += one.get("spam", 0)
        progress.update(site="", read=0, total=0, step="notes")
        added, changed = notes.sync_from_pages()
        removed = notes.remove_gone_page_notes()
        try:
            notes.export_galaxy()
        except Exception as e:   # the galaxy is a view; never fail the update for it
            log(f"Galaxy export failed: {e}")
        progress.update(step="meaning")
        try:
            vectors.refresh(log=log)   # meaning search for new and changed notes
        except Exception as e:     # word search still works without it
            log(f"Meaning search update failed: {e}")
        progress.update(step="summaries")
        drafted = topics.run(log)   # summaries are extra; they never fail the update
        read = 0
        if s.get("entity_graph", "on") == "on":
            progress.update(step="entities")
            read = entities.run(log) or 0   # extra too: a failure is logged, the update still counts
        msg = f"Updated: {stats['pages']} pages read from {len(sites)} site{'s' if len(sites) > 1 else ''}, {added} new notes, {changed} changed"
        if removed:
            msg += f", {removed} removed (gone from the site or spam)"
        if stats["spam"]:
            msg += f", {stats['spam']} spam pages skipped"
        if stats["errors"]:
            msg += f", {stats['errors']} pages could not be read"
        if drafted:
            msg += f", {drafted} topic summar{'y' if drafted == 1 else 'ies'} to review"
        if read:
            msg += f", {read} notes read for the entity graph"
        db.execute("UPDATE runs SET status = 'updated', finished_at = ?, pages = ?, notes_added = ?, "
                   "notes_changed = ?, errors = ?, message = ? WHERE id = ?",
                   (db.now(), stats["pages"], added, changed, stats["errors"], msg + ".", run_id))
    except Exception as e:
        log(traceback.format_exc())
        db.execute("UPDATE runs SET status = 'failed', finished_at = ?, message = ? WHERE id = ?",
                   (db.now(), f"Update failed: {e}", run_id))
    finally:
        progress.clear()
        _run_lock.release()
    return run_id


def start_update(trigger="manual"):
    """Run an update in the background. Returns False if one is already running."""
    if is_running():
        return False
    threading.Thread(target=run_update, args=(trigger,), daemon=True).start()
    return True


# ---------------------------------------------------------------- schedule
def last_due_time(s, now):
    """The most recent moment a scheduled run was due, or None for manual mode."""
    mode = s.get("schedule_mode", "manual")
    if mode not in ("daily", "weekly"):
        return None
    try:
        hh, mm = (int(x) for x in s.get("schedule_time", "02:00").split(":"))
    except ValueError:
        hh, mm = 2, 0
    due = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
    if mode == "daily":
        return due if due <= now else due - datetime.timedelta(days=1)
    wd = int(s.get("schedule_weekday", "0") or 0) % 7
    due -= datetime.timedelta(days=(now.weekday() - wd) % 7)
    return due if due <= now else due - datetime.timedelta(days=7)


def next_due_time(s, now=None):
    now = now or datetime.datetime.now()
    last = last_due_time(s, now)
    if last is None:
        return None
    return last + datetime.timedelta(days=1 if s["schedule_mode"] == "daily" else 7)


def schedule_tick(now=None):
    """Start a scheduled run if one is due and hasn't happened yet. Returns True if started."""
    now = now or datetime.datetime.now()
    s = db.get_settings()
    due = last_due_time(s, now)
    if due is None or not db.site_urls(s):
        return False
    if due.timestamp() < float(s.get("schedule_set_at") or 0):
        return False   # the schedule was saved after this slot: wait for the next one
    last = db.one("SELECT max(started_at) AS t FROM runs WHERE trigger = 'schedule'")
    if last and last["t"] and last["t"] >= due.timestamp():
        return False
    return start_update("schedule")


def scheduler_loop(stop_event, interval=30):
    while not stop_event.wait(interval):
        try:
            schedule_tick()
        except Exception:
            traceback.print_exc()


def start_scheduler():
    stop = threading.Event()
    threading.Thread(target=scheduler_loop, args=(stop,), daemon=True).start()
    return stop
