"""The same post id is stored at most once, and seed ids are never emitted."""
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "bin"))
from common import jst_iso, load_config  # noqa: E402
from decide import accept_ready, handle_found_post  # noqa: E402

NOW = datetime(2026, 12, 13, 9, 0, tzinfo=timezone.utc)


def rec(pid, impressions, text="本文です"):
    return {
        "id": pid,
        "handle": "someone",
        "name": "Some",
        "user_id": "1",
        "posted_at": "2026-12-13T17:00:00+09:00",
        "lang": "ja",
        "impressions": impressions,
        "likes": 1,
        "reposts": 0,
        "replies": 0,
        "quotes": 0,
        "bookmarks": 0,
        "counted_at": "2026-12-13T18:00:00+09:00",
        "_counted_ts": int(NOW.timestamp()),
        "gofile_links": ["https://gofile.io/d/abc"],
        "text_raw": text,
        "gone": False,
        "url": "https://x.com/someone/status/" + pid,
    }


class DedupeTest(unittest.TestCase):
    def setUp(self):
        self.cfg = load_config()
        self.st = {"pending": {}, "excluded_counts": {"minor": 0, "voyeur": 0, "phrase": 0}}
        self.posts = {}
        self.seen = {}

    def test_same_id_updates_in_place(self):
        self.assertEqual(accept_ready(self.st, self.posts, self.seen, rec("10", 8000), NOW, self.cfg), "feed")
        again = rec("10", 9000)
        self.assertEqual(accept_ready(self.st, self.posts, self.seen, again, NOW, self.cfg), "feed")
        self.assertEqual(list(self.posts), ["10"])
        self.assertEqual(self.posts["10"]["impressions"], 9000)

    def test_two_ids_both_kept(self):
        accept_ready(self.st, self.posts, self.seen, rec("10", 8000, "ひとつめ"), NOW, self.cfg)
        accept_ready(self.st, self.posts, self.seen, rec("11", 7000, "ふたつめ"), NOW, self.cfg)
        self.assertEqual(set(self.posts), {"10", "11"})

    def test_seed_is_not_emitted(self):
        self.seen["2128955080972083621"] = "seed"
        post = {
            "id": "2128955080972083621",
            "text": "新しい本文 https://gofile.io/d/zzz",
            "author_id": "7",
            "created_at": "2026-12-13T08:00:00.000Z",
            "public_metrics": {"impression_count": 99999, "like_count": 1},
        }
        action = handle_found_post(self.st, self.posts, self.seen, post, {}, NOW, self.cfg, set(self.seen))
        self.assertEqual(action, "seen")
        self.assertEqual(self.posts, {})
        self.assertEqual(self.seen["2128955080972083621"], "seed")

    def test_excluded_body_is_not_stored_and_count_does_not_double(self):
        post = {
            "id": "55",
            "text": "ロリ動画 https://gofile.io/d/nope",
            "created_at": "2026-12-13T08:00:00.000Z",
            "public_metrics": {"impression_count": 20000},
        }
        self.assertEqual(handle_found_post(self.st, self.posts, self.seen, post, {}, NOW, self.cfg, set()), "excluded")
        self.assertEqual(self.posts, {})
        self.assertEqual(self.st["excluded_counts"]["minor"], 1)
        self.assertTrue(self.seen["55"].startswith("excluded:"))
        # Second sighting is deduped. The counter stays at 1 and the text is still absent.
        self.assertEqual(handle_found_post(self.st, self.posts, self.seen, post, {}, NOW, self.cfg, set(self.seen)), "seen")
        self.assertEqual(self.st["excluded_counts"]["minor"], 1)
        self.assertEqual(self.posts, {})

    def test_over_500_within_the_hour_is_in_the_feed(self):
        young = NOW - timedelta(minutes=30)
        low = rec("12", 400)
        low["posted_at"] = jst_iso(young)
        low["_counted_ts"] = int(NOW.timestamp())
        high = rec("13", 501, "別の本文")
        high["posted_at"] = jst_iso(young)
        high["_counted_ts"] = int(NOW.timestamp())
        self.assertEqual(accept_ready(self.st, self.posts, self.seen, low, NOW, self.cfg), "recheck")
        self.assertEqual(accept_ready(self.st, self.posts, self.seen, high, NOW, self.cfg), "feed")
        self.assertFalse(self.posts["12"]["qualified"])
        self.assertTrue(self.posts["13"]["qualified"])


if __name__ == "__main__":
    unittest.main()
