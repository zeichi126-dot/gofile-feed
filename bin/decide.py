"""Decisions that keep X reads down: what to store, what to drop, what to batch.

No network. Callers pass posts that an agent already fetched.
"""
from common import as_int, jst_iso, parse_iso
from textutil import exclusion_reason, expand_text, format_text, is_retweet, post_body


def status_url(handle, pid):
    return "https://x.com/%s/status/%s" % (handle or "i", pid)


def author_of(post, users):
    users = users or {}
    author = users.get(str(post.get("author_id") or "")) or {}
    if not author and isinstance(post.get("author"), dict):
        author = post["author"]
    return author


def has_impressions(post):
    pm = post.get("public_metrics") or {}
    return as_int(pm.get("impression_count")) is not None


def gofile_links_of(post):
    text, urls = post_body(post)
    return expand_text(text, urls)


def classify_post(post, phrases, users=None):
    """What a single payload can support without another X call.

    ready: both a confirmed gofile.io link and impression_count are present.
    lookup: one of those is missing, so get_posts_by_ids is the only way.
    repost / excluded: do not spend a lookup.
    """
    if is_retweet(post):
        return "repost", None
    text, _urls = post_body(post)
    author = author_of(post, users)
    extra = (author.get("name") or "") + "\n" + (author.get("username") or "")
    reason = exclusion_reason(text, phrases, extra=extra)
    if reason:
        return "excluded", reason
    _raw, links = gofile_links_of(post)
    if links and has_impressions(post):
        return "ready", None
    return "lookup", None


def still_viable(post, now, cfg):
    """Below-threshold posts that still have a realistic chance to cross.

    During the grace window every candidate is kept (impressions have barely
    started). After that, a post is kept only when its stored impressions are
    at least growth_keep_ratio of a straight line from 0 up to the threshold
    at candidate_keep_hours. Posts past that age are dropped. No X call is
    needed for this check: it uses numbers we already stored.
    """
    if post.get("qualified"):
        return True
    posted = parse_iso(post.get("posted_at"))
    if not posted:
        return False
    age_h = (now - posted).total_seconds() / 3600.0
    if age_h >= float(cfg["candidate_keep_hours"]):
        return False
    imp = post.get("impressions")
    if not isinstance(imp, int) or isinstance(imp, bool):
        return True
    if age_h <= float(cfg["growth_grace_hours"]):
        return True
    keep_h = float(cfg["candidate_keep_hours"]) or 1.0
    pace = cfg["impression_threshold"] * (age_h / keep_h)
    return imp >= pace * float(cfg["growth_keep_ratio"])


def is_qualified(post, cfg):
    imp = post.get("impressions")
    return isinstance(imp, int) and not isinstance(imp, bool) and imp > cfg["impression_threshold"]


def due_for_recount(post, now, cfg):
    """Qualified posts are not recounted unless config turns that on.

    Impressions only grow, so a post already in the feed does not need a fresh
    count. Candidates are recounted only while still_viable says they can still
    cross the threshold.
    """
    if post.get("gone"):
        return False
    if post.get("qualified") or is_qualified(post, cfg):
        if not cfg.get("recount_qualified"):
            return False
        interval = cfg["qualified_recount_interval_seconds"]
    else:
        if not still_viable(post, now, cfg):
            return False
        interval = cfg["candidate_recount_interval_seconds"]
    if interval <= 0:
        return False
    counted = post.get("_counted_ts") or 0
    return now.timestamp() - counted >= interval


def plan_batches(ids, batch_size, oldest_wait_hours, max_wait_hours):
    """Full batches of batch_size. A short batch is sent only after max_wait_hours.

    Leftover ids stay unsent so they can join a later round or a later hour.
    """
    ids = list(ids)
    batches = []
    while len(ids) >= batch_size:
        batches.append(ids[:batch_size])
        ids = ids[batch_size:]
    if ids and oldest_wait_hours >= max_wait_hours:
        batches.append(list(ids))
    return batches


def page_hit_seen(post_ids, seen_ids, since_id):
    """True when this page has reached posts we already know about.

    search_posts_all with sort_order=recency is newest-first, so a seen id means
    the next page is older history and is not worth another call.
    """
    seen = set(str(x) for x in seen_ids)
    sid = int(since_id) if since_id and str(since_id).isdigit() else None
    for pid in post_ids:
        pid = str(pid)
        if pid in seen:
            return True
        if sid is not None and pid.isdigit() and int(pid) <= sid:
            return True
    return False


def apply_metrics(p, post, counted_at):
    """Copy metrics that are actually present. Missing keys do not wipe stored numbers."""
    pm = post.get("public_metrics") or {}
    if not isinstance(pm, dict) or not pm:
        return False
    mapping = (
        ("impressions", ("impression_count",)),
        ("likes", ("like_count",)),
        ("reposts", ("repost_count", "retweet_count")),
        ("replies", ("reply_count",)),
        ("quotes", ("quote_count",)),
        ("bookmarks", ("bookmark_count",)),
    )
    changed = False
    for dest, keys in mapping:
        for k in keys:
            n = as_int(pm.get(k)) if k in pm else None
            if n is not None:
                p[dest] = n
                changed = True
                break
    if changed:
        p["counted_at"] = jst_iso(counted_at)
        p["_counted_ts"] = int(counted_at.timestamp())
    return changed


def record_from_post(post, users, counted_at):
    text, urls = post_body(post)
    text_raw, links = expand_text(text, urls)
    author = author_of(post, users)
    handle = author.get("username") or ""
    created = parse_iso(post.get("created_at")) or counted_at
    pid = str(post["id"])
    rec = {
        "id": pid,
        "handle": handle,
        "name": author.get("name") or "",
        "user_id": str(post.get("author_id") or author.get("id") or ""),
        "posted_at": jst_iso(created),
        "lang": post.get("lang") or "",
        "impressions": None,
        "likes": 0,
        "reposts": 0,
        "replies": 0,
        "quotes": 0,
        "bookmarks": 0,
        "counted_at": jst_iso(counted_at),
        "_counted_ts": int(counted_at.timestamp()),
        "gofile_links": links,
        "text_raw": text_raw,
        "gone": False,
        "url": status_url(handle, pid),
    }
    apply_metrics(rec, post, counted_at)
    for k in ("likes", "reposts", "replies", "quotes", "bookmarks"):
        if rec.get(k) is None:
            rec[k] = 0
    return rec


def remember_excluded(st, posts, seen, pid, reason):
    """Drop the body. Keep the id so we never fetch it again, plus a counter."""
    pid = str(pid)
    posts.pop(pid, None)
    prev = str(seen.get(pid, ""))
    if not prev.startswith("excluded:"):
        counts = st.setdefault("excluded_counts", {})
        counts[reason] = int(counts.get(reason, 0)) + 1
    seen[pid] = "excluded:" + reason


def accept_ready(st, posts, seen, rec, now, cfg):
    """Store a post that already has a gofile link and an impression count.

    Seed ids and anything else already finished are not re-emitted.
    """
    pid = str(rec["id"])
    reason = exclusion_reason(
        rec.get("text_raw") or "",
        cfg["exclude_phrases"],
        extra=(rec.get("name") or "") + "\n" + (rec.get("handle") or ""),
    )
    if reason:
        remember_excluded(st, posts, seen, pid, reason)
        return "excluded"
    if not rec.get("gofile_links"):
        posts.pop(pid, None)
        seen[pid] = "no-gofile"
        return "no-gofile"
    if pid in seen and pid not in posts:
        return "duplicate"
    rec = dict(rec)
    rec["id"] = pid
    rec["text"] = format_text(rec.get("text_raw") or "")
    rec["qualified"] = is_qualified(rec, cfg)
    rec["gone"] = False
    rec.pop("_gone_ts", None)
    if not rec["qualified"] and not still_viable(rec, now, cfg):
        posts.pop(pid, None)
        seen[pid] = "dropped"
        return "dropped"
    posts[pid] = rec
    seen[pid] = "feed" if rec["qualified"] else "candidate"
    return "feed" if rec["qualified"] else "candidate"


def refresh_existing(st, posts, seen, post, users, now, cfg):
    """Update a stored post from a payload we already paid for (no extra call)."""
    pid = str(post["id"])
    p = posts[pid]
    author = author_of(post, users)
    text, urls = post_body(post)
    extra = (author.get("name") or p.get("name") or "") + "\n" + (author.get("username") or p.get("handle") or "")
    reason = exclusion_reason(text or p.get("text_raw") or "", cfg["exclude_phrases"], extra=extra)
    if reason:
        remember_excluded(st, posts, seen, pid, reason)
        return "excluded"
    apply_metrics(p, post, now)
    text_raw, links = expand_text(text, urls)
    if links:
        p["gofile_links"] = links
    if text_raw and len(text_raw) >= len(p.get("text_raw") or ""):
        p["text_raw"] = text_raw
    if author.get("username"):
        p["handle"] = author["username"]
        p["url"] = status_url(p["handle"], pid)
    if author.get("name"):
        p["name"] = author["name"]
    if post.get("lang"):
        p["lang"] = post["lang"]
    p["text"] = format_text(p.get("text_raw") or "")
    p["gone"] = False
    p.pop("_gone_ts", None)
    p["qualified"] = is_qualified(p, cfg)
    if p["qualified"]:
        seen[pid] = "feed"
        return "feed"
    if not still_viable(p, now, cfg):
        posts.pop(pid, None)
        seen[pid] = "dropped"
        return "dropped"
    seen[pid] = "candidate"
    return "candidate"


def _clear_pending(st, pid):
    pending = st.get("pending")
    if isinstance(pending, dict):
        pending.pop(pid, None)


def handle_found_post(st, posts, seen, post, users, now, cfg, before_seen):
    """Classify one post from a result we already fetched.

    Ids in before_seen (and any seen id that is not still stored) are not
    emitted again. That includes the spreadsheet seed: those ids are not in
    `posts`, so they never enter the feed.
    """
    if not isinstance(post, dict) or post.get("id") is None:
        return "skip"
    pid = str(post["id"])
    if pid in posts:
        action = refresh_existing(st, posts, seen, post, users, now, cfg)
        _clear_pending(st, pid)
        return action
    if pid in before_seen or (pid in seen and pid not in posts):
        _clear_pending(st, pid)
        return "seen"
    action, info = classify_post(post, cfg["exclude_phrases"], users)
    if action == "repost":
        posts.pop(pid, None)
        seen[pid] = "repost"
        _clear_pending(st, pid)
        return "repost"
    if action == "excluded":
        remember_excluded(st, posts, seen, pid, info)
        _clear_pending(st, pid)
        return "excluded"
    if action == "ready":
        action = accept_ready(st, posts, seen, record_from_post(post, users, now), now, cfg)
        _clear_pending(st, pid)
        return action
    st.setdefault("pending", {})
    st["pending"].setdefault(pid, {"first_seen": int(now.timestamp()), "tries": 0})
    return "lookup"
