#!/usr/bin/env python3
"""Print the X calls for this round as one JSON object on stdout.

  bin/plan.py --new-run --publish-if-done
  bin/plan.py --new-run --max-calls N

The scripts never call X. An agent runs the printed calls with CallDynamicTool
and passes the result files to bin/ingest.py.

Read-saving rules baked in here:
- since_id search only (start_time is a one-time bootstrap when no id exists).
- Skip the search when the previous sweep found almost nothing, until the quiet
  interval passes. An in-progress next_token is still followed.
- get_posts_by_ids only for ids that still need it, in batches of 25. A shorter
  batch waits across rounds/runs until partial_batch_max_wait_hours.
- Qualified posts are not recounted unless recount_qualified is true.
"""
import json
import math
import os
import sys
import uuid
from datetime import timedelta

from common import (PLAN_FILE, Lock, _atomic_write, budget_remaining_today, budget_roll, jst_iso, load_all,
                    load_config, minute_cap, now_utc, parse_iso, report_calls, save_all, x_time_iso)
from decide import due_for_recount, plan_batches

# Field lists are JSON arrays, matching fanclip-feed (the same x connector).
# A published schema describes these as comma-separated strings; the connector
# this account already runs accepts arrays, which is what we send.
# author_id is requested via expansions. Putting it in post.fields is rejected.
POST_FIELDS = ["created_at", "entities", "public_metrics", "note_post", "text", "id", "lang"]
EXPANSIONS = ["author_id"]
USER_FIELDS = ["username", "name", "id"]
COMMON_ARGS = {"post.fields": POST_FIELDS, "expansions": EXPANSIONS, "user.fields": USER_FIELDS}


def start_run(st, now, cfg, cap=None):
    """Spread today's remaining calls across the hours left. Never force a minimum."""
    rem = budget_remaining_today(st, cfg, now)
    nxt = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    hours_left = max(1, math.ceil((nxt - now).total_seconds() / 3600))
    fair = math.ceil(rem / hours_left) if rem else 0
    allowance = min(fair, cfg["budget"]["max_calls_per_run"], rem)
    if cap is not None:
        allowance = min(allowance, cap)
    st["run"] = {
        "id": now.strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:6],
        "started_at": jst_iso(now),
        "allowance": allowance,
        "used": 0,
        "round": 0,
        "pages": 0,
        "searched": False,
        "search_new": 0,
        "new_posts": 0,
        "recounted": [],
        "closed": False,
    }
    return st["run"]


def want_search(st, run, now, cfg):
    """'next' to continue a page, 'first' to open a since_id sweep, or None.

    An in-progress next_token is followed even during a quiet interval.
    Once the page cap for this run is hit, paging waits until the next run.
    """
    q = st["queries"]["gofile"]
    if q.get("paging"):
        if run.get("pages", 0) >= cfg["max_pages_per_run"]:
            return None
        return "next"
    if run.get("searched"):
        return None
    nxt = parse_iso(q.get("next_search_after"))
    if nxt and now < nxt:
        return None
    return "first"


def search_arguments(q, kind, now, cfg):
    args = {"query": q["query"], "max_results": 25, "sort_order": "recency"}
    if kind == "next":
        pg = q.get("paging") or {}
        args["next_token"] = pg.get("next_token")
        if pg.get("since_id") or q.get("since_id"):
            args["since_id"] = pg.get("since_id") or q.get("since_id")
    elif q.get("since_id"):
        args["since_id"] = q["since_id"]
    else:
        # Only when the seen set has no watermark at all. Hourly runs send since_id.
        args["start_time"] = x_time_iso(now - timedelta(hours=cfg["bootstrap_lookback_hours"]))
    args.update(COMMON_ARGS)
    return args


def _oldest_wait_hours(stamps, now):
    if not stamps:
        return 0
    return max(0.0, (now.timestamp() - min(stamps)) / 3600.0)


def _pending_urgent(st, pend_ids, now, cfg):
    """True when a short hydrate batch must go out before the qualify window closes."""
    grace_s = float(cfg["qualify_grace_minutes"]) * 60.0
    window = float(cfg["qualify_window_minutes"])
    for pid in pend_ids:
        info = (st.get("pending") or {}).get(pid) or {}
        created = parse_iso(info.get("created_at"))
        if created is not None:
            if (now - created).total_seconds() / 60.0 >= window:
                return True
        elif now.timestamp() - (info.get("first_seen") or now.timestamp()) >= grace_s:
            return True
    return False


def make_plan(st, posts, now, cfg):
    """Choose calls. Does not write files. Returns (calls, info)."""
    run = st.get("run") or start_run(st, now, cfg)
    rem_day = budget_remaining_today(st, cfg, now)
    cap_min = minute_cap(st, now)
    avail = max(0, min(run["allowance"] - run["used"], cfg["budget"]["max_calls_per_round"], rem_day))
    if cap_min is not None:
        avail = min(avail, cap_min)

    q = st["queries"]["gofile"]
    desired = []

    def add(kind, tool, args, **extra):
        desired.append(dict(kind=kind, tool=tool, arguments=args, **extra))

    mode = want_search(st, run, now, cfg)
    if mode:
        add("search", "search_posts_all", search_arguments(q, mode, now, cfg),
            query_key="gofile", page=mode, since_id=(q.get("paging") or {}).get("since_id") if mode == "next" else q.get("since_id"))

    batch = cfg["batch_size"]
    wait_h = cfg["partial_batch_max_wait_hours"]
    pend_ids = sorted(st.get("pending") or {}, key=lambda pid: (
        (st["pending"][pid] or {}).get("first_seen", 0),
        int(pid) if str(pid).isdigit() else 0,
    ))
    if pend_ids:
        oldest = _oldest_wait_hours([(st["pending"][i] or {}).get("first_seen", now.timestamp()) for i in pend_ids], now)
        # A post inside the 1-hour window cannot wait hours to fill a batch of 25.
        if _pending_urgent(st, pend_ids, now, cfg):
            oldest = max(oldest, wait_h)
        for ids in plan_batches(pend_ids, batch, oldest, wait_h):
            add("hydrate", "get_posts_by_ids", dict({"ids": [str(i) for i in ids]}, **COMMON_ARGS), ids=[str(i) for i in ids])

    due = []
    recounted = set(run.get("recounted") or [])
    pending = set(st.get("pending") or {})
    for pid, p in posts.items():
        if pid in recounted or pid in pending or p.get("gone"):
            continue
        if not due_for_recount(p, now, cfg):
            continue
        if p.get("qualified"):
            interval = cfg["qualified_recount_interval_seconds"]
            overdue = now.timestamp() - (p.get("_counted_ts") or 0) - interval
        else:
            # Minutes past the 1-hour mark. These cannot sit until a batch of 25 fills.
            overdue = 10**9
        due.append((overdue, p.get("impressions") or 0, pid))
    due.sort(key=lambda t: (-t[0], -t[1]))
    if due:
        oldest = max(t[0] for t in due) / 3600.0
        if any(overdue >= 10**9 for overdue, _, _pid in due):
            oldest = max(oldest, wait_h)
        for ids in plan_batches([pid for _, _, pid in due], batch, oldest, wait_h):
            add("recount", "get_posts_by_ids", dict({"ids": [str(i) for i in ids]}, **COMMON_ARGS), ids=[str(i) for i in ids])

    info = {"wait_seconds": None, "reason": None, "budget_left_today": rem_day}
    if not desired:
        info["reason"] = "nothing-due"
        calls = []
    elif avail <= 0 and cap_min == 0 and desired:
        info["wait_seconds"] = 60
        info["reason"] = "minute-budget"
        calls = []
    elif avail <= 0:
        info["reason"] = "budget"
        calls = []
    else:
        calls = desired[:avail]
    for i, c in enumerate(calls):
        c["call_id"] = "C%d" % (i + 1)
    info["done"] = not calls and not info["wait_seconds"]
    return calls, info


def _next_step(calls, info):
    if calls:
        files = " ".join("%s=<file>" % c["call_id"] for c in calls)
        return ("Make every call below with CallDynamicTool(namespace='x', toolName=<tool>, "
                "arguments=<arguments>, write_to_file=true) in one parallel batch. Copy arguments "
                "verbatim. Do not add calls for ids that are not listed (short batches wait on purpose). "
                "Then run: python3 bin/ingest.py --publish-if-done " + files)
    if info.get("wait_seconds"):
        return "Minute budget is empty. Wait 60 seconds, then run: python3 bin/plan.py"
    if "--publish-if-done" in sys.argv:
        return "No X calls. Publishing now (see output below)."
    return "No X calls. Run: bash bin/publish.sh"


def print_plan(st, posts, now, cfg=None):
    cfg = cfg or load_config()
    run = st.get("run") or start_run(st, now, cfg)
    calls, info = make_plan(st, posts, now, cfg)
    if info["done"] and not run.get("closed"):
        run["closed"] = True
        st.setdefault("stats", {}).setdefault("runs", [])
        st["stats"]["runs"] = (st["stats"]["runs"] + [{
            "id": run.get("id"),
            "started_at": run.get("started_at"),
            "used": run.get("used", 0),
            "new_posts": run.get("new_posts", 0),
            "search_new": run.get("search_new", 0),
        }])[-48:]
    stored = {}
    for c in calls:
        stored[c["call_id"]] = {k: v for k, v in c.items() if k not in ("arguments",)}
    _atomic_write(PLAN_FILE, json.dumps({
        "run_id": run.get("id"),
        "round": run.get("round", 0) + 1,
        "calls": stored,
    }, ensure_ascii=False, indent=1) + "\n")
    out = {
        "run_id": run.get("id"),
        "round": run.get("round", 0) + 1,
        "calls_this_run": int(run.get("used") or 0),
        "run_allowance": run.get("allowance"),
        "budget_left_today": info["budget_left_today"],
        "pending": len(st.get("pending") or {}),
        "done": info["done"],
        "next_step": _next_step(calls, info),
        "calls": [{"call_id": c["call_id"], "tool": c["tool"], "arguments": c["arguments"]} for c in calls],
    }
    if info.get("wait_seconds"):
        out["wait_seconds"] = info["wait_seconds"]
        out["done"] = False
    if info.get("reason"):
        out["reason"] = info["reason"]
    print(json.dumps(out, ensure_ascii=False, separators=(",", ":")))
    report_calls(run)
    return calls


def publish_if_done(calls):
    import subprocess
    if "--publish-if-done" in sys.argv and calls is not None and len(calls) == 0:
        sys.stdout.flush()
        subprocess.run(["bash", os.path.join(os.path.dirname(os.path.abspath(__file__)), "publish.sh")], check=True)


def main():
    cfg = load_config()
    with Lock():
        st, posts, seen = load_all(cfg)
        now = now_utc()
        budget_roll(st, now)
        cap = None
        if "--max-calls" in sys.argv:
            cap = int(sys.argv[sys.argv.index("--max-calls") + 1])
        if "--new-run" in sys.argv or not st.get("run"):
            start_run(st, now, cfg, cap)
        calls = print_plan(st, posts, now, cfg)
        save_all(st, posts, seen)
    publish_if_done(calls)


if __name__ == "__main__":
    main()
