"""Account-history crawl: queue discovered handles and pack from: searches.

Hourly search only looks forward. Past gofile.io posts of accounts already in
the feed are collected here, with no impression threshold and no age limit.

Reads stay low by batching many handles into one search_posts_all query:
  (from:u1 OR from:u2 OR ...) (url:gofile.io OR "gofile.io/d") -is:retweet
search_posts_all is full-archive search, whose query cap is 1,024 characters.
from: needs no user-id lookup, and the gofile clause returns only matching posts.
"""
import re

HANDLE_RE = re.compile(r"^[A-Za-z0-9_]{1,15}$")
GOFILE_CLAUSE = '(url:gofile.io OR "gofile.io/d") -is:retweet'
# Full-archive search (search_posts_all) allows 1,024 characters. Stay at that cap.
QUERY_HARD_MAX = 1024
# Archive starts in March 2006. Without start_time, full-archive search defaults
# to the last 30 days and would miss older posts.
ARCHIVE_START = "2006-03-21T00:00:00Z"


def valid_handle(handle):
    h = str(handle or "").lstrip("@").strip()
    return h if HANDLE_RE.match(h) else None


def default_accounts():
    return {"handles": {}, "active": None}


def ensure_accounts(st):
    acc = st.setdefault("accounts", default_accounts())
    if not isinstance(acc.get("handles"), dict):
        acc["handles"] = {}
    acc.setdefault("active", None)
    return acc


def account_query(handles):
    clean = [h for h in (valid_handle(x) for x in handles) if h]
    if not clean:
        return None
    inner = " OR ".join("from:" + h for h in clean)
    return "(%s) %s" % (inner, GOFILE_CLAUSE)


def query_max_chars(cfg):
    crawl = cfg.get("account_crawl") or {}
    n = int(crawl.get("query_max_chars") or QUERY_HARD_MAX)
    return max(64, min(QUERY_HARD_MAX, n))


def pack_handles(handles, max_chars):
    """Greedy batches that stay within the query character cap."""
    batches = []
    current = []
    for raw in handles:
        h = valid_handle(raw)
        if not h:
            continue
        trial = current + [h]
        q = account_query(trial)
        if current and q and len(q) > max_chars:
            batches.append(current)
            current = [h]
        else:
            current = trial
    if current:
        batches.append(current)
    return batches


def feed_handle_counts(posts):
    counts = {}
    for p in (posts or {}).values():
        if not isinstance(p, dict):
            continue
        if not (p.get("qualified") or p.get("gone")):
            continue
        h = valid_handle(p.get("handle"))
        if not h:
            continue
        counts[h] = counts.get(h, 0) + 1
    return counts


def enqueue_from_posts(st, posts):
    """Queue every handle that currently appears in the feed. Done stays done."""
    acc = ensure_accounts(st)
    handles = acc["handles"]
    counts = feed_handle_counts(posts)
    added = 0
    for h, n in counts.items():
        slot = handles.get(h)
        if not isinstance(slot, dict):
            handles[h] = {"status": "pending", "feed_posts": n, "pages": 0}
            added += 1
            continue
        slot["feed_posts"] = max(int(slot.get("feed_posts") or 0), n)
        if slot.get("status") not in ("pending", "active", "done"):
            slot["status"] = "pending"
    return added


def pending_handles(st):
    acc = ensure_accounts(st)
    active = set((acc.get("active") or {}).get("handles") or [])
    rows = []
    for h, slot in (acc.get("handles") or {}).items():
        if not valid_handle(h) or h in active:
            continue
        if not isinstance(slot, dict) or slot.get("status") != "pending":
            continue
        rows.append((-int(slot.get("feed_posts") or 0), h))
    rows.sort()
    return [h for _n, h in rows]


def crawl_enabled(cfg):
    crawl = cfg.get("account_crawl") or {}
    return bool(crawl.get("enabled", True))


def crawl_start_time(cfg):
    crawl = cfg.get("account_crawl") or {}
    return str(crawl.get("start_time") or ARCHIVE_START)


def max_crawl_calls_per_run(cfg):
    crawl = cfg.get("account_crawl") or {}
    return max(0, int(crawl.get("max_calls_per_run") or 0))


def max_pages_per_batch(cfg):
    crawl = cfg.get("account_crawl") or {}
    return max(1, int(crawl.get("max_pages_per_batch") or 40))


def start_next_batch(st, cfg):
    """Open the next prolific-first batch, or return the in-progress one."""
    acc = ensure_accounts(st)
    active = acc.get("active")
    if isinstance(active, dict) and active.get("handles") and active.get("query"):
        return active
    pending = pending_handles(st)
    if not pending:
        acc["active"] = None
        return None
    batch = pack_handles(pending, query_max_chars(cfg))[0]
    query = account_query(batch)
    if not query or len(query) > query_max_chars(cfg):
        # A single handle always fits. If packing failed, crawl one handle.
        batch = pending[:1]
        query = account_query(batch)
    for h in batch:
        slot = acc["handles"].setdefault(h, {"status": "pending", "feed_posts": 0, "pages": 0})
        slot["status"] = "active"
    acc["active"] = {
        "handles": batch,
        "query": query,
        "next_token": None,
        "pages": 0,
        "start_time": crawl_start_time(cfg),
    }
    return acc["active"]


def crawl_arguments(active, cfg, common_args):
    args = {
        "query": active["query"],
        "max_results": 25,
        "sort_order": "recency",
        "start_time": active.get("start_time") or crawl_start_time(cfg),
    }
    if active.get("next_token"):
        args["next_token"] = active["next_token"]
    args.update(common_args)
    return args


def finish_batch(st, now_iso=None):
    acc = ensure_accounts(st)
    active = acc.get("active") or {}
    pages = int(active.get("pages") or 0)
    for h in active.get("handles") or []:
        slot = acc["handles"].setdefault(h, {"feed_posts": 0, "pages": 0})
        slot["status"] = "done"
        slot["pages"] = pages
        if now_iso:
            slot["crawled_at"] = now_iso
        slot.pop("next_token", None)
    acc["active"] = None


def note_crawl_page(st, cfg, token, now_iso=None):
    """Advance or finish the active batch after one result page."""
    acc = ensure_accounts(st)
    active = acc.get("active")
    if not isinstance(active, dict):
        return
    active["pages"] = int(active.get("pages") or 0) + 1
    if token and active["pages"] < max_pages_per_batch(cfg):
        active["next_token"] = token
        acc["active"] = active
        return
    # No next page, or the batch hit the page cap. Cap keeps a runaway history
    # from eating the daily budget; leftover pages stay unread on purpose.
    finish_batch(st, now_iso)


def crawl_backlog(st):
    acc = ensure_accounts(st)
    pending = sum(1 for s in (acc.get("handles") or {}).values()
                  if isinstance(s, dict) and s.get("status") in ("pending", "active"))
    done = sum(1 for s in (acc.get("handles") or {}).values()
               if isinstance(s, dict) and s.get("status") == "done")
    return pending, done
