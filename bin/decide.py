"""Decisions that keep X reads down: what to store, what to drop, what to batch.

No network. Callers pass posts that an agent already fetched.
"""
from common import as_int, jst_iso, parse_iso, snowflake_time
from textutil import (collect_gofile_links, collect_gofile_titles, merge_titles, context_text, exclusion_reason, expand_text, format_text,
                    is_foreign, is_retweet, normalize_text, post_body)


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


def classify_post(post, phrases, users=None, cfg=None):
    """What a single payload can support without another X call.

    ready: a real gofile.io link and impression_count are both present.
    lookup: a gofile.io link is present but the count is missing.
    no-gofile: the word gofile appears, but there is no gofile.io URL.
    repost / excluded: do not spend a lookup.
    """
    if is_retweet(post):
        return "repost", None
    blob = context_text(post)
    text, _urls = post_body(post)
    author = author_of(post, users)
    extra = (author.get("name") or "") + "\n" + (author.get("username") or "")
    reason = exclusion_reason(blob, phrases, extra=extra)
    if reason:
        return "excluded", reason
    if is_foreign(post, blob, cfg):
        return "excluded", "foreign"
    if not collect_gofile_links(post):
        return "no-gofile", None
    if has_impressions(post):
        return "ready", None
    return "lookup", None


def _has_imp(post):
    imp = post.get("impressions")
    return imp if isinstance(imp, int) and not isinstance(imp, bool) else None


def age_minutes(post, now):
    posted = parse_iso(post.get("posted_at"))
    if not posted:
        return None
    return (now - posted).total_seconds() / 60.0


def counted_age_minutes(post):
    """Age of the post when we last stored impression_count, in minutes."""
    posted = parse_iso(post.get("posted_at"))
    ts = post.get("_counted_ts")
    if not posted or not ts:
        return None
    return (float(ts) - posted.timestamp()) / 60.0


def decide_fate(post, now, cfg):
    """feed, recheck, or drop. Uses numbers already stored. No X call.

    A post already in the feed stays. An observation at or before
    qualify_grace_minutes qualifies when impressions are over the threshold.
    A later observation, up to qualify_late_hours, qualifies when
    impressions/age_hours is at least the threshold. Until that age, a post
    still at or under the threshold is rechecked on every later run. The
    hourly gap can be 75 minutes, so one look under the threshold is not final.
    Past qualify_late_hours, it is dropped and not fetched again.
    """
    if post.get("qualified"):
        return "feed"
    age = age_minutes(post, now)
    if age is None:
        return "drop"
    late = float(cfg["qualify_late_hours"]) * 60.0
    grace = float(cfg["qualify_grace_minutes"])
    threshold = cfg["impression_threshold"]
    imp = _has_imp(post)
    counted = counted_age_minutes(post)
    obs = counted if counted is not None else age
    if imp is not None and obs <= grace and imp > threshold:
        return "feed"
    if imp is not None and grace < obs <= late:
        hours = max(obs / 60.0, 1.0 / 60.0)
        if (imp / hours) >= threshold:
            return "feed"
    if age > late:
        return "drop"
    return "recheck"


def due_for_recount(post, now, cfg):
    """Recheck a below-threshold post on each later run, until the late window.

    A count from the last 30 minutes was taken in this run (search or an
    earlier round). The next hour retries it. Posts already in the feed are
    not recounted unless recount_qualified is on.
    """
    if post.get("gone"):
        return False
    if post.get("qualified"):
        if not cfg.get("recount_qualified"):
            return False
        interval = int(cfg["qualified_recount_interval_seconds"])
        if interval <= 0:
            return False
        return now.timestamp() - (post.get("_counted_ts") or 0) >= interval
    if decide_fate(post, now, cfg) != "recheck":
        return False
    counted = post.get("_counted_ts")
    if counted and now.timestamp() - float(counted) < 30 * 60:
        return False
    return True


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
    """True when this page contains an id we have already stored or the since_id floor."""
    seen = set(str(x) for x in seen_ids)
    if page_reached_since_floor(post_ids, since_id):
        return True
    return any(str(pid) in seen for pid in post_ids)


def page_reached_since_floor(post_ids, since_id):
    """True when recency paging has walked back to the since_id sent with the query.

    A seen id newer than that floor does not count. X indexes some posts late,
    so their ids sit below the newest watermark and show up beside posts we
    already stored. Those pages are still worth reading.
    """
    sid = int(since_id) if since_id and str(since_id).isdigit() else None
    if sid is None:
        return False
    for pid in post_ids:
        if str(pid).isdigit() and int(pid) <= sid:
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
    for link in collect_gofile_links(post):
        if link not in links:
            links.append(link)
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
        "gofile_titles": collect_gofile_titles(post),
        "text_raw": text_raw,
        "_mentions_gofile": bool(links),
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


def _norm_of(post):
    if post.get("norm"):
        return post["norm"]
    return normalize_text(post.get("text_raw") or post.get("text") or "")


def collapse_text_duplicates(posts, seen):
    """Fold qualified posts that share a normalized body into one entry.

    The representative is the one with more impressions. Other ids are kept on
    `merged_ids` and marked seen so they are not collected again. Gone posts
    are left alone.
    """
    groups = {}
    for pid, post in list(posts.items()):
        if not post.get("qualified") or post.get("gone"):
            continue
        key = _norm_of(post)
        post["norm"] = key
        groups.setdefault(key, []).append(pid)
    for ids in groups.values():
        if len(ids) < 2:
            continue
        ids.sort(key=lambda i: ((posts[i].get("impressions") or 0), posts[i].get("posted_at") or ""), reverse=True)
        keep = ids[0]
        merged = list(posts[keep].get("merged_ids") or [])
        for oid in ids[1:]:
            for mid in [oid] + list(posts[oid].get("merged_ids") or []):
                if mid != keep and mid not in merged:
                    merged.append(mid)
            # Keep titles (and links the kept post lacks) from the folded copies.
            other = posts[oid]
            if other.get("gofile_titles"):
                posts[keep]["gofile_titles"] = merge_titles(posts[keep].get("gofile_titles"),
                                                          other.get("gofile_titles"))
            kept_links = list(posts[keep].get("gofile_links") or [])
            for link in other.get("gofile_links") or []:
                if link not in kept_links:
                    kept_links.append(link)
            posts[keep]["gofile_links"] = kept_links
            posts.pop(oid, None)
            if not str(seen.get(oid, "")).startswith("seed"):
                seen[oid] = "merged"
        posts[keep]["merged_ids"] = merged
        seen[keep] = "feed"


def accept_ready(st, posts, seen, rec, now, cfg):
    """Store a post that already has a gofile link and an impression count.

    Seed ids and anything else already finished are not re-emitted. A qualifying
    post whose normalized text is already in the feed is merged instead.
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
    if is_foreign(rec, rec.get("text_raw") or "", cfg):
        remember_excluded(st, posts, seen, pid, "foreign")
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
    rec["norm"] = normalize_text(rec.get("text_raw") or "")
    rec["gone"] = False
    rec.pop("_gone_ts", None)
    fate = decide_fate(rec, now, cfg)
    if fate == "drop":
        posts.pop(pid, None)
        seen[pid] = "dropped"
        return "dropped"
    if fate == "recheck":
        rec["qualified"] = False
        posts[pid] = rec
        seen[pid] = "recheck"
        return "recheck"
    rec["qualified"] = True
    posts[pid] = rec
    seen[pid] = "feed"
    collapse_text_duplicates(posts, seen)
    return "merged" if seen.get(pid) == "merged" else "feed"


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
    if is_foreign(post, text or p.get("text_raw") or "", cfg):
        remember_excluded(st, posts, seen, pid, "foreign")
        return "excluded"
    age_before = age_minutes(p, now)
    was_unqualified = not p.get("qualified")
    apply_metrics(p, post, now)
    text_raw, links = expand_text(text, urls)
    if links:
        p["gofile_links"] = links
    new_titles = collect_gofile_titles(post)
    if new_titles:
        p["gofile_titles"] = merge_titles(p.get("gofile_titles"), new_titles)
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
    p["norm"] = normalize_text(p.get("text_raw") or "")
    p["gone"] = False
    p.pop("_gone_ts", None)
    # The single recheck is the observation taken once the post is an hour old.
    if was_unqualified and age_before is not None and age_before >= float(cfg["qualify_window_minutes"]):
        p["_rechecks"] = int(p.get("_rechecks") or 0) + 1
    fate = decide_fate(p, now, cfg)
    if fate == "drop":
        posts.pop(pid, None)
        seen[pid] = "dropped"
        return "dropped"
    if fate == "recheck":
        p["qualified"] = False
        seen[pid] = "recheck"
        return "recheck"
    p["qualified"] = True
    seen[pid] = "feed"
    collapse_text_duplicates(posts, seen)
    return "merged" if seen.get(pid) == "merged" else "feed"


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
    # A post dropped while it was still young can show up again when the search
    # lags behind the watermark. Reopen only that case. Seed, excluded, and
    # merged ids stay closed.
    if pid not in posts and seen.get(pid) in ("dropped", "no-gofile"):
        created = parse_iso(post.get("created_at")) or snowflake_time(pid)
        late_s = float(cfg["qualify_late_hours"]) * 3600.0
        if created is not None and (now - created).total_seconds() <= late_s:
            seen.pop(pid, None)
        else:
            _clear_pending(st, pid)
            return "seen"
    elif pid in before_seen or (pid in seen and pid not in posts):
        _clear_pending(st, pid)
        return "seen"
    action, info = classify_post(post, cfg["exclude_phrases"], users, cfg)
    if action == "repost":
        posts.pop(pid, None)
        seen[pid] = "repost"
        _clear_pending(st, pid)
        return "repost"
    if action == "excluded":
        remember_excluded(st, posts, seen, pid, info)
        _clear_pending(st, pid)
        return "excluded"
    if action == "no-gofile":
        posts.pop(pid, None)
        seen[pid] = "no-gofile"
        _clear_pending(st, pid)
        return "no-gofile"
    if action == "ready":
        action = accept_ready(st, posts, seen, record_from_post(post, users, now), now, cfg)
        _clear_pending(st, pid)
        return action
    st.setdefault("pending", {})
    slot = st["pending"].setdefault(pid, {"first_seen": int(now.timestamp()), "tries": 0})
    if post.get("created_at") and not slot.get("created_at"):
        slot["created_at"] = post.get("created_at")
    return "lookup"
