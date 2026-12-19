"""Shared helpers for the gofile-feed collector.

The scripts never call X and never open gofile.io. X data arrives only as result
files that an agent saved from the x MCP tools. No secrets are stored here.
"""
import fcntl
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone

ROOT = os.environ.get("GOFILE_FEED_ROOT") or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATE_DIR = os.path.join(ROOT, "state")
DATA_DIR = os.path.join(ROOT, "data")
CONFIG_FILE = os.path.join(ROOT, "config.json")
STATE_FILE = os.path.join(STATE_DIR, "state.json")
POSTS_FILE = os.path.join(STATE_DIR, "posts.json")
SEEN_FILE = os.path.join(STATE_DIR, "seen.json")
PLAN_FILE = os.path.join(STATE_DIR, "plan.json")
FEED_FILE = os.path.join(DATA_DIR, "gofile-feed.json")
LOCK_FILE = os.path.join(STATE_DIR, ".lock")

JST = timezone(timedelta(hours=9))

# Hard ceiling: the X account allows 30 reads/minute, shared with other tools.
ROUND_HARD_MAX = 20
BATCH_HARD_MAX = 25  # search_posts_all / get_posts_by_ids return at most 25

# Fallback when a key is missing from config.json. The file is the source of truth.
DEFAULTS = {
    "search_query": "(url:gofile.io OR \"gofile.io/d\") -is:retweet",
    "require_japanese": True,
    "index_lag_hours": 2,
    "search_max_age_hours": 4,
    "exclude_phrases": [],
    "recount_qualified": False,
    "qualified_recount_interval_seconds": 604800,
    "gone_keep_days": 7,
    "max_posts": 20000,
    "max_feed_bytes": 19_500_000,
    "batch_size": 25,
    "max_pages_per_run": 30,
    "partial_batch_max_wait_hours": 0,
    "bootstrap_lookback_hours": 6,
    "account_crawl": {
        "enabled": True,
        "query_max_chars": 1024,
        "max_calls_per_run": 12,
        "max_pages_per_batch": 40,
        "start_time": "2006-03-21T00:00:00Z",
    },
    "budget": {
        "daily_calls": 360,
        "max_calls_per_round": 20,
        "max_calls_per_run": 40,
        "account_reserve": 200,
    },
}

READS_RE = re.compile(
    r"X reads left for this user:\s*(\d+) of (\d+) this minute.*?(\d+) of (\d+) today",
    re.S,
)
FULL_TEXT_RE = re.compile(r"Full text:\s*(\S+?\.txt)")


def now_utc():
    return datetime.now(timezone.utc)


def jst_iso(dt):
    return dt.astimezone(JST).strftime("%Y-%m-%dT%H:%M:%S+09:00")


def parse_iso(s):
    if not s:
        return None
    s = str(s).strip().replace("Z", "+00:00")
    try:
        return datetime.fromisoformat(s)
    except ValueError:
        s2 = re.sub(r"\.\d+", "", s)
        return datetime.fromisoformat(s2)


def snowflake_id_at(dt):
    """Smallest X post id whose time is dt. Used to lag since_id."""
    ms = int(dt.timestamp() * 1000)
    return (ms - 1288834974657) << 22


def snowflake_time(sid):
    """UTC time encoded in an X post id. Small test ids are not snowflakes."""
    try:
        n = int(sid)
    except (TypeError, ValueError):
        return None
    if n < 10**15:
        return None
    ms = (n >> 22) + 1288834974657
    return datetime.fromtimestamp(ms / 1000.0, timezone.utc)


def x_time_iso(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def as_int(v):
    """Parse a metric. Booleans are not numbers (bool is a subclass of int)."""
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, int):
        return v
    if isinstance(v, float):
        return int(v)
    if isinstance(v, str) and v.strip().isdigit():
        return int(v.strip())
    return None


class Lock:
    def __enter__(self):
        os.makedirs(STATE_DIR, exist_ok=True)
        self.f = open(LOCK_FILE, "w")
        fcntl.flock(self.f, fcntl.LOCK_EX)
        return self

    def __exit__(self, *a):
        fcntl.flock(self.f, fcntl.LOCK_UN)
        self.f.close()


def _read_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return default


def _atomic_write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)


def dump_lines(obj_dict, sort_key=None):
    """One entry per line so git diffs stay small."""
    if sort_key is None:
        keys = sorted(obj_dict.keys(), key=lambda s: int(s) if str(s).isdigit() else str(s))
    else:
        keys = sorted(obj_dict.keys(), key=sort_key)
    if not keys:
        return "{}\n"
    lines = [
        json.dumps(k, ensure_ascii=False) + ": " + json.dumps(obj_dict[k], ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        for k in keys
    ]
    return "{\n" + ",\n".join(lines) + "\n}\n"


def _overlay(base, raw):
    out = dict(base)
    for k, v in (raw or {}).items():
        if k in ("budget", "account_crawl") and isinstance(v, dict):
            merged = dict(base.get(k) or {})
            merged.update(v)
            out[k] = merged
        else:
            out[k] = v
    return out


def normalize_config(raw):
    """Fill gaps from DEFAULTS and clamp values that would waste or overspend reads."""
    cfg = _overlay(DEFAULTS, raw or {})
    b = dict(DEFAULTS["budget"])
    b.update(cfg.get("budget") or {})
    phrases = []
    for p in cfg.get("exclude_phrases") or []:
        if isinstance(p, str) and p.strip():
            phrases.append(p.strip())
    cfg["exclude_phrases"] = phrases
    cfg["search_query"] = str(cfg.get("search_query") or DEFAULTS["search_query"])
    cfg["require_japanese"] = bool(cfg.get("require_japanese", True))
    cfg["index_lag_hours"] = max(0.5, float(cfg.get("index_lag_hours") or 2))
    cfg["search_max_age_hours"] = max(cfg["index_lag_hours"], float(cfg.get("search_max_age_hours") or 4))
    cfg["recount_qualified"] = bool(cfg.get("recount_qualified"))
    cfg["qualified_recount_interval_seconds"] = max(0, int(cfg["qualified_recount_interval_seconds"]))
    cfg["gone_keep_days"] = max(0, int(cfg["gone_keep_days"]))
    cfg["max_posts"] = max(1, int(cfg["max_posts"]))
    cfg["max_feed_bytes"] = max(1000, int(cfg["max_feed_bytes"]))
    cfg["batch_size"] = max(1, min(BATCH_HARD_MAX, int(cfg["batch_size"])))
    cfg["max_pages_per_run"] = max(1, int(cfg["max_pages_per_run"]))
    cfg["partial_batch_max_wait_hours"] = max(0, float(cfg["partial_batch_max_wait_hours"]))
    cfg["bootstrap_lookback_hours"] = max(1, int(cfg["bootstrap_lookback_hours"]))
    crawl = dict(DEFAULTS["account_crawl"])
    crawl.update(cfg.get("account_crawl") or {})
    crawl["enabled"] = bool(crawl.get("enabled", True))
    crawl["query_max_chars"] = max(64, min(1024, int(crawl.get("query_max_chars") or 1024)))
    crawl["max_calls_per_run"] = max(0, int(crawl.get("max_calls_per_run") or 0))
    crawl["max_pages_per_batch"] = max(1, int(crawl.get("max_pages_per_batch") or 40))
    crawl["start_time"] = str(crawl.get("start_time") or DEFAULTS["account_crawl"]["start_time"])
    cfg["account_crawl"] = crawl
    b["daily_calls"] = max(0, int(b["daily_calls"]))
    b["max_calls_per_round"] = max(1, min(ROUND_HARD_MAX, int(b["max_calls_per_round"])))
    b["max_calls_per_run"] = max(1, int(b["max_calls_per_run"]))
    b["account_reserve"] = max(0, int(b["account_reserve"]))
    cfg["budget"] = b
    return cfg


def load_config():
    raw = _read_json(CONFIG_FILE, {})
    return normalize_config(raw)


def default_state(cfg):
    return {
        "version": 1,
        "queries": {
            "gofile": {
                "query": cfg["search_query"],
                "since_id": None,
                "paging": None,
                "next_search_after": None,
                "last_new": None,
            }
        },
        "budget": {
            "utc_day": None,
            "used": 0,
            "reads_left_today": None,
            "reads_left_minute": None,
            "observed_at": None,
            "history": {},
        },
        "run": None,
        "pending": {},
        "accounts": {"handles": {}, "active": None},
        "excluded_counts": {"minor": 0, "voyeur": 0, "phrase": 0, "foreign": 0},
        "errors": [],
        "stats": {"runs": []},
    }


def load_all(cfg=None):
    cfg = cfg or load_config()
    st = _read_json(STATE_FILE, None) or default_state(cfg)
    st.setdefault("pending", {})
    st.setdefault("errors", [])
    st.setdefault("stats", {"runs": []})
    st.setdefault("excluded_counts", {})
    acc = st.setdefault("accounts", {"handles": {}, "active": None})
    if not isinstance(acc.get("handles"), dict):
        acc["handles"] = {}
    acc.setdefault("active", None)
    for k in ("minor", "voyeur", "phrase", "foreign"):
        st["excluded_counts"].setdefault(k, 0)
    st.setdefault("queries", {})
    q = st["queries"].setdefault("gofile", {})
    # A query change invalidates the pagination token. since_id stays so we don't
    # walk history again.
    if q.get("query") not in (None, cfg["search_query"]):
        q["paging"] = None
    q["query"] = cfg["search_query"]
    q.setdefault("since_id", None)
    q.setdefault("paging", None)
    q.setdefault("next_search_after", None)
    q.setdefault("last_new", None)
    st.setdefault("budget", default_state(cfg)["budget"])
    posts = _read_json(POSTS_FILE, {})
    seen = _read_json(SEEN_FILE, {})
    return st, posts, seen


def save_all(st, posts, seen):
    os.makedirs(STATE_DIR, exist_ok=True)
    _atomic_write(STATE_FILE, json.dumps(st, ensure_ascii=False, indent=1, sort_keys=True) + "\n")
    _atomic_write(POSTS_FILE, dump_lines(posts))
    _atomic_write(SEEN_FILE, dump_lines(seen))


def budget_roll(st, now=None):
    """Reset the daily counter at 00:00 UTC. The X day is shared with other tools."""
    now = now or now_utc()
    day = now.strftime("%Y-%m-%d")
    b = st.setdefault("budget", {})
    if b.get("utc_day") != day:
        if b.get("utc_day"):
            b.setdefault("history", {})[b["utc_day"]] = b.get("used", 0)
            for d in sorted(b["history"])[:-14]:
                del b["history"][d]
        b["utc_day"] = day
        b["used"] = 0
        b["reads_left_today"] = None
        b["reads_left_minute"] = None
    return b


def budget_remaining_today(st, cfg, now=None):
    b = budget_roll(st, now)
    rem = cfg["budget"]["daily_calls"] - int(b.get("used") or 0)
    if b.get("reads_left_today") is not None:
        rem = min(rem, int(b["reads_left_today"]) - cfg["budget"]["account_reserve"])
    return max(0, rem)


def minute_cap(st, now):
    """Reads left this minute, or None if the observation is stale (the minute rolled)."""
    b = st.get("budget") or {}
    if b.get("reads_left_minute") is None:
        return None
    obs = parse_iso(b.get("observed_at"))
    if obs is None or (now - obs).total_seconds() > 55:
        return None
    return int(b["reads_left_minute"])


def extract_json_values(s):
    """Scan text that may contain several JSON values plus prose. Skip broken fragments."""
    dec = json.JSONDecoder()
    vals = []
    i = 0
    n = len(s)
    while i < n:
        if s[i] not in "{[":
            i += 1
            continue
        try:
            obj, end = dec.raw_decode(s, i)
        except json.JSONDecodeError:
            i += 1
            continue
        vals.append(obj)
        i = end
    return vals


def _richness(p):
    score = 0
    if isinstance(p, dict):
        if p.get("entities"):
            score += 4
        if p.get("public_metrics"):
            score += 2
        if p.get("author_id"):
            score += 1
        if p.get("created_at"):
            score += 1
        if p.get("note_post") or p.get("note_tweet"):
            score += 2
        if p.get("text"):
            score += 1
    return score


def _merge_post(a, b):
    """Keep the fuller post object and fill empty fields from the other copy."""
    if _richness(b) > _richness(a):
        a, b = b, a
    out = dict(a)
    for k, v in b.items():
        if out.get(k) in (None, "", [], {}):
            out[k] = v
    return out


def merge_x_payloads(vals):
    """Merge every X-shaped object in a result file. Unrelated JSON is ignored."""
    datas, errors, users, metas = [], [], [], []
    saw = False
    for v in vals:
        if isinstance(v, list):
            if v and all(isinstance(x, dict) and "id" in x for x in v):
                datas.append(v)
                saw = True
            continue
        if not isinstance(v, dict):
            continue
        if not any(k in v for k in ("data", "meta", "errors", "includes")):
            continue
        saw = True
        d = v.get("data")
        if isinstance(d, dict):
            datas.append([d])
        elif isinstance(d, list):
            datas.append(d)
        if v.get("errors"):
            err = v["errors"]
            errors.extend(err if isinstance(err, list) else [err])
        inc = v.get("includes") or {}
        if isinstance(inc, dict) and inc.get("users"):
            users.extend(inc["users"])
        if isinstance(v.get("meta"), dict):
            metas.append(v["meta"])
    if not saw:
        return None
    by_id = {}
    order = []
    for batch in datas:
        for p in batch:
            if not isinstance(p, dict) or "id" not in p:
                continue
            pid = str(p["id"])
            if pid not in by_id:
                order.append(pid)
                by_id[pid] = p
            else:
                by_id[pid] = _merge_post(by_id[pid], p)
    meta = {}
    for m in metas:
        meta.update(m)
    user_by_id = {}
    for u in users:
        if isinstance(u, dict) and u.get("id") is not None:
            user_by_id[str(u["id"])] = u
    return {
        "data": [by_id[i] for i in order],
        "errors": errors,
        "includes": {"users": list(user_by_id.values())},
        "meta": meta,
    }


def parse_result_text(s):
    rm = READS_RE.search(s or "")
    rmin = int(rm.group(1)) if rm else None
    rday = int(rm.group(3)) if rm else None
    obj = merge_x_payloads(extract_json_values(s or ""))
    return obj, rmin, rday


def read_raw(path):
    """Return (payload or None, reads_left_minute, reads_left_today, raw_text).

    Follows a 'Full text:' pointer when write_to_file truncated the result.
    """
    with open(path, encoding="utf-8", errors="replace") as f:
        s = f.read()
    seen_paths = {os.path.abspath(path)}
    for _ in range(3):
        m = FULL_TEXT_RE.search(s)
        if not m:
            break
        nxt = m.group(1)
        if not os.path.isabs(nxt):
            nxt = os.path.join(os.path.dirname(os.path.abspath(path)), nxt)
        nxt = os.path.abspath(nxt)
        if nxt in seen_paths or not os.path.exists(nxt):
            break
        seen_paths.add(nxt)
        with open(nxt, encoding="utf-8", errors="replace") as f:
            s = f.read()
    obj, rmin, rday = parse_result_text(s)
    return obj, rmin, rday, s


def log(*a):
    print(*a, file=sys.stderr)


def report_calls(run):
    """Stable line. The number is how many X calls this run has used so far."""
    log("calls this run: %d" % int((run or {}).get("used") or 0))
