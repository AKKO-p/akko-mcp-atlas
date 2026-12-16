"""Catalogue text is cleaned and bounded."""

import pathlib

from akko_mcp_atlas import text as text_module
from akko_mcp_atlas.text import (
    NAME_CHARS,
    clean_comment,
    clean_name,
    clean_text,
    clean_text_reporting,
)


def test_zero_width_and_bidi_characters_are_removed():
    assert clean_text("a\u200bb\u202ec", 10) == ("abc", False)


def test_control_characters_are_removed_but_newline_and_tab_stay():
    assert clean_text("a\x00b\x1b\nc\td", 10) == ("ab\nc\td", False)


def test_a_text_longer_than_the_limit_is_cut_and_says_so():
    assert clean_text("abcdef", 4) == ("abcd", True)


def test_a_text_of_exactly_the_limit_is_not_cut():
    assert clean_text("abcd", 4) == ("abcd", False)


def test_the_limit_applies_after_cleaning():
    assert clean_text("a\u200b\u200bbc", 3) == ("abc", False)


def test_line_and_paragraph_separators_are_removed():
    assert clean_text("a\u2028b\u2029c\nd", 10) == ("abc\nd", False)


class _Reads(str):
    """A text whose characters past ``allowed`` must never be read."""

    def __new__(cls, text, allowed):
        made = super().__new__(cls, text)
        made.allowed = allowed
        return made

    def __iter__(self):
        for n, c in enumerate(str.__iter__(self)):
            if n >= self.allowed:
                raise AssertionError("a character past the bound was read")
            yield c


def test_reading_stops_at_the_first_kept_character_past_the_limit():
    assert clean_text(_Reads("a" * 100_000, allowed=11), 10) == ("a" * 10, True)


def test_a_text_of_dropped_characters_is_read_up_to_four_times_its_limit():
    hidden = _Reads("\u200b" * 100_000 + "x", allowed=41)
    assert clean_text(hidden, 10) == ("", True)
    assert clean_text("\u200b" * 30 + "abc", 10) == ("abc", False), "within the bound, whole"
    assert clean_text("\u200b" * 40 + "abc", 10) == ("a", True), "past it, cut and said"


def test_the_report_says_whether_a_character_was_removed():
    assert clean_text_reporting("a\u200bb", 10) == ("ab", False, True)
    assert clean_text_reporting("a\nb\tc", 10) == ("a\nb\tc", False, False), "newline and tab stay"
    assert clean_text_reporting("abcdef", 4) == ("abcd", True, False)
    assert clean_text_reporting("ab\x07cdef", 4) == ("abcd", True, True), "cleaned and cut"
    assert clean_text_reporting("", 4) == ("", False, False)


def test_the_report_cleans_and_cuts_exactly_as_clean_text():
    for text in ("a\u200bb\u202ec", "\u200b" * 40 + "abc", "abcdef", "abcd", "x\U000e0041y"):
        assert clean_text_reporting(text, 10)[:2] == clean_text(text, 10)
    hidden = _Reads("\u200b" * 100_000 + "x", allowed=41)
    assert clean_text_reporting(hidden, 10) == ("", True, True), "within the same window"


def test_a_name_within_its_bound_is_cleaned_whole():
    assert clean_name("p\u200bii") == "pii"
    assert clean_name("n" * NAME_CHARS) == "n" * NAME_CHARS


def test_a_name_past_its_bound_is_dropped_never_cut():
    assert clean_name("n" * (NAME_CHARS + 1)) == ""
    assert clean_name("\u200b" * (4 * NAME_CHARS + 1) + "n") == "", "past the read window"


def test_a_huge_name_is_read_within_its_window_only():
    huge = _Reads("n" * 1_000_000, allowed=4 * NAME_CHARS + 1)
    assert clean_name(huge) == ""


def test_a_comment_is_cleaned_only_when_it_is_text():
    """A string is cleaned and cut; None or another value is returned as it is, never cut."""
    assert clean_comment("a\u200bbcdef", 3) == ("abc", True)
    assert clean_comment(None, 3) == (None, False)
    assert clean_comment(42, 3) == (42, False)


def test_the_bound_of_a_name_is_the_one_the_module_states():
    """The module says a name is read within 4 * NAME_CHARS + 1 characters, and dropped whole
    past NAME_CHARS. (The Trino original checked its docs here; this server's docs do not
    state the bound yet.)"""
    source = pathlib.Path(text_module.__file__).read_text(encoding="utf-8")
    assert "reads at most 4 * NAME_CHARS + 1 characters" in " ".join(
        line.lstrip("# ").strip() for line in source.splitlines()
    )
    assert "dropped whole" in clean_name.__doc__ and "never cut" in clean_name.__doc__
