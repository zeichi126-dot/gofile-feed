"""Same body text collapses to the post with more impressions."""
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "bin"))
from common import jst_iso, load_config  # noqa: E402
from decide import accept_ready, collapse_text_duplicates  # noqa: E402
from textutil import normalize_text  # noqa: E402

NOW = datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc)


def rec(pid, impressions, text, handle="someone"):
    posted = NOW - timedelta(minutes=20)
    return {
        "id": pid,
        "handle": handle,
        "name": handle,
        "user_id": "1",
        "posted_at": jst_iso(posted),
        "lang": "ja",
        "impressions": impressions,
        "likes": 1,
        "reposts": 0,
        "replies": 0,
        "quotes": 0,
        "bookmarks": 0,
        "counted_at": jst_iso(NOW),
        "_counted_ts": int(NOW.timestamp()),
        "gofile_links": ["https://gofile.io/d/" + pid],
        "text_raw": text,
        "gone": False,
        "url": "https://x.com/%s/status/%s" % (handle, pid),
    }


class NormalizeTest(unittest.TestCase):
    def test_links_hashtags_and_whitespace_do_not_count(self):
        a = normalize_text("配布\n\nhttps://gofile.io/d/abc\n\n#gofile")
        b = normalize_text("  配布   #別タグ  ")
        c = normalize_text("#gofile")
        d = normalize_text("https://gofile.io/d/zzz\n\n＃gofile")
        self.assertEqual(a, "配布")
        self.assertEqual(b, "配布")
        self.assertEqual(c, "")
        self.assertEqual(d, "")
        self.assertNotEqual(normalize_text("配布！"), "配布")


class MergeTest(unittest.TestCase):
    def setUp(self):
        self.cfg = load_config()
        self.st = {"pending": {}, "excluded_counts": {"minor": 0, "voyeur": 0, "phrase": 0}}
        self.posts = {}
        self.seen = {}

    def test_lower_impression_duplicate_is_merged(self):
        accept_ready(self.st, self.posts, self.seen, rec("10", 8000, "配布 https://gofile.io/d/a"), NOW, self.cfg)
        status = accept_ready(self.st, self.posts, self.seen, rec("11", 3000, "配布\n\n#tag", "other"), NOW, self.cfg)
        self.assertEqual(status, "merged")
        self.assertEqual(list(self.posts), ["10"])
        self.assertEqual(self.posts["10"]["merged_ids"], ["11"])
        self.assertEqual(self.posts["10"]["text"], "配布\n\n#gofile")
        self.assertEqual(self.seen["11"], "merged")
        self.assertEqual(self.seen["10"], "feed")

    def test_higher_impression_duplicate_becomes_the_representative(self):
        accept_ready(self.st, self.posts, self.seen, rec("10", 3000, "配布"), NOW, self.cfg)
        accept_ready(self.st, self.posts, self.seen, rec("11", 9000, "配布 https://gofile.io/d/b", "winner"), NOW, self.cfg)
        self.assertEqual(list(self.posts), ["11"])
        self.assertEqual(self.posts["11"]["impressions"], 9000)
        self.assertEqual(self.posts["11"]["handle"], "winner")
        self.assertIn("10", self.posts["11"]["merged_ids"])
        self.assertEqual(self.seen["10"], "merged")

    def test_collapse_keeps_one_per_body(self):
        rows = {}
        seen = {}
        for pid, imp, body in (
            ("1", 1000, "配布"),
            ("2", 9000, "配布\nhttps://gofile.io/d/x"),
            ("3", 2000, "#gofile"),
            ("4", 8000, "https://gofile.io/d/y\n\n＃GOFILE"),
            ("5", 5000, "別の話"),
        ):
            row = rec(pid, imp, body)
            row["qualified"] = True
            row["text"] = body
            rows[pid] = row
            seen[pid] = "feed"
        collapse_text_duplicates(rows, seen)
        self.assertEqual(set(rows), {"2", "4", "5"})
        self.assertEqual(set(rows["2"]["merged_ids"]), {"1"})
        self.assertEqual(set(rows["4"]["merged_ids"]), {"3"})
        self.assertNotIn("merged_ids", rows["5"])


if __name__ == "__main__":
    unittest.main()
