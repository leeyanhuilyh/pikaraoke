"""Unit tests for lrc module. All lyrics are made up."""

from pikaraoke.lib.lrc import karaoke_lines, parse_lrc, plain_text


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


class TestKaraokeLines:
    def test_the_next_line_is_up_while_this_one_is_sung(self):
        first, second = karaoke_lines("[00:10.00]one two three\n[00:12.00]four")
        assert (first["show"], first["start"], first["hide"]) == (4.0, 10.0, 12.0)
        assert (second["show"], second["start"]) == (10.0, 12.0)

    def test_the_fill_ends_by_the_next_line(self):
        first, _ = karaoke_lines("[00:10.00]一二三四五六七八九十\n[00:12.00]x")
        assert first["end"] == 12.0

    def test_the_fill_does_not_crawl_through_a_break(self):
        first, second = karaoke_lines("[00:10.00]一二三四五\n[00:40.00]x")
        assert first["end"] == 12.1 and first["hide"] == 14.1
        assert second["show"] == 34.0

    def test_an_empty_line_ends_the_one_before(self):
        first, _ = karaoke_lines("[00:10.00]一二三四五\n[00:11.50]\n[00:40.00]x")
        assert first["end"] == 11.5

    def test_no_times(self):
        assert karaoke_lines("just words") == []
