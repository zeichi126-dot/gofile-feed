#!/usr/bin/env python3
"""Merge X result files into state, rewrite the feed, print the next plan.

  bin/ingest.py --publish-if-done C1=<path> C2=<path>
  bin/ingest.py --rebuild          # retention + fresh generated_at, no X data
  bin/ingest.py --reads-left=MIN/TODAY   # optional, if the result file has no reads line

A result file may be prose plus several JSON objects. Truncated files that say
'Full text: <path>' are read from that path. gofile.io is never opened.
"""
import json
import os
import re
import sys

from accounts import enqueue_from_posts, note_crawl_page
from common import (PLAN_FILE, Lock, budget_roll, jst_iso, load_all, load_config, log, now_utc, parse_iso,
                    read_raw, report_calls, save_all, snowflake_time)
from decide import handle_found_post, record_from_post, accept_ready
from feed import build_feed


def err(st, msg):
    log("WARN:", msg)
    st["errors"] = (st.get("errors") or [])[-29:] + [{"at": jst_iso(now_utc()), "msg": msg[:500]}]


def attach_quoted(post, obj):
    """Copy quoted tweets from includes onto the post so mention checks can see them."""
    if not isinstance(post, dict):
        return post
    inc = (obj or {}).get("includes") or {}
    by_id = {}
    for t in (inc.get("tweets") or []) + (inc.get("posts") or []):
        if isinstance(t, dict) and t.get("id") is not None:
            by_id[str(t["id"])] = t
    found = []
    for r in (post.get("referenced_tweets") or post.get("referenced_posts") or []):
        if isinstance(r, dict) and r.get("type") == "quoted":
            t = by_id.get(str(r.get("id") or ""))
            if t:
                found.append(t)
    if found:
        post["_quoted"] = found
    return post


def users_of(obj):
    out = {}
    for u in ((obj.get("includes") or {}).get("users") or []):
        if isinstance(u, dict) and u.get("id") is not None:
            out[str(u["id"])] = u
    return out


def _newest_id(ids, meta):
    cands = [str(x) for x in (meta.get("newest_id"),) if x and str(x).isdigit()]
    cands += [i for i in ids if str(i).isdigit()]
    if not cands:
        return None
    return max(cands, key=lambda s: int(s))


def _post_time(post):
    created = parse_iso(post.get("created_at"))
    if created is not None:
        return created
    return snowflake_time(post.get("id"))


def page_reached_old_posts(data, now, cfg):
    """True when this recency page has reached posts older than the search lookback."""
    late = float(cfg["search_max_age_hours"]) * 3600.0
    oldest = None
    reached = False
    for post in data or []:
        created = _post_time(post)
        if created is None:
            continue
        if oldest is None or created < oldest:
            oldest = created
        if (now - created).total_seconds() > late:
            reached = True
    return reached, oldest


def _oldest_id(ids):
    nums = [i for i in ids if str(i).isdigit()]
    if not nums:
        return None
    return min(nums, key=lambda s: int(s))


def finish_sweep(q, run, now, cfg, newest):
    """The page reached seen posts, or the API has no next page. Stop paging."""
    q["paging"] = None
    prev = q.get("since_id")
    cands = [x for x in (newest, prev) if x and str(x).isdigit()]
    if cands:
        q["since_id"] = max(cands, key=lambda s: int(s))
    q["last_new"] = int(run.get("search_new") or 0)
    q["next_search_after"] = None
    run["sweep_done"] = True


def absorb_search(st, posts, seen, obj, now, cfg, spec, run):
    from decide import page_reached_since_floor
    data = [p for p in (obj.get("data") or []) if isinstance(p, dict)]
    users = users_of(obj)
    q = st["queries"][spec.get("query_key") or "gofile"]
    ids = [str(p["id"]) for p in data if p.get("id") is not None]
    before = set(seen)
    hit = page_reached_since_floor(ids, spec.get("since_id") or q.get("since_id"))
    new_n = len([i for i in ids if i not in before])
    run["search_new"] = int(run.get("search_new") or 0) + new_n
    run["searched"] = True
    if spec.get("page") in ("forward", "first", None):
        run["forward_done"] = True
    run["pages"] = int(run.get("pages") or 0) + 1
    counts = {}
    for p in data:
        action = handle_found_post(st, posts, seen, attach_quoted(p, obj), users, now, cfg, before)
        counts[action] = counts.get(action, 0) + 1
        if action == "feed" and str(p.get("id")) not in before:
            run["new_posts"] = int(run.get("new_posts") or 0) + 1
    meta = obj.get("meta") if isinstance(obj.get("meta"), dict) else {}
    if "meta" not in obj and "data" not in obj:
        err(st, "search returned no meta/data")
        return counts
    token = meta.get("next_token") or meta.get("pagination_token")
    newest = _newest_id(ids, meta)
    if spec.get("page") == "next":
        newest = (q.get("paging") or {}).get("newest_id") or newest
    too_old, oldest_at = page_reached_old_posts(data, now, cfg)
    # A forward look that finds nothing must not throw away a still-young cursor.
    if spec.get("page") in ("forward", "first") and not data and q.get("paging") and not too_old:
        log("search page: 0 posts; keeping the young cursor")
        return counts
    # Recency order: once a page contains a post older than the search lookback,
    # every later page is older. Stop, and move since_id up to the newest id so
    # the next hour searches forward instead of backward.
    if hit or not token or not data or too_old:
        finish_sweep(q, run, now, cfg, newest if spec.get("page") != "next" else ((q.get("paging") or {}).get("newest_id") or newest))
    else:
        q["paging"] = {
            "next_token": token,
            "since_id": spec.get("since_id") or q.get("since_id"),
            "newest_id": newest,
            "oldest_id": _oldest_id(ids),
            "oldest_at": jst_iso(oldest_at) if oldest_at else None,
        }
    log("search page: %d posts, %d new, hit_seen=%s, too_old=%s, %s" % (len(ids), new_n, hit, too_old, counts))
    return counts


def _error_ids(obj):
    """Ids X reported as missing. A bare rate-limit error has no resource id."""
    out = []
    for e in obj.get("errors") or []:
        if not isinstance(e, dict):
            continue
        if e.get("resource_type") not in ("post", "tweet"):
            continue
        rid = str(e.get("resource_id") or e.get("value") or "")
        if rid:
            out.append(rid)
    return out


def absorb_lookup(st, posts, seen, obj, now, cfg, spec, run):
    data = [p for p in (obj.get("data") or []) if isinstance(p, dict)]
    users = users_of(obj)
    found = set()
    before_posts = set(posts)
    for p in data:
        if not isinstance(p, dict) or p.get("id") is None:
            continue
        pid = str(p["id"])
        found.add(pid)
        # Pass the seen set so a seed id is not re-emitted if it was batched by mistake.
        action = handle_found_post(st, posts, seen, attach_quoted(p, obj), users, now, cfg, set(seen))
        # A lookup result that still has no gofile link will never gain one by waiting.
        if action == "lookup":
            _clear = st.setdefault("pending", {})
            _clear.pop(pid, None)
            rec = record_from_post(p, users, now)
            if rec.get("gofile_links"):
                action = accept_ready(st, posts, seen, rec, now, cfg)
            else:
                posts.pop(pid, None)
                seen[pid] = "no-gofile"
                action = "no-gofile"
        if action == "feed" and pid not in before_posts:
            run["new_posts"] = int(run.get("new_posts") or 0) + 1
    asked = [str(i) for i in (spec.get("ids") or [])]
    for rid in _error_ids(obj):
        if rid in found:
            continue
        st.get("pending", {}).pop(rid, None)
        if rid in posts and posts[rid].get("qualified"):
            posts[rid]["gone"] = True
            posts[rid]["_gone_ts"] = int(now.timestamp())
        else:
            posts.pop(rid, None)
            if seen.get(rid, "").startswith("seed"):
                pass
            else:
                seen[rid] = "missing"
        found.add(rid)
    for pid in asked:
        if pid in found:
            continue
        pe = (st.get("pending") or {}).get(pid)
        if not pe:
            continue
        pe["tries"] = int(pe.get("tries") or 0) + 1
        if pe["tries"] >= 3:
            st["pending"].pop(pid, None)
            seen[pid] = "unresolved"
    if spec.get("kind") == "recount":
        run.setdefault("recounted", []).extend(asked)


def absorb_account(st, posts, seen, obj, now, cfg, spec, run):
    """Merge one account-history search page. Does not move the hourly since_id."""
    data = [p for p in (obj.get("data") or []) if isinstance(p, dict)]
    users = users_of(obj)
    before = set(seen)
    counts = {}
    for p in data:
        action = handle_found_post(st, posts, seen, attach_quoted(p, obj), users, now, cfg, before)
        counts[action] = counts.get(action, 0) + 1
        if action == "feed" and str(p.get("id")) not in before:
            run["new_posts"] = int(run.get("new_posts") or 0) + 1
    meta = obj.get("meta") if isinstance(obj.get("meta"), dict) else {}
    if "meta" not in obj and "data" not in obj:
        err(st, "account crawl returned no meta/data")
        return counts
    token = meta.get("next_token") or meta.get("pagination_token")
    if not data:
        token = None
    note_crawl_page(st, cfg, token, jst_iso(now))
    run["account_calls"] = int(run.get("account_calls") or 0) + 1
    enqueue_from_posts(st, posts)
    active = (st.get("accounts") or {}).get("active") or {}
    log("account crawl: %d posts, handles %s, pages %s, next=%s, %s" % (
        len(data), ",".join(spec.get("handles") or active.get("handles") or []),
        (active.get("pages") if active else "done"), bool(token and active), counts))
    return counts


def main():
    cfg = load_config()
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    rebuild = "--rebuild" in sys.argv
    with Lock():
        st, posts, seen = load_all(cfg)
        now = now_utc()
        b = budget_roll(st, now)
        run = st.get("run") or {}
        try:
            plan = json.load(open(PLAN_FILE, encoding="utf-8"))
        except FileNotFoundError:
            plan = {"calls": {}}
        for a in sys.argv[1:]:
            m = re.match(r"--reads-left=(\d+)/(\d+)$", a)
            if m:
                b["reads_left_minute"], b["reads_left_today"] = int(m.group(1)), int(m.group(2))
                b["observed_at"] = jst_iso(now)
        loaded = []
        if not rebuild:
            for a in args:
                if "=" not in a:
                    sys.exit("argument must be CALL_ID=FILE, got %r" % a)
                cid, path = a.split("=", 1)
                spec = (plan.get("calls") or {}).get(cid)
                if not spec:
                    err(st, "unknown call id %s (not in current plan) - skipped" % cid)
                    continue
                if not os.path.exists(path):
                    err(st, "missing file for %s: %s" % (cid, path))
                    continue
                obj, rmin, rday, raw = read_raw(path)
                b["used"] = int(b.get("used") or 0) + 1
                run["used"] = int(run.get("used") or 0) + 1
                if rday is not None:
                    b["reads_left_today"] = rday
                    b["reads_left_minute"] = rmin
                    b["observed_at"] = jst_iso(now)
                if obj is None:
                    err(st, "%s (%s) returned no usable JSON: %s" % (cid, spec.get("kind"), raw[:300].replace("\n", " ")))
                    continue
                loaded.append((cid, spec, obj))
            for cid, spec, obj in loaded:
                if spec.get("kind") == "search":
                    absorb_search(st, posts, seen, obj, now, cfg, spec, run)
                elif spec.get("kind") == "account":
                    absorb_account(st, posts, seen, obj, now, cfg, spec, run)
                else:
                    absorb_lookup(st, posts, seen, obj, now, cfg, spec, run)
            if loaded:
                run["round"] = int(run.get("round") or 0) + 1
            st["run"] = run or None

        from plan import release_stale_paging
        release_stale_paging(st, now, cfg)
        n_posts, size = build_feed(st, posts, seen, now, cfg)
        enqueue_from_posts(st, posts)
        from accounts import crawl_backlog
        crawl_pending, crawl_done = crawl_backlog(st)
        cands = sum(1 for p in posts.values() if not p.get("qualified") and not p.get("gone"))
        log("summary: files %d, feed %d posts (%.1f KB), pending %d, candidates %d, crawl %d pending/%d done, excluded %s, today %d/%d, reads left today %s"
            % (len(loaded), n_posts, size / 1024.0, len(st.get("pending") or {}), cands,
               crawl_pending, crawl_done,
               json.dumps(st.get("excluded_counts") or {}, ensure_ascii=False),
               b.get("used") or 0, cfg["budget"]["daily_calls"], b.get("reads_left_today")))
        calls = None
        if rebuild or "--no-plan" in sys.argv:
            report_calls(st.get("run"))
        else:
            from plan import print_plan
            calls = print_plan(st, posts, now, cfg)
        save_all(st, posts, seen)
    if calls is not None:
        from plan import publish_if_done
        publish_if_done(calls)


if __name__ == "__main__":
    main()
