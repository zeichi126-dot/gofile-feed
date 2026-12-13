"""Formatter: URLs gone, #gofile normalized, whitespace collapsed."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "bin"))
from textutil import format_text  # noqa: E402


class FormatTextTest(unittest.TestCase):
    def test_empty_is_just_the_hashtag(self):
        self.assertEqual(format_text(""), "#gofile")
        self.assertEqual(format_text("   \n\n  "), "#gofile")

    def test_only_a_url(self):
        self.assertEqual(format_text("https://gofile.io/d/abc"), "#gofile")
        self.assertEqual(format_text("http://example.com/a"), "#gofile")

    def test_removes_urls_and_appends_hashtag(self):
        self.assertEqual(format_text("見て https://gofile.io/d/x ね"), "見て  ね\n\n#gofile")
        self.assertEqual(format_text("go www.example.com now"), "go  now\n\n#gofile")

    def test_removes_existing_gofile_hashtag_any_case(self):
        self.assertEqual(format_text("本文 #gofile"), "本文\n\n#gofile")
        self.assertEqual(format_text("本文 #Gofile"), "本文\n\n#gofile")
        self.assertEqual(format_text("本文 #GOFILE"), "本文\n\n#gofile")
        self.assertEqual(format_text("＃gofile"), "#gofile")

    def test_does_not_strip_a_longer_hashtag(self):
        self.assertEqual(format_text("see #gofile_extra"), "see #gofile_extra\n\n#gofile")

    def test_trailing_space_blank_lines_and_newlines(self):
        self.assertEqual(format_text("a  \nb"), "a\nb\n\n#gofile")
        self.assertEqual(format_text("\n\na"), "a\n\n#gofile")
        self.assertEqual(format_text("a\n\n\n\nb"), "a\n\nb\n\n#gofile")
        self.assertEqual(format_text("a\n\nb"), "a\n\nb\n\n#gofile")

    def test_search_sample_shape(self):
        raw = "見て https://gofile.io/d/Ab12Cd\n\n#Gofile\n\n\n終わり  "
        self.assertEqual(format_text(raw), "見て\n\n終わり\n\n#gofile")


if __name__ == "__main__":
    unittest.main()
