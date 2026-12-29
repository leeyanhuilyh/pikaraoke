"""Unit tests for lyrics_display module. All lyrics are made up."""

from unittest.mock import MagicMock

import pytest

from pikaraoke.lib.events import EventSystem
from pikaraoke.lib.lyrics_display import KARAOKE, OFF, SIDE, LyricsDisplay

SONG = "/songs/Nobody - Song---dQw4w9WgXcQ.mp4"
OTHER = "/songs/Nobody - Other---aaaaaaaaaaa.mp4"
LYRICS = {
    "source": "lrclib",
    "id": "42",
    "timing": "fits",
    "synced": "[00:10.00]one\n[00:12.00]two",
    "plain": "one\ntwo",
}


@pytest.fixture
def events():
    return EventSystem()


@pytest.fixture
def lyrics():
    manager = MagicMock()
    manager.get.return_value = LYRICS
    return manager


@pytest.fixture
def playback():
    return MagicMock(now_playing="Song", now_playing_filename=SONG, now_playing_subtitle_url=None)


@pytest.fixture
def display(events, lyrics, playback):
    separator = MagicMock()
    separator.vocal_span.return_value = (12.5, None)
    separator.finding_vocals.return_value = True
    return LyricsDisplay(events, lyrics, playback, separator)


def test_state_says_where_the_singing_is_but_leaves_the_words_out(display):
    assert display.state() == {
        "id": "lrclib:42",
        "mode": KARAOKE,
        "has_times": True,
        "vocals_start": 12.5,
        "vocals_end": None,
        "finding_vocals": True,
    }


def test_no_state_without_lyrics_or_before_the_song_is_on(display, lyrics, playback):
    playback.now_playing = None
    assert display.state() is None
    playback.now_playing = "Song"
    lyrics.get.return_value = None
    assert display.state() is None
    assert display.content() == {"lines": [], "plain": []}


@pytest.mark.parametrize(
    "found", [{"timing": "differs"}, {"timing": "unknown"}, {"synced": None}], ids=str
)
def test_goes_to_the_side_when_the_times_cannot_be_right(display, lyrics, found):
    lyrics.get.return_value = LYRICS | found
    assert display.state()["mode"] == SIDE


def test_stays_out_of_the_way_of_the_users_own_subtitles(display, playback):
    playback.now_playing_subtitle_url = "/subtitle/1"
    assert display.state()["mode"] == OFF
    display.set_mode(SIDE)
    assert display.state()["mode"] == SIDE


def test_a_choice_is_for_this_song(display, playback):
    display.set_mode(SIDE)
    assert display.state()["mode"] == SIDE
    playback.now_playing_filename = OTHER
    assert display.state()["mode"] == KARAOKE


def test_off_stays_off_until_turned_on(display, playback):
    display.set_mode(OFF)
    playback.now_playing_filename = OTHER
    assert display.state()["mode"] == OFF
    display.set_mode(SIDE)
    playback.now_playing_filename = SONG
    assert display.state()["mode"] == KARAOKE


def test_tells_the_screens_only_about_the_current_song(display, events):
    updates = []
    events.on("now_playing_update", lambda: updates.append(1))
    events.emit("lyrics_found", OTHER)
    assert updates == []
    events.emit("lyrics_found", SONG)
    events.emit("vocal_span_changed", SONG)
    display.set_mode(OFF)
    assert len(updates) == 3


def test_content_leaves_out_the_credits(display, lyrics):
    credited = {
        "synced": "[00:00.00]某人 - 歌\n[00:01.00]作詞：某人\n[00:02.00]编曲 : 别人\n[00:20.00]第一行",
        "plain": "作词: 某人\n\n他说：第一行",
    }
    lyrics.get.return_value = LYRICS | credited
    content = display.content()
    assert [line["text"] for line in content["lines"]] == ["第一行"]
    assert content["plain"] == ["", "他说：第一行"]


def test_content(display):
    content = display.content()
    assert [line["text"] for line in content["lines"]] == ["one", "two"]
    assert content["plain"] == ["one", "two"]
