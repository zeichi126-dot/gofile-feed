"""Non-Japanese posts are excluded when require_japanese is on."""
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "bin"))
from common import jst_iso, load_config  # noqa: E402
from decide import accept_ready  # noqa: E402
from feed import apply_retention  # noqa: E402
from textutil import has_japanese, is_foreign  # noqa: E402

NOW = datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc)


def rec(pid, text, lang, impressions=800):
    posted = NOW - timedelta(minutes=20)
    return {
        "id": pid, "handle": "someone", "name": "名", "user_id": "1",
        "posted_at": jst_iso(posted), "lang": lang, "impressions": impressions,
        "likes": 1, "reposts": 0, "replies": 0, "quotes": 0, "bookmarks": 0,
        "counted_at": jst_iso(NOW), "_counted_ts": int(NOW.timestamp()),
        "gofile_links": ["https://gofile.io/d/abc"], "text_raw": text, "gone": False,
        "url": "https://x.com/someone/status/" + pid,
    }


class ForeignTest(unittest.TestCase):
    def test_characters(self):
        self.assertTrue(has_japanese("配布 https://gofile.io/d/a #gofile"))
        self.assertTrue(has_japanese("見て 🐱"))
        self.assertTrue(has_japanese("カタカナだけ"))
        self.assertFalse(has_japanese("#gofile https://gofile.io/d/a"))
        self.assertFalse(has_japanese("hello @name 🔥"))

    def test_lang_and_body(self):
        cfg = load_config()
        self.assertTrue(cfg["require_japanese"])
        self.assertNotIn("lang:ja", cfg["search_query"])
        self.assertEqual(cfg["search_query"], '(url:gofile.io OR "gofile.io/d") -is:retweet')
        # X often tags Japanese text as und, qme, zxx, or en. The letters decide.
        self.assertFalse(is_foreign({"lang": "en"}, "日本語です", cfg))
        self.assertFalse(is_foreign({"lang": "und"}, "配布", cfg))
        self.assertFalse(is_foreign({"lang": "qme"}, "見て", cfg))
        self.assertTrue(is_foreign({"lang": "ja"}, "only english #gofile", cfg))
        self.assertTrue(is_foreign({"lang": "zxx"}, "#gofile", cfg))
        self.assertFalse(is_foreign({"lang": "ja"}, "配布", cfg))
        self.assertFalse(is_foreign({}, "配布", cfg))
        off = dict(cfg)
        off["require_japanese"] = False
        self.assertFalse(is_foreign({"lang": "en"}, "hello", off))

    def test_accept_and_retroactive_drop(self):
        cfg = load_config()
        st = {"pending": {}, "excluded_counts": {"minor": 0, "voyeur": 0, "phrase": 0, "foreign": 0}}
        posts, seen = {}, {}
        self.assertEqual(accept_ready(st, posts, seen, rec("1", "配布", "ja"), NOW, cfg), "feed")
        self.assertEqual(accept_ready(st, posts, seen, rec("2", "hello", "en"), NOW, cfg), "excluded")
        self.assertEqual(st["excluded_counts"]["foreign"], 1)
        self.assertNotIn("2", posts)
        posts["3"] = rec("3", "bonjour", "fr")
        posts["3"]["qualified"] = True
        seen["3"] = "feed"
        apply_retention(st, posts, seen, NOW, cfg)
        self.assertNotIn("3", posts)
        self.assertTrue(posts["1"]["qualified"])
        self.assertEqual(seen["3"], "excluded:foreign")





class GofileDomainTest(unittest.TestCase):
    def test_only_gofile_io(self):
        from textutil import collect_gofile_links as c
        self.assertEqual(c({"text": "https://gofile.io/d/x"}), ["https://gofile.io/d/x"])
        for bad in ("https://gofile.bz/d/x", "gofile.ltd/d/x", "https://gofile.io.ltd/d/x", "mygofile.io/d/x"):
            self.assertEqual(c({"text": bad}), [], bad)


if __name__ == "__main__":
    unittest.main()
