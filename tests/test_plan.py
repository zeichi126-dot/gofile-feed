"""Call planning: since_id, full batches, no recount of posts already in the feed."""
import copy
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "bin"))
from common import jst_iso, load_config  # noqa: E402
from decide import classify_post, decide_fate, due_for_recount, handle_found_post, page_hit_seen, plan_batches  # noqa: E402
from feed import apply_retention  # noqa: E402
from plan import make_plan, release_stale_paging, search_floor, start_run  # noqa: E402
from common import snowflake_id_at  # noqa: E402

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

    def test_pending_under_25_does_not_spend_a_lookup(self):
        st, c = state(), cfg()
        st["pending"] = {str(i): {"first_seen": int(NOW.timestamp()), "tries": 0} for i in range(24)}
        calls, info = make_plan(arm(st, c), {}, NOW, c)
        self.assertEqual([call["tool"] for call in calls], ["search_posts_all"])
        self.assertFalse(info["done"])

    def test_pending_of_25_is_one_get_posts_call(self):
        st, c = state(), cfg()
        st["pending"] = {str(100 + i): {"first_seen": int(NOW.timestamp()), "tries": 0} for i in range(25)}
        calls, _info = make_plan(arm(st, c), {}, NOW, c)
        lookups = [call for call in calls if call["tool"] == "get_posts_by_ids"]
        self.assertEqual(len(lookups), 1)
        ids = lookups[0]["arguments"]["ids"]
        self.assertEqual(len(ids), 25)
        self.assertTrue(all(isinstance(i, str) for i in ids))
        self.assertEqual(calls[0]["tool"], "search_posts_all")

    def test_old_short_pending_is_sent(self):
        st, c = state(), cfg()
        st["pending"] = {"77": {"first_seen": 0, "tries": 0}}
        calls, _info = make_plan(arm(st, c), {}, NOW, c)
        lookups = [call for call in calls if call["tool"] == "get_posts_by_ids"]
        self.assertEqual([call["arguments"]["ids"] for call in lookups], [["77"]])
        self.assertEqual(calls[0]["tool"], "search_posts_all")

    def test_qualified_post_is_not_recounted(self):
        st, c = state(), cfg()
        posted = NOW - timedelta(hours=30)
        posts = {"5": {
            "id": "5", "qualified": True, "gone": False, "impressions": 8000,
            "posted_at": jst_iso(posted), "_counted_ts": int((NOW - timedelta(days=3)).timestamp()),
        }}
        self.assertFalse(due_for_recount(posts["5"], NOW, c))
        calls, info = make_plan(arm(st, c), posts, NOW, c)
        self.assertEqual([call["tool"] for call in calls], ["search_posts_all"])
        self.assertFalse(info["done"])

    def test_hopeless_candidate_is_dropped_without_a_call(self):
        st, c = state(), cfg()
        posted = NOW - timedelta(hours=24)
        posts = {"8": {
            "id": "8", "qualified": False, "gone": False, "impressions": 100,
            "posted_at": jst_iso(posted), "text_raw": "普通", "name": "", "handle": "a",
            "_counted_ts": int((NOW - timedelta(hours=30)).timestamp()),
        }}
        seen = {"8": "candidate"}
        self.assertEqual(decide_fate(posts["8"], NOW, c), "drop")
        apply_retention(st, posts, seen, NOW, c)
        self.assertNotIn("8", posts)
        self.assertEqual(seen["8"], "dropped")
        calls, _info = make_plan(arm(st, c), posts, NOW, c)
        self.assertEqual([call["tool"] for call in calls], ["search_posts_all"])

    def test_hourly_allowance_is_the_run_cap_not_a_slice_of_the_day(self):
        st, c = state(), cfg()
        st["budget"]["reads_left_today"] = 900
        st["budget"]["observed_at"] = jst_iso(NOW)
        arm(st, c)
        self.assertEqual(st["run"]["allowance"], c["budget"]["max_calls_per_run"])
        self.assertGreaterEqual(c["budget"]["daily_calls"], 300)
        self.assertEqual(c["budget"]["account_reserve"], 200)

    def test_sweep_continues_past_four_pages_while_young(self):
        st, c = state(), cfg()
        st["queries"]["gofile"]["paging"] = {"next_token": "TOK", "since_id": "1000", "newest_id": "2000"}
        arm(st, c)
        st["run"]["forward_done"] = True
        st["run"]["pages"] = 4
        calls, _info = make_plan(st, {}, NOW, c)
        self.assertEqual(calls[0]["arguments"]["next_token"], "TOK")

    def test_due_rechecks_pack_into_batches_of_25(self):
        st, c = state(), cfg()
        posts = {}
        for i in range(40):
            posted = NOW - timedelta(minutes=70)
            counted = posted + timedelta(minutes=20)
            pid = str(1000 + i)
            posts[pid] = {
                "id": pid, "qualified": False, "gone": False, "impressions": 10,
                "posted_at": jst_iso(posted), "text_raw": "本文" + pid, "name": "", "handle": "a",
                "_counted_ts": int(counted.timestamp()), "_rechecks": 0,
            }
        calls, _info = make_plan(arm(st, c), posts, NOW, c)
        lookups = [call for call in calls if call["tool"] == "get_posts_by_ids"]
        self.assertEqual(calls[0]["tool"], "search_posts_all")
        self.assertEqual([len(call["arguments"]["ids"]) for call in lookups], [25, 15])

    def test_one_recheck_is_sent_as_a_short_batch(self):
        st, c = state(), cfg()
        posted = NOW - timedelta(minutes=70)
        counted = posted + timedelta(minutes=20)
        posts = {"9": {
            "id": "9", "qualified": False, "gone": False, "impressions": 100,
            "posted_at": jst_iso(posted), "text_raw": "普通", "name": "", "handle": "a",
            "_counted_ts": int(counted.timestamp()), "_rechecks": 0,
        }}
        self.assertEqual(decide_fate(posts["9"], NOW, c), "recheck")
        self.assertTrue(due_for_recount(posts["9"], NOW, c))
        calls, _info = make_plan(arm(st, c), posts, NOW, c)
        lookups = [call for call in calls if call["tool"] == "get_posts_by_ids"]
        self.assertEqual(calls[0]["tool"], "search_posts_all")
        self.assertEqual([call["arguments"]["ids"] for call in lookups], [["9"]])

    def test_stale_paging_moves_since_id_forward(self):
        st, c = state("2130905132120612915"), cfg()
        # Newest id from the real stuck cursor (19:16 JST). Three hours later it is past the window.
        later = NOW + timedelta(hours=3)
        st["queries"]["gofile"]["paging"] = {
            "next_token": "OLD",
            "since_id": "2130905132120612915",
            "newest_id": "2132057143398551762",
        }
        self.assertTrue(release_stale_paging(st, later, c))
        self.assertIsNone(st["queries"]["gofile"]["paging"])
        self.assertEqual(st["queries"]["gofile"]["since_id"], "2132057143398551762")
        calls, _info = make_plan(arm(st, c), {}, later, c)
        self.assertNotIn("next_token", calls[0]["arguments"])
        self.assertEqual(calls[0]["arguments"]["since_id"], "2132057143398551762")

    def test_page_of_seen_ids_stops_pagination(self):
        self.assertTrue(page_hit_seen(["30", "10"], {"10"}, "20"))
        self.assertFalse(page_hit_seen(["30", "25"], set(), "20"))
        self.assertTrue(page_hit_seen(["20"], set(), "20"))

    def test_search_floor_lags_behind_a_fresh_watermark(self):
        st, c = state(), cfg()
        fresh = str(snowflake_id_at(NOW - timedelta(minutes=10)))
        st["queries"]["gofile"]["since_id"] = fresh
        floor = search_floor(st["queries"]["gofile"], NOW, c)
        self.assertEqual(int(floor), snowflake_id_at(NOW - timedelta(hours=c["index_lag_hours"])))
        calls, _info = make_plan(arm(st, c), {}, NOW, c)
        self.assertEqual(calls[0]["arguments"]["since_id"], floor)
        self.assertNotEqual(calls[0]["arguments"]["since_id"], fresh)

    def test_a_future_quiet_stamp_still_searches(self):
        st, c = state(), cfg()
        st["queries"]["gofile"]["next_search_after"] = jst_iso(NOW + timedelta(hours=2))
        st["queries"]["gofile"]["last_new"] = 0
        calls, info = make_plan(arm(st, c), {}, NOW, c)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["tool"], "search_posts_all")
        self.assertEqual(calls[0]["arguments"]["since_id"], "1000")
        self.assertNotIn("next_token", calls[0]["arguments"])
        self.assertFalse(info["done"])

    def test_paging_continues_during_a_quiet_interval(self):
        st, c = state(), cfg()
        st["queries"]["gofile"]["next_search_after"] = jst_iso(NOW + timedelta(hours=2))
        st["queries"]["gofile"]["paging"] = {"next_token": "TOK", "since_id": "1000", "newest_id": "2000"}
        arm(st, c)
        st["run"]["forward_done"] = True
        calls, _info = make_plan(st, {}, NOW, c)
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
        ready = {"id": "1", "lang": "ja", "text": "動画 https://t.co/a",
                 "entities": {"urls": [{"url": "https://t.co/a", "expanded_url": "https://gofile.io/d/z"}]},
                 "public_metrics": {"impression_count": 10}}
        self.assertEqual(classify_post(ready, [])[0], "ready")
        missing_entities = {"id": "2", "lang": "ja", "text": "動画 https://t.co/a", "public_metrics": {"impression_count": 10}}
        self.assertEqual(classify_post(missing_entities, [])[0], "no-gofile")
        word = {"id": "2b", "lang": "ja", "text": "gofileってみんな知ってる？", "public_metrics": {"impression_count": 10}}
        self.assertEqual(classify_post(word, [])[0], "no-gofile")
        written = {"id": "2b2", "lang": "ja", "text": "こちら gofile.io/d/abc", "public_metrics": {"impression_count": 10}}
        self.assertEqual(classify_post(written, [])[0], "ready")
        note = {"id": "2c", "lang": "ja", "text": "長い方", "note_tweet": {"text": "こちら https://gofile.io/d/note"},
                "public_metrics": {"impression_count": 10}}
        self.assertEqual(classify_post(note, [])[0], "ready")
        quoted = {"id": "2d", "lang": "ja", "text": "見て",
                  "quoted_status": {"text": "https://gofile.io/d/abc"},
                  "public_metrics": {"impression_count": 10}}
        self.assertEqual(classify_post(quoted, [])[0], "ready")
        missing_metrics = {"id": "3", "lang": "ja", "text": "動画 https://gofile.io/d/z"}
        self.assertEqual(classify_post(missing_metrics, [])[0], "lookup")
        literal = {"id": "4", "lang": "ja", "text": "動画 https://gofile.io/d/z", "public_metrics": {"impression_count": 9}}
        self.assertEqual(classify_post(literal, [])[0], "ready")
        self.assertEqual(classify_post({"id": "5", "lang": "ja", "text": "RT @a: https://gofile.io/d/z",
                                        "public_metrics": {"impression_count": 9}}, [])[0], "repost")

    def test_recent_no_gofile_can_be_reopened(self):
        st, c = state(), cfg()
        posts, seen = {}, {"77": "no-gofile"}
        post = {
            "id": "77", "lang": "ja", "text": "新しい gofile.io/d/reopen",
            "created_at": NOW.strftime("%Y-%m-%dT%H:%M:%S.000Z"),
            "public_metrics": {"impression_count": 400},
            "author_id": "1",
        }
        self.assertEqual(handle_found_post(st, posts, seen, post, {"1": {"id": "1", "username": "a", "name": "名"}}, NOW, c, set(seen)), "feed")
        self.assertIn("77", posts)


if __name__ == "__main__":
    unittest.main()
