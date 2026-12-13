"""Result files: prose, several JSON values, and a Full text: pointer."""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "bin"))
from common import parse_result_text, read_raw  # noqa: E402


class ParseResultTest(unittest.TestCase):
    def test_preamble_reads_left_and_ignored_object(self):
        payload = {"data": [{"id": "1", "text": "a", "public_metrics": {"impression_count": 3}}],
                   "meta": {"next_token": "N", "result_count": 1}}
        text = "\n".join([
            "search_posts_all",
            json.dumps({"note": "not a payload"}),
            json.dumps(payload),
            "X reads left for this user: 28 of 30 this minute, 900 of 1000 today",
        ])
        obj, minute, today = parse_result_text(text)
        self.assertEqual(minute, 28)
        self.assertEqual(today, 900)
        self.assertEqual(obj["data"][0]["id"], "1")
        self.assertEqual(obj["meta"]["next_token"], "N")

    def test_richer_copy_of_the_same_id_wins(self):
        poor = {"data": [{"id": "9", "text": "short"}]}
        rich = {"data": [{"id": "9", "text": "short https://t.co/a",
                          "entities": {"urls": [{"url": "https://t.co/a", "expanded_url": "https://gofile.io/d/z"}]},
                          "public_metrics": {"impression_count": 10}}]}
        text = json.dumps(poor) + "\n" + json.dumps(rich)
        obj, _, _ = parse_result_text(text)
        self.assertEqual(len(obj["data"]), 1)
        self.assertIn("entities", obj["data"][0])
        self.assertEqual(obj["data"][0]["public_metrics"]["impression_count"], 10)

    def test_full_text_pointer_replaces_the_truncated_body(self):
        with tempfile.TemporaryDirectory() as d:
            full = os.path.join(d, "full.txt")
            wrap = os.path.join(d, "wrap.txt")
            payload = {"data": [{"id": "42", "text": "from-full"}], "meta": {"result_count": 1}}
            with open(full, "w", encoding="utf-8") as f:
                f.write(json.dumps(payload) + "\nX reads left for this user: 10 of 30 this minute, 500 of 1000 today\n")
            with open(wrap, "w", encoding="utf-8") as f:
                f.write('{"data": [{"id": "1", "text": "truncated"\nFull text: %s\n' % full)
            obj, minute, today, _raw = read_raw(wrap)
        self.assertEqual(obj["data"][0]["id"], "42")
        self.assertEqual(obj["data"][0]["text"], "from-full")
        self.assertEqual(minute, 10)
        self.assertEqual(today, 500)

    def test_garbage_does_not_raise(self):
        obj, minute, today = parse_result_text("no json here { not valid")
        self.assertIsNone(obj)
        self.assertIsNone(minute)
        self.assertIsNone(today)


if __name__ == "__main__":
    unittest.main()
