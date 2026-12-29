"""Unit tests for lrc module. All lyrics are made up."""

from pikaraoke.lib.lrc import parse_lrc, plain_text


def test_reads_times_and_drops_tags():
    text = "[ar:Nobody]\n[00:10.50] one\n[01:02.003]two <01:03.00>words\n[01:10]"
    assert parse_lrc(text) == [(10.5, "one"), (62.003, "two words"), (70.0, "")]


def test_a_repeated_line_has_several_times():
    assert parse_lrc("[00:30.00][00:10.00]chorus\n[00:20.00]verse") == [
        (10.0, "chorus"),
        (20.0, "verse"),
        (30.0, "chorus"),
    ]


def test_a_translation_at_the_same_time_is_left_out():
    assert parse_lrc("[00:10.00]第一行\n[00:10.00]first line") == [(10.0, "第一行")]


def test_a_positive_offset_shows_lyrics_sooner():
    assert parse_lrc("[offset:+500]\n[00:10.00]one") == [(9.5, "one")]


def test_plain_text():
    assert plain_text("[ti:x]\n[00:10.00] one\n[00:12.00]\n[00:14.00]two") == "one\n\ntwo"
