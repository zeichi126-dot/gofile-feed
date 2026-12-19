"""Account-history crawl packing, priority, and resume state."""
import copy
import os
import sys
import unittest
from datetime import datetime, timezone

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "bin"))
from accounts import (account_query, crawl_backlog, enqueue_from_posts, pack_handles,  # noqa: E402
                      pending_handles, query_max_chars, start_next_batch)
from common import load_config  # noqa: E402
from plan import make_plan, start_run  # noqa: E402

NOW = datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc)


def cfg():
    return copy.deepcopy(load_config())


def state():
    return {
        "version": 1,
        "queries": {"gofile": {
            "query": '(url:gofile.io OR "gofile.io/d") -is:retweet',
            "since_id": "1000",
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
        "accounts": {"handles": {}, "active": None},
        "excluded_counts": {"minor": 0, "voyeur": 0, "phrase": 0, "foreign": 0},
        "errors": [],
        "stats": {"runs": []},
    }


class AccountQueryTest(unittest.TestCase):
    def test_query_uses_from_and_gofile_clause(self):
        q = account_query(["alpha", "beta_1"])
        self.assertEqual(
            q,
            '(from:alpha OR from:beta_1) (url:gofile.io OR "gofile.io/d") -is:retweet',
        )
        self.assertNotIn("lang:ja", q)
        self.assertLessEqual(len(q), 1024)

    def test_pack_stays_within_full_archive_limit(self):
        handles = ["user%02dxxxxx" % i for i in range(80)]
        batches = pack_handles(handles, 1024)
        self.assertGreater(len(batches), 1)
        packed = [h for batch in batches for h in batch]
        self.assertEqual(packed, handles)
        for batch in batches:
            self.assertLessEqual(len(account_query(batch)), 1024)
        self.assertEqual(query_max_chars(cfg()), 1024)

    def test_prolific_handles_are_first(self):
        st = state()
        posts = {
            "1": {"handle": "few", "qualified": True},
            "2": {"handle": "many", "qualified": True},
            "3": {"handle": "many", "qualified": True},
            "4": {"handle": "many", "qualified": True},
        }
        enqueue_from_posts(st, posts)
        self.assertEqual(pending_handles(st)[0], "many")
        active = start_next_batch(st, cfg())
        self.assertEqual(active["handles"][0], "many")
        self.assertIn("from:many", active["query"])
        self.assertEqual(active["start_time"], "2006-03-21T00:00:00Z")


class AccountPlanTest(unittest.TestCase):
    def test_hourly_search_comes_before_history(self):
        st, c = state(), cfg()
        posts = {"1": {"handle": "clipuser", "qualified": True, "gofile_links": ["https://gofile.io/d/x"]}}
        start_run(st, NOW, c)
        calls, info = make_plan(st, posts, NOW, c)
        self.assertEqual(calls[0]["arguments"]["query"], c["search_query"])
        self.assertIn("since_id", calls[0]["arguments"])
        self.assertFalse(info["done"])
        self.assertEqual(len(calls), 1)

    def test_history_runs_after_hourly_search(self):
        st, c = state(), cfg()
        posts = {"1": {"handle": "clipuser", "qualified": True, "gofile_links": ["https://gofile.io/d/x"]}}
        start_run(st, NOW, c)
        st["run"]["forward_done"] = True
        calls, _info = make_plan(st, posts, NOW, c)
        self.assertEqual(len(calls), 1)
        args = calls[0]["arguments"]
        self.assertEqual(calls[0]["tool"], "search_posts_all")
        self.assertIn("from:clipuser", args["query"])
        self.assertIn('url:gofile.io', args["query"])
        self.assertNotIn("since_id", args)
        self.assertEqual(args["start_time"], "2006-03-21T00:00:00Z")
        self.assertEqual(args["max_results"], 25)
        self.assertNotIn("lang:ja", args["query"])

    def test_in_progress_token_is_resumed(self):
        st, c = state(), cfg()
        posts = {"1": {"handle": "clipuser", "qualified": True}}
        enqueue_from_posts(st, posts)
        start_next_batch(st, c)
        st["accounts"]["active"]["next_token"] = "PAGE2"
        start_run(st, NOW, c)
        st["run"]["forward_done"] = True
        calls, _info = make_plan(st, posts, NOW, c)
        self.assertEqual(calls[0]["arguments"]["next_token"], "PAGE2")
        pending, done = crawl_backlog(st)
        self.assertEqual(pending, 1)
        self.assertEqual(done, 0)

    def test_done_handle_is_not_crawled_again(self):
        st, c = state(), cfg()
        posts = {"1": {"handle": "clipuser", "qualified": True}}
        st["accounts"]["handles"]["clipuser"] = {"status": "done", "feed_posts": 1, "pages": 1}
        start_run(st, NOW, c)
        st["run"]["forward_done"] = True
        calls, info = make_plan(st, posts, NOW, c)
        self.assertEqual(calls, [])
        self.assertTrue(info["done"])


if __name__ == "__main__":
    unittest.main()
