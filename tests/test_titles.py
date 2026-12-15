"""OGP card titles of gofile.io links, taken from X entities only."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "bin"))
from textutil import collect_gofile_titles, merge_titles, titles_for_links  # noqa: E402
from feed import public_post  # noqa: E402


def url(exp, title=None, unwound=None):
    u = {"url": "https://t.co/x", "expanded_url": exp}
    if unwound:
        u["unwound_url"] = unwound
    if title is not None:
        u["title"] = title
    return u


class TitleTest(unittest.TestCase):
    def test_title_from_entities(self):
        post = {"entities": {"urls": [url("https://gofile.io/d/aZHrvJy8", "aZHrvJy8 · Gofile")]}}
        self.assertEqual(collect_gofile_titles(post), {"https://gofile.io/d/aZHrvJy8": "aZHrvJy8 · Gofile"})

    def test_other_domains_are_ignored(self):
        post = {"entities": {"urls": [
            url("https://gofile.bz/d/a", "bz"),
            url("https://gofile.ltd/d/a", "ltd"),
            url("https://gofile.io.ltd/d/a", "ioltd"),
            url("https://example.com/", "ex"),
        ]}}
        self.assertEqual(collect_gofile_titles(post), {})

    def test_www_and_unwound(self):
        post = {"entities": {"urls": [
            url("https://www.gofile.io/d/w", "w · Gofile"),
            url("https://t.co/other", "u · Gofile", unwound="https://gofile.io/d/u"),
        ]}}
        t = collect_gofile_titles(post)
        self.assertEqual(t.get("https://www.gofile.io/d/w"), "w · Gofile")
        self.assertEqual(t.get("https://gofile.io/d/u"), "u · Gofile")

    def test_missing_or_blank_title_is_omitted(self):
        post = {"entities": {"urls": [url("https://gofile.io/d/a"), url("https://gofile.io/d/b", "  ")]}}
        self.assertEqual(collect_gofile_titles(post), {})

    def test_note_and_quoted(self):
        post = {
            "note_tweet": {"entities": {"urls": [url("https://gofile.io/d/n", "n · Gofile")]}},
            "_quoted": [{"entities": {"urls": [url("https://gofile.io/d/q", "q · Gofile")]}}],
        }
        self.assertEqual(collect_gofile_titles(post),
                         {"https://gofile.io/d/n": "n · Gofile", "https://gofile.io/d/q": "q · Gofile"})

    def test_merge_keeps_known_titles(self):
        self.assertEqual(merge_titles({"a": "A"}, {"a": "B", "b": "C"}), {"a": "A", "b": "C"})
        self.assertEqual(merge_titles(None, {"a": "A"}), {"a": "A"})

    def test_feed_limits_titles_to_links(self):
        p = {"id": "1", "gofile_links": ["https://gofile.io/d/a", "https://gofile.io/d/b"],
             "gofile_titles": {"https://gofile.io/d/b": "b · Gofile", "https://gofile.io/d/z": "z"},
             "text_raw": "あ"}
        self.assertEqual(public_post(p)["gofile_titles"], {"https://gofile.io/d/b": "b · Gofile"})
        self.assertEqual(titles_for_links(["https://gofile.io/d/a"], None), {})
        p2 = dict(p, gofile_titles={})
        self.assertNotIn("gofile_titles", public_post(p2))


if __name__ == "__main__":
    unittest.main()
