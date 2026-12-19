"""Qualifying posts enter the feed immediately, with no impression or age gate."""
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "bin"))
from common import jst_iso, load_config  # noqa: E402
from decide import decide_fate, due_for_recount, handle_found_post  # noqa: E402

NOW = datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc)


def post(minutes, impressions, counted_minutes=None, qualified=False, links=None):
    posted = NOW - timedelta(minutes=minutes)
    if counted_minutes is None:
        counted_minutes = minutes
    counted = posted + timedelta(minutes=counted_minutes)
    return {
        "id": "1",
        "qualified": qualified,
        "posted_at": jst_iso(posted),
        "impressions": impressions,
        "_counted_ts": int(counted.timestamp()),
        "text_raw": "本文 https://gofile.io/d/abc",
        "gofile_links": links if links is not None else ["https://gofile.io/d/abc"],
        "name": "",
        "handle": "a",
        "gone": False,
    }


class QualifyRuleTest(unittest.TestCase):
    def setUp(self):
        self.cfg = load_config()

    def test_config_has_no_impression_threshold(self):
        self.assertNotIn("impression_threshold", self.cfg)
        self.assertNotIn("qualify_window_minutes", self.cfg)
        self.assertTrue(self.cfg["require_japanese"])
        self.assertNotIn("lang:ja", self.cfg["search_query"])

    def test_low_impressions_qualify_immediately(self):
        self.assertEqual(decide_fate(post(5, 0), NOW, self.cfg), "feed")
        self.assertEqual(decide_fate(post(30, 12), NOW, self.cfg), "feed")
        self.assertEqual(decide_fate(post(60, 300), NOW, self.cfg), "feed")

    def test_old_posts_qualify(self):
        self.assertEqual(decide_fate(post(60 * 24 * 40, 3), NOW, self.cfg), "feed")

    def test_unqualified_posts_are_not_recounted(self):
        young = post(30, 100)
        self.assertFalse(due_for_recount(young, NOW, self.cfg))
        old = post(300, 100000)
        self.assertFalse(due_for_recount(old, NOW, self.cfg))

    def test_feed_posts_stay_without_another_count(self):
        kept = post(400, 8000, qualified=True)
        self.assertEqual(decide_fate(kept, NOW, self.cfg), "feed")
        self.assertFalse(due_for_recount(kept, NOW, self.cfg))

    def test_dropped_id_can_be_ingested_again(self):
        st = {"pending": {}, "excluded_counts": {"minor": 0, "voyeur": 0, "phrase": 0, "foreign": 0}}
        posts, seen = {}, {"88": "dropped"}
        found = {
            "id": "88",
            "lang": "ja",
            "text": "昔の投稿 https://gofile.io/d/old",
            "created_at": "2024-01-01T00:00:00.000Z",
            "public_metrics": {"impression_count": 4},
            "author_id": "1",
        }
        action = handle_found_post(
            st, posts, seen, found, {"1": {"id": "1", "username": "hist", "name": "履歴"}},
            NOW, self.cfg, set(seen),
        )
        self.assertEqual(action, "feed")
        self.assertIn("88", posts)
        self.assertEqual(posts["88"]["impressions"], 4)
        self.assertEqual(seen["88"], "feed")


if __name__ == "__main__":
    unittest.main()
