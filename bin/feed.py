"""Build data/gofile-feed.json. Qualified posts and recent deletions only."""
import json

from common import FEED_FILE, _atomic_write, jst_iso
from decide import is_qualified, remember_excluded, still_viable
from textutil import exclusion_reason, format_text

PUBLIC_KEYS = [
    "id", "url", "handle", "name", "posted_at", "lang", "impressions", "likes", "reposts",
    "replies", "quotes", "bookmarks", "counted_at", "gofile_links", "text_raw", "text", "gone",
]


def public_post(p):
    q = {k: p.get(k) for k in PUBLIC_KEYS}
    q["gone"] = bool(p.get("gone"))
    q["gofile_links"] = list(p.get("gofile_links") or [])
    q["text"] = format_text(p.get("text_raw") or "")
    if p.get("batch"):
        q["batch"] = p["batch"]
    return q


def apply_retention(st, posts, seen, now, cfg):
    """Drop excluded, hopeless, expired, and over-cap rows. Ids stay in `seen`."""
    phrases = cfg["exclude_phrases"]
    for pid in list(posts):
        p = posts[pid]
        reason = exclusion_reason(p.get("text_raw") or "", phrases,
                                  extra=(p.get("name") or "") + "\n" + (p.get("handle") or ""))
        if reason:
            remember_excluded(st, posts, seen, pid, reason)
            continue
        if p.get("gone"):
            anchor = p.get("_gone_ts") or now.timestamp()
            if now.timestamp() - anchor > cfg["gone_keep_days"] * 86400:
                del posts[pid]
                seen[pid] = "gone-dropped"
            continue
        p["qualified"] = is_qualified(p, cfg)
        if p["qualified"]:
            seen[pid] = "feed"
            continue
        if not still_viable(p, now, cfg):
            del posts[pid]
            seen[pid] = "dropped"
            continue
        seen[pid] = "candidate"

    cands = [pid for pid, p in posts.items() if not p.get("qualified") and not p.get("gone")]
    if len(cands) > cfg["max_candidates"]:
        cands.sort(key=lambda pid: ((posts[pid].get("impressions") or 0), posts[pid].get("posted_at") or ""))
        for pid in cands[:len(cands) - cfg["max_candidates"]]:
            del posts[pid]
            seen[pid] = "dropped"

    def in_feed(pid):
        p = posts[pid]
        return bool(p.get("qualified") or p.get("gone"))

    feed_ids = [pid for pid in posts if in_feed(pid)]
    if len(feed_ids) > cfg["max_posts"]:
        feed_ids.sort(key=lambda pid: (posts[pid].get("posted_at") or "", pid))
        for pid in feed_ids[:len(feed_ids) - cfg["max_posts"]]:
            del posts[pid]
            seen[pid] = "capped"


def render(generated_at, posts_list):
    body = ",\n".join(json.dumps(p, ensure_ascii=False, separators=(",", ":")) for p in posts_list)
    return '{"generated_at": %s,\n"count": %d,\n"posts": [\n%s\n]}\n' % (
        json.dumps(generated_at), len(posts_list), body)


def build_feed(st, posts, seen, now, cfg):
    apply_retention(st, posts, seen, now, cfg)
    ordered = [p for p in posts.values() if p.get("qualified") or p.get("gone")]
    ordered.sort(key=lambda p: (p.get("posted_at") or "", p.get("id") or ""), reverse=True)
    out = [public_post(p) for p in ordered]
    gen = jst_iso(now)
    text = render(gen, out)
    while len(text.encode("utf-8")) > cfg["max_feed_bytes"] and out:
        cut = max(1, len(out) // 50)
        for p in out[-cut:]:
            seen[p["id"]] = "capped"
            posts.pop(p["id"], None)
        out = out[:-cut]
        text = render(gen, out)
    _atomic_write(FEED_FILE, text)
    return len(out), len(text.encode("utf-8"))
