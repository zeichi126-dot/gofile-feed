"""The 1-hour / 300-impression rule. Under-threshold posts are rechecked until the late window."""
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "bin"))
from common import jst_iso, load_config  # noqa: E402
from decide import decide_fate, due_for_recount  # noqa: E402

NOW = datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc)


def post(minutes, impressions, counted_minutes=None, rechecks=0, qualified=False):
    posted = NOW - timedelta(minutes=minutes)
    # Default: the stored count was taken at `now`, when the post was `minutes` old.
    if counted_minutes is None:
        counted_minutes = minutes
    counted = posted + timedelta(minutes=counted_minutes)
    return {
        "id": "1",
        "qualified": qualified,
        "posted_at": jst_iso(posted),
        "impressions": impressions,
        "_counted_ts": int(counted.timestamp()),
        "_rechecks": rechecks,
        "text_raw": "本文",
        "name": "",
        "handle": "a",
        "gone": False,
    }


class QualifyRuleTest(unittest.TestCase):
    def setUp(self):
        self.cfg = load_config()

    def test_over_300_inside_the_grace_qualifies(self):
        self.assertEqual(self.cfg["impression_threshold"], 300)
        self.assertEqual(decide_fate(post(30, 301), NOW, self.cfg), "feed")
        self.assertEqual(decide_fate(post(75, 301), NOW, self.cfg), "feed")
        # Exactly 300 is not over the threshold, and the post is still inside the window.
        self.assertEqual(decide_fate(post(60, 300, counted_minutes=60), NOW, self.cfg), "recheck")
        self.assertNotEqual(decide_fate(post(60, 300, counted_minutes=60), NOW, self.cfg), "feed")

    def test_early_low_count_waits_for_one_recheck(self):
        early = post(30, 100, counted_minutes=30)
        self.assertEqual(decide_fate(early, NOW, self.cfg), "recheck")
        self.assertFalse(due_for_recount(early, NOW, self.cfg))
        due = post(70, 100, counted_minutes=20)
        self.assertEqual(decide_fate(due, NOW, self.cfg), "recheck")
        self.assertTrue(due_for_recount(due, NOW, self.cfg))

    def test_a_reading_at_300_is_rechecked_while_young(self):
        seen = post(70, 300, counted_minutes=70)
        self.assertEqual(decide_fate(seen, NOW, self.cfg), "recheck")
        # The count was just taken, so this run does not fetch it again.
        self.assertFalse(due_for_recount(seen, NOW, self.cfg))
        stale = post(70, 300, counted_minutes=20)
        self.assertTrue(due_for_recount(stale, NOW, self.cfg))

    def test_late_first_look_uses_the_hourly_rate(self):
        # 150 minutes, 800 impressions: 800 / 2.5 >= 300. 400 / 2.5 is under 300,
        # and the post is still inside the late window, so it is rechecked.
        self.assertEqual(decide_fate(post(150, 800), NOW, self.cfg), "feed")
        self.assertEqual(decide_fate(post(150, 400), NOW, self.cfg), "recheck")

    def test_two_hour_window(self):
        self.assertEqual(self.cfg["qualify_window_minutes"], 120)
        self.assertEqual(decide_fate(post(110, 301), NOW, self.cfg), "feed")

    def test_older_than_the_late_window_is_never_rechecked(self):
        self.assertGreaterEqual(self.cfg["qualify_late_hours"], 3)
        old = post(300, 100000)
        self.assertEqual(decide_fate(old, NOW, self.cfg), "drop")
        self.assertFalse(due_for_recount(old, NOW, self.cfg))

    def test_feed_posts_stay_without_another_count(self):
        kept = post(400, 8000, qualified=True)
        self.assertEqual(decide_fate(kept, NOW, self.cfg), "feed")
        self.assertFalse(due_for_recount(kept, NOW, self.cfg))


if __name__ == "__main__":
    unittest.main()
