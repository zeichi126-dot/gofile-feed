#!/usr/bin/env python3
"""One-off: fill gofile_titles of stored posts from saved X result files.

  bin/backfill_titles.py [DIR ...]      default: /workspace/gofile-feed-results

Never calls X and never opens gofile.io. Titles come only from
entities.urls[].title in the saved responses.
"""
import glob
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import FEED_FILE, Lock, extract_json_values, load_all, load_config, now_utc, read_raw, save_all  # noqa: E402
from decide import collapse_text_duplicates  # noqa: E402
from feed import build_feed  # noqa: E402
from textutil import collect_gofile_titles, merge_titles  # noqa: E402


def saved_posts(dirs):
    by_id = {}
    for d in dirs:
        for path in sorted(glob.glob(os.path.join(d, "*"))):
            if not os.path.isfile(path) or path.endswith(".txt"):
                continue
            try:
                obj, _, _, raw = read_raw(path)
            except OSError:
                continue
            batch = list((obj or {}).get("data") or [])
            # merge_x_payloads drops included quoted posts; read them from the raw text.
            for v in extract_json_values(raw):
                inc = v.get("includes") if isinstance(v, dict) else None
                if isinstance(inc, dict):
                    batch += (inc.get("tweets") or []) + (inc.get("posts") or [])
            for p in batch:
                if isinstance(p, dict) and p.get("id") is not None:
                    by_id.setdefault(str(p["id"]), []).append(p)
    return by_id


def main(dirs):
    cfg = load_config()
    by_id = saved_posts(dirs)
    with Lock():
        st, posts, seen = load_all(cfg)
        filled = 0
        for pid, p in posts.items():
            titles = dict(p.get("gofile_titles") or {})
            before = dict(titles)
            for i in [pid] + [str(x) for x in (p.get("merged_ids") or [])]:
                for raw in by_id.get(i, []):
                    titles = merge_titles(titles, collect_gofile_titles(raw))
            if titles:
                p["gofile_titles"] = titles
            if titles and titles != before:
                filled += 1
        n, _ = build_feed(st, posts, seen, now_utc(), cfg)
        save_all(st, posts, seen)
    feed = json.load(open(FEED_FILE, encoding="utf-8"))
    with_title = sum(1 for p in feed["posts"] if p.get("gofile_titles"))
    print("saved posts scanned: %d ids; stored posts given new titles: %d" % (len(by_id), filled))
    print("feed: %d posts, %d with an OGP title" % (n, with_title))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:] or ["/workspace/gofile-feed-results"]))
