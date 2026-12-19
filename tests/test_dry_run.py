"""Dry run: fixture result files in, a valid feed out. No live X calls."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SEARCH = os.path.join(ROOT, "tests", "fixtures", "search_page.txt")
HYDRATE = os.path.join(ROOT, "tests", "fixtures", "hydrate_page.txt")
PY = sys.executable


def freshen(src, dest):
    """Move fixture timestamps to 30 minutes ago so the 1-hour rule still applies."""
    created = datetime.now(timezone.utc) - timedelta(minutes=30)
    stamp = created.strftime("%Y-%m-%dT%H:%M:%S.000Z")
    with open(src, encoding="utf-8") as f:
        text = f.read().replace("2026-12-13T08:00:00.000Z", stamp)
    with open(dest, "w", encoding="utf-8") as f:
        f.write(text)
    return created.astimezone(timezone(timedelta(hours=9))).strftime("%Y-%m-%dT%H:%M:%S+09:00")


def run(root, args):
    env = os.environ.copy()
    env["GOFILE_FEED_ROOT"] = root
    env["PYTHONIOENCODING"] = "utf-8"
    return subprocess.run([PY] + args, cwd=ROOT, env=env, capture_output=True, text=True)


class DryRunTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gofile-feed-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        shutil.copy(os.path.join(ROOT, "config.json"), os.path.join(self.tmp, "config.json"))
        os.makedirs(os.path.join(self.tmp, "state"))
        os.makedirs(os.path.join(self.tmp, "data"))
        state = {
            "version": 1,
            "queries": {"gofile": {
                "query": "url:gofile.io -is:retweet",
                "since_id": "2128955080972083621",
                "paging": None,
                "next_search_after": None,
                "last_new": None,
            }},
            "budget": {"utc_day": None, "used": 0, "reads_left_today": None, "reads_left_minute": None,
                       "observed_at": None, "history": {}},
            "run": None,
            "pending": {},
            "excluded_counts": {"minor": 0, "voyeur": 0, "phrase": 0},
            "errors": [],
            "stats": {"runs": []},
        }
        with open(os.path.join(self.tmp, "state", "state.json"), "w", encoding="utf-8") as f:
            json.dump(state, f)
        with open(os.path.join(self.tmp, "state", "seen.json"), "w", encoding="utf-8") as f:
            json.dump({"2128955080972083621": "seed"}, f)
        with open(os.path.join(self.tmp, "state", "posts.json"), "w", encoding="utf-8") as f:
            f.write("{}\n")

    def test_search_fixture_builds_a_valid_feed_in_one_call(self):
        planned = run(self.tmp, ["bin/plan.py", "--new-run"])
        self.assertEqual(planned.returncode, 0, planned.stderr)
        plan = json.loads(planned.stdout.strip().splitlines()[-1])
        self.assertEqual(len(plan["calls"]), 1)
        self.assertEqual(plan["calls"][0]["tool"], "search_posts_all")
        self.assertNotIn("start_time", plan["calls"][0]["arguments"])
        self.assertEqual(plan["calls"][0]["arguments"]["since_id"], "2128955080972083621")
        with open(os.path.join(self.tmp, "config.json"), encoding="utf-8") as f:
            self.assertEqual(plan["calls"][0]["arguments"]["query"], json.load(f)["search_query"])
        self.assertIn("calls this run: 0", planned.stderr)

        cid = plan["calls"][0]["call_id"]
        fresh = os.path.join(self.tmp, "search.txt")
        posted = freshen(SEARCH, fresh)
        ingested = run(self.tmp, ["bin/ingest.py", "%s=%s" % (cid, fresh)])
        self.assertEqual(ingested.returncode, 0, ingested.stderr)
        self.assertIn("calls this run: 1", ingested.stderr)
        nxt = json.loads(ingested.stdout.strip().splitlines()[-1])
        # The page included an already-seen id and a next_token. Do not follow it.
        # After the hourly search, discovered accounts are crawled.
        self.assertFalse(nxt["done"], nxt)
        self.assertEqual(len(nxt["calls"]), 1)
        crawl = nxt["calls"][0]
        self.assertEqual(crawl["tool"], "search_posts_all")
        self.assertIn("from:clipuser", crawl["arguments"]["query"])
        self.assertIn("gofile.io", crawl["arguments"]["query"])
        self.assertNotIn("since_id", crawl["arguments"])
        self.assertEqual(crawl["arguments"]["start_time"], "2006-03-21T00:00:00Z")
        self.assertEqual(nxt["calls_this_run"], 1)
        empty = os.path.join(self.tmp, "crawl.txt")
        with open(empty, "w", encoding="utf-8") as f:
            f.write('{"data":[],"meta":{"result_count":0}}\n')
            f.write("X reads left for this user: 27 of 30 this minute, 899 of 1000 today\n")
        crawled = run(self.tmp, ["bin/ingest.py", "%s=%s" % (crawl["call_id"], empty)])
        self.assertEqual(crawled.returncode, 0, crawled.stderr)
        done = json.loads(crawled.stdout.strip().splitlines()[-1])
        self.assertTrue(done["done"], done)
        self.assertEqual(done["calls"], [])

        with open(os.path.join(self.tmp, "state", "state.json"), encoding="utf-8") as f:
            st = json.load(f)
        self.assertIsNone(st["queries"]["gofile"]["paging"])
        # A t.co with no gofile mention is not worth a lookup.
        self.assertNotIn("2129000000000000103", st["pending"])
        with open(os.path.join(self.tmp, "state", "seen.json"), encoding="utf-8") as f:
            seen = json.load(f)
        self.assertEqual(seen["2129000000000000103"], "no-gofile")
        self.assertGreaterEqual(st["excluded_counts"]["minor"], 1)
        self.assertEqual(st["budget"]["reads_left_today"], 899)
        self.assertEqual(st["accounts"]["handles"]["clipuser"]["status"], "done")
        self.assertIsNone(st["accounts"]["active"])

        with open(os.path.join(self.tmp, "data", "gofile-feed.json"), encoding="utf-8") as f:
            feed = json.load(f)
        ids = [p["id"] for p in feed["posts"]]
        self.assertEqual(ids, [
            "2129000000000000107", "2129000000000000105",
            "2129000000000000102", "2129000000000000101",
        ])
        by_id = {p["id"]: p for p in feed["posts"]}
        post = by_id["2129000000000000101"]
        self.assertEqual(post["text"], "見て\n\n終わり\n\n#gofile")
        self.assertIn("https://gofile.io/d/Ab12Cd", post["text_raw"])
        self.assertNotIn("t.co", post["text_raw"])
        self.assertEqual(post["gofile_links"], ["https://gofile.io/d/Ab12Cd"])
        self.assertEqual(post["impressions"], 8000)
        self.assertEqual(post["handle"], "clipuser")
        self.assertEqual(post["url"], "https://x.com/clipuser/status/2129000000000000101")
        self.assertEqual(post["posted_at"], posted)
        self.assertFalse(post["gone"])
        self.assertEqual(by_id["2129000000000000107"]["text"], "直リンク\n\n#gofile")
        for banned in ("2128955080972083621", "2129000000000000104", "2129000000000000106",
                       "2129000000000000103"):
            self.assertNotIn(banned, ids)
        blob = json.dumps(feed, ensure_ascii=False)
        self.assertNotIn("ロリ", blob)

        checked = run(self.tmp, ["bin/validate.py"])
        self.assertEqual(checked.returncode, 0, checked.stdout + checked.stderr)
        self.assertIn("feed OK", checked.stdout)

    def test_hydrate_fixture_adds_the_post_when_a_short_batch_is_due(self):
        # A search is always planned. The waiting id is old enough for a short batch.
        with open(os.path.join(self.tmp, "state", "state.json"), encoding="utf-8") as f:
            st = json.load(f)
        st["pending"] = {"2129000000000000201": {"first_seen": 0, "tries": 0}}
        with open(os.path.join(self.tmp, "state", "state.json"), "w", encoding="utf-8") as f:
            json.dump(st, f)
        planned = run(self.tmp, ["bin/plan.py", "--new-run"])
        self.assertEqual(planned.returncode, 0, planned.stderr)
        plan = json.loads(planned.stdout.strip().splitlines()[-1])
        self.assertEqual(plan["calls"][0]["tool"], "search_posts_all")
        lookups = [c for c in plan["calls"] if c["tool"] == "get_posts_by_ids"]
        self.assertEqual(len(lookups), 1)
        self.assertEqual(lookups[0]["arguments"]["ids"], ["2129000000000000201"])
        cid = lookups[0]["call_id"]
        fresh = os.path.join(self.tmp, "hydrate.txt")
        freshen(HYDRATE, fresh)
        ingested = run(self.tmp, ["bin/ingest.py", "%s=%s" % (cid, fresh)])
        self.assertEqual(ingested.returncode, 0, ingested.stderr)
        self.assertIn("calls this run: 1", ingested.stderr)
        nxt = json.loads(ingested.stdout.strip().splitlines()[-1])
        # The search call from this plan was not ingested, so the hourly search is still due.
        self.assertFalse(nxt["done"], nxt)
        self.assertEqual(nxt["calls"][0]["tool"], "search_posts_all")
        self.assertIn("since_id", nxt["calls"][0]["arguments"])
        with open(os.path.join(self.tmp, "data", "gofile-feed.json"), encoding="utf-8") as f:
            feed = json.load(f)
        self.assertEqual([p["id"] for p in feed["posts"]], ["2129000000000000201"])
        self.assertEqual(feed["posts"][0]["gofile_links"], ["https://gofile.io/d/Hydrated"])
        self.assertEqual(feed["posts"][0]["impressions"], 6000)
        self.assertTrue(feed["posts"][0]["text"].endswith("\n\n#gofile"))
        checked = run(self.tmp, ["bin/validate.py"])
        self.assertEqual(checked.returncode, 0, checked.stdout + checked.stderr)


class RepoSeedTest(unittest.TestCase):
    def test_committed_seed_and_empty_feed(self):
        with open(os.path.join(ROOT, "state", "seen.json"), encoding="utf-8") as f:
            seen = json.load(f)
        seeds = [i for i, why in seen.items() if why == "seed"]
        self.assertEqual(len(seeds), 923)
        self.assertEqual(seen["2128955080972083621"], "seed")
        with open(os.path.join(ROOT, "state", "state.json"), encoding="utf-8") as f:
            st = json.load(f)
        self.assertGreaterEqual(int(st["queries"]["gofile"]["since_id"]), int(max(seeds, key=lambda s: int(s))))
        proc = subprocess.run([PY, "bin/validate.py"], cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def test_publish_does_not_stage_the_viewing_page(self):
        with open(os.path.join(ROOT, "bin", "publish.sh"), encoding="utf-8") as f:
            text = f.read()
        adds = [line.strip() for line in text.splitlines() if line.strip().startswith("git add")]
        self.assertEqual(adds, ["git add data state"])

    def test_scripts_do_not_fetch_gofile(self):
        for name in os.listdir(os.path.join(ROOT, "bin")):
            if not name.endswith(".py"):
                continue
            with open(os.path.join(ROOT, "bin", name), encoding="utf-8") as f:
                text = f.read()
            for banned in ("urlopen", "requests.", "http.client", "urllib"):
                self.assertNotIn(banned, text, "%s contains %s" % (name, banned))


if __name__ == "__main__":
    unittest.main()
