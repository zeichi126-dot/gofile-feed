"""Call planning: since_id, full batches, no recount of posts already in the feed."""
import copy
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "bin"))
from common import jst_iso, load_config  # noqa: E402
from decide import classify_post, due_for_recount, page_hit_seen, plan_batches, still_viable  # noqa: E402
from feed import apply_retention  # noqa: E402
from plan import make_plan, start_run  # noqa: E402

UTC = timezone.utc
NOW = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)


def cfg():
    return copy.deepcopy(load_config())


def state(since="1000"):
    return {
        "version": 1,
        "queries": {"gofile": {
            "query": "url:gofile.io -is:retweet",
            "since_id": since,
            "paging": None,
            "next_search_after": None,
            "last_new": None,
        }},
        "budget": {
            "utc_day": "2026-12-13", "used": 0, "reads_left_today": None,
            "reads_left_minute": None, "observed_at": None, "history": {},
        },
        "run": None,
        "pending": {},
        "excluded_counts": {"minor": 0, "voyeur": 0, "phrase": 0},
        "errors": [],
        "stats": {"runs": []},
    }


def arm(st, c):
    start_run(st, NOW, c)
    return st


class PlanShapeTest(unittest.TestCase):
    def test_since_id_search_is_one_call_not_the_whole_allowance(self):
        st, c = state(), cfg()
        calls, info = make_plan(arm(st, c), {}, NOW, c)
        self.assertEqual(len(calls), 1)
        self.assertGreater(st["run"]["allowance"], 1)
        call = calls[0]
        self.assertEqual(call["tool"], "search_posts_all")
        args = call["arguments"]
        self.assertEqual(args["query"], "url:gofile.io -is:retweet")
        self.assertEqual(args["max_results"], 25)
        self.assertEqual(args["sort_order"], "recency")
        self.assertEqual(args["since_id"], "1000")
        self.assertNotIn("start_time", args)
        self.assertIsInstance(args["post.fields"], list)
        self.assertIn("public_metrics", args["post.fields"])
        self.assertIn("entities", args["post.fields"])
        self.assertIn("author_id", args["expansions"])
        self.assertFalse(info["done"])

    def test_bootstrap_start_time_only_without_any_since_id(self):
        st, c = state(since=None), cfg()
        calls, _info = make_plan(arm(st, c), {}, NOW, c)
        self.assertIn("start_time", calls[0]["arguments"])
        self.assertNotIn("since_id", calls[0]["arguments"])

    def test_full_batches_only_until_the_wait_elapses(self):
        self.assertEqual(len(plan_batches(list(range(25)), 25, 0, 12)), 1)
        self.assertEqual(plan_batches(list(range(24)), 25, 0, 12), [])
        self.assertEqual(len(plan_batches(list(range(24)), 25, 13, 12)), 1)
        self.assertEqual(len(plan_batches(list(range(50)), 25, 0, 12)), 2)
        # 49 ids: one full batch now, 24 held back.
        self.assertEqual([len(b) for b in plan_batches(list(range(49)), 25, 0, 12)], [25])

    def test_pending_under_25_does_not_spend_a_call(self):
        st, c = state(), cfg()
        st["queries"]["gofile"]["next_search_after"] = "2099-01-01T00:00:00+09:00"
        st["pending"] = {str(i): {"first_seen": int(NOW.timestamp()), "tries": 0} for i in range(24)}
        calls, info = make_plan(arm(st, c), {}, NOW, c)
        self.assertEqual(calls, [])
        self.assertTrue(info["done"])
        self.assertEqual(info["reason"], "nothing-due")

    def test_pending_of_25_is_one_get_posts_call(self):
        st, c = state(), cfg()
        st["queries"]["gofile"]["next_search_after"] = "2099-01-01T00:00:00+09:00"
        st["pending"] = {str(100 + i): {"first_seen": int(NOW.timestamp()), "tries": 0} for i in range(25)}
        calls, _info = make_plan(arm(st, c), {}, NOW, c)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["tool"], "get_posts_by_ids")
        ids = calls[0]["arguments"]["ids"]
        self.assertEqual(len(ids), 25)
        self.assertTrue(all(isinstance(i, str) for i in ids))

    def test_old_short_pending_is_sent(self):
        st, c = state(), cfg()
        st["queries"]["gofile"]["next_search_after"] = "2099-01-01T00:00:00+09:00"
        st["pending"] = {"77": {"first_seen": 0, "tries": 0}}
        calls, _info = make_plan(arm(st, c), {}, NOW, c)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["arguments"]["ids"], ["77"])

    def test_qualified_post_is_not_recounted(self):
        st, c = state(), cfg()
        st["queries"]["gofile"]["next_search_after"] = "2099-01-01T00:00:00+09:00"
        posted = NOW - timedelta(hours=30)
        posts = {"5": {
            "id": "5", "qualified": True, "gone": False, "impressions": 8000,
            "posted_at": jst_iso(posted), "_counted_ts": int((NOW - timedelta(days=3)).timestamp()),
        }}
        self.assertFalse(due_for_recount(posts["5"], NOW, c))
        calls, info = make_plan(arm(st, c), posts, NOW, c)
        self.assertEqual(calls, [])
        self.assertTrue(info["done"])

    def test_hopeless_candidate_is_dropped_without_a_call(self):
        st, c = state(), cfg()
        posted = NOW - timedelta(hours=24)
        posts = {"8": {
            "id": "8", "qualified": False, "gone": False, "impressions": 100,
            "posted_at": jst_iso(posted), "text_raw": "普通", "name": "", "handle": "a",
            "_counted_ts": int((NOW - timedelta(hours=30)).timestamp()),
        }}
        seen = {"8": "candidate"}
        self.assertFalse(still_viable(posts["8"], NOW, c))
        apply_retention(st, posts, seen, NOW, c)
        self.assertNotIn("8", posts)
        self.assertEqual(seen["8"], "dropped")
        st["queries"]["gofile"]["next_search_after"] = "2099-01-01T00:00:00+09:00"
        calls, _info = make_plan(arm(st, c), posts, NOW, c)
        self.assertEqual(calls, [])

    def test_viable_candidate_can_be_recounted_in_a_batch(self):
        st, c = state(), cfg()
        st["queries"]["gofile"]["next_search_after"] = "2099-01-01T00:00:00+09:00"
        posted = NOW - timedelta(hours=24)
        # Due by 13h, which is past partial_batch_max_wait_hours, so a short batch is allowed.
        counted = NOW - timedelta(hours=12 + 13)
        posts = {"9": {
            "id": "9", "qualified": False, "gone": False, "impressions": 4000,
            "posted_at": jst_iso(posted), "text_raw": "普通", "name": "", "handle": "a",
            "_counted_ts": int(counted.timestamp()),
        }}
        self.assertTrue(still_viable(posts["9"], NOW, c))
        self.assertTrue(due_for_recount(posts["9"], NOW, c))
        calls, _info = make_plan(arm(st, c), posts, NOW, c)
        self.assertEqual([c["arguments"]["ids"] for c in calls], [["9"]])

    def test_page_of_seen_ids_stops_pagination(self):
        self.assertTrue(page_hit_seen(["30", "10"], {"10"}, "20"))
        self.assertFalse(page_hit_seen(["30", "25"], set(), "20"))
        self.assertTrue(page_hit_seen(["20"], set(), "20"))

    def test_quiet_interval_skips_search(self):
        st, c = state(), cfg()
        st["queries"]["gofile"]["next_search_after"] = jst_iso(NOW + timedelta(hours=2))
        calls, info = make_plan(arm(st, c), {}, NOW, c)
        self.assertEqual(calls, [])
        self.assertTrue(info["done"])

    def test_paging_continues_during_a_quiet_interval(self):
        st, c = state(), cfg()
        st["queries"]["gofile"]["next_search_after"] = jst_iso(NOW + timedelta(hours=2))
        st["queries"]["gofile"]["paging"] = {"next_token": "TOK", "since_id": "1000", "newest_id": "2000"}
        calls, _info = make_plan(arm(st, c), {}, NOW, c)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["arguments"]["next_token"], "TOK")
        self.assertEqual(calls[0]["arguments"]["since_id"], "1000")

    def test_account_reserve_blocks_calls(self):
        st, c = state(), cfg()
        st["budget"]["reads_left_today"] = 150
        st["budget"]["observed_at"] = jst_iso(NOW)
        calls, info = make_plan(arm(st, c), {}, NOW, c)
        self.assertEqual(st["run"]["allowance"], 0)
        self.assertEqual(calls, [])
        self.assertTrue(info["done"])
        self.assertEqual(info["reason"], "budget")

    def test_minute_budget_waits_instead_of_finishing(self):
        st, c = state(), cfg()
        st["budget"]["reads_left_today"] = 900
        st["budget"]["reads_left_minute"] = 0
        st["budget"]["observed_at"] = jst_iso(NOW)
        calls, info = make_plan(arm(st, c), {}, NOW, c)
        self.assertEqual(calls, [])
        self.assertFalse(info["done"])
        self.assertEqual(info["wait_seconds"], 60)

    def test_ready_search_post_does_not_need_a_lookup(self):
        ready = {"id": "1", "text": "a https://t.co/a",
                 "entities": {"urls": [{"url": "https://t.co/a", "expanded_url": "https://gofile.io/d/z"}]},
                 "public_metrics": {"impression_count": 10}}
        self.assertEqual(classify_post(ready, [])[0], "ready")
        missing_entities = {"id": "2", "text": "a https://t.co/a", "public_metrics": {"impression_count": 10}}
        self.assertEqual(classify_post(missing_entities, [])[0], "lookup")
        missing_metrics = {"id": "3", "text": "https://gofile.io/d/z"}
        self.assertEqual(classify_post(missing_metrics, [])[0], "lookup")
        literal = {"id": "4", "text": "https://gofile.io/d/z", "public_metrics": {"impression_count": 9}}
        self.assertEqual(classify_post(literal, [])[0], "ready")
        self.assertEqual(classify_post({"id": "5", "text": "RT @a: https://gofile.io/d/z",
                                        "public_metrics": {"impression_count": 9}}, [])[0], "repost")


if __name__ == "__main__":
    unittest.main()
