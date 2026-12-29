"""Unit tests for lyrics_manager module. All lyrics are made up."""

import json
import os
from unittest.mock import patch

import pytest

from pikaraoke.lib.events import EventSystem
from pikaraoke.lib.karaoke_database import KaraokeDatabase
from pikaraoke.lib.lrclib import LrclibUnavailable
from pikaraoke.lib.lyrics_manager import (
    MAX_ATTEMPTS,
    MAX_KEPT_RESULTS,
    NOT_FOUND_EXPIRY_SECONDS,
    LyricsManager,
    find_lyrics,
    summary,
)
from pikaraoke.lib.lyrics_matcher import DIFFERS, FITS, LyricsResult
from pikaraoke.lib.song_manager import SongManager

NAME = "某人 - 没有的歌"
FILE = f"{NAME}---dQw4w9WgXcQ.mp4"
SYNCED = "[00:10.00] 第一行\n[00:12.00] 第二行"


class FakeLrclib:
    """Answers each search with the next list of results, and the last one ever after."""

    def __init__(self, *answers: list | Exception):
        self.answers = list(answers)
        self.searches: list[str] = []

    def search(self, query):
        self.searches.append(query)
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, Exception):
            raise answer
        return answer


DOWN = LrclibUnavailable("down")


def result(id: str, duration=200.0, synced: str | None = SYNCED, plain=None, artist="某人"):
    return LyricsResult("lrclib", id, "没有的歌", artist, "", duration, synced, plain)


class TestFindLyrics:
    def test_picks_the_closest_length_and_keeps_the_others(self):
        lrclib = FakeLrclib([result("far", 260), result("near", 201), result("nearer", 200)])
        found = find_lyrics(NAME, 200, lrclib)
        assert [r.id for _, r in found] == ["nearer", "near", "far"]
        assert len(lrclib.searches) == 1

    @pytest.mark.parametrize(
        "poor", [[], [result("1", 260)], [result("1", synced=None, plain="x")]]
    )
    def test_searches_on_for_times_that_fit(self, poor):
        found = find_lyrics(NAME, 200, FakeLrclib(poor, [result("2")]))
        assert found[0][1].id == "2"

    def test_no_answer(self):
        with pytest.raises(LrclibUnavailable):
            find_lyrics(NAME, 200, FakeLrclib(DOWN))

    def test_keeps_what_it_had_when_a_later_search_gets_no_answer(self):
        found = find_lyrics(NAME, 200, FakeLrclib([result("1", 260)], DOWN))
        assert [r.id for _, r in found] == ["1"]

    def test_always_has_the_plain_words(self):
        found = find_lyrics(NAME, 200, FakeLrclib([result("1")]))
        assert found[0][1].plain == "第一行\n第二行"

    def test_summary_leaves_the_lyrics_out(self):
        text = summary(find_lyrics(NAME, 200, FakeLrclib([result("1", 201)])))
        assert (
            text.startswith("synced, 某人 - 没有的歌") and "1s off" in text and "第一行" not in text
        )


@pytest.fixture
def songs_dir(tmp_path):
    folder = tmp_path / "songs"
    folder.mkdir()
    return folder


@pytest.fixture
def song(songs_dir):
    path = songs_dir / FILE
    path.write_bytes(b"video")
    return str(path)


@pytest.fixture
def events():
    return EventSystem()


@pytest.fixture
def manager(events, songs_dir):
    return LyricsManager(events, str(songs_dir))


@pytest.fixture(autouse=True)
def duration():
    with patch("pikaraoke.lib.lyrics_manager.get_media_duration", return_value=200) as probe:
        yield probe


def fetch(manager: LyricsManager, song: str, lrclib: FakeLrclib) -> None:
    manager._lrclib = lrclib
    manager._fetch(song)


class TestFetch:
    def test_saves_lyrics_with_the_song(self, manager, song):
        fetch(manager, song, FakeLrclib([result("1", 201)]))
        lyrics = manager.get(song)
        assert (lyrics["synced"], lyrics["plain"]) == (SYNCED, "第一行\n第二行")
        assert (lyrics["timing"], lyrics["length_difference"]) == (FITS, 1)
        assert lyrics["artist_confirmed"] is True

    def test_says_when_the_times_are_another_recordings(self, manager, song):
        fetch(manager, song, FakeLrclib([result("1", 260)]))
        assert manager.get(song)["timing"] == DIFFERS

    def test_keeps_a_few_others(self, manager, song):
        results = [result(str(i), 200 + i / 10) for i in range(9)]
        fetch(manager, song, FakeLrclib(results))
        with open(manager._path(song), encoding="utf-8") as f:
            assert len(json.load(f)["results"]) == MAX_KEPT_RESULTS

    def test_fetches_once(self, manager, song):
        lrclib = FakeLrclib([result("1")])
        fetch(manager, song, lrclib)
        fetch(manager, song, lrclib)
        assert len(lrclib.searches) == 1

    def test_never_touches_the_users_own_file(self, manager, song, songs_dir):
        own = songs_dir / FILE.replace(".mp4", ".lrc")
        own.write_text("[00:01.00] 我的", encoding="utf-8")
        lrclib = FakeLrclib([result("1")])
        fetch(manager, song, lrclib)
        assert lrclib.searches == []
        assert own.read_text(encoding="utf-8") == "[00:01.00] 我的"
        assert manager.get(song)["plain"] == "我的"

    @pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig", "gb18030"])
    def test_reads_the_users_own_file(self, manager, song, songs_dir, encoding):
        own = songs_dir / FILE.replace(".mp4", ".lrc")
        own.write_text("第一行\n第二行", encoding=encoding)
        lyrics = manager.get(song)
        assert (lyrics["synced"], lyrics["plain"]) == (None, "第一行\n第二行")

    def test_remembers_not_found_for_a_while(self, manager, song):
        lrclib = FakeLrclib([])
        fetch(manager, song, lrclib)
        asked = len(lrclib.searches)
        assert asked and manager.get(song) is None
        fetch(manager, song, lrclib)
        assert len(lrclib.searches) == asked

        with open(manager._path(song), encoding="utf-8") as f:
            saved = json.load(f)
        saved["fetched_at"] -= NOT_FOUND_EXPIRY_SECONDS + 1
        manager._save(song, saved)
        fetch(manager, song, lrclib)
        assert len(lrclib.searches) == 2 * asked

    def test_not_found_is_looked_up_again_under_a_new_name(self, manager, song):
        fetch(manager, song, FakeLrclib([]))
        renamed = song.replace("某人", "某 某人")
        os.rename(song, renamed)
        lrclib = FakeLrclib([result("1")])
        fetch(manager, renamed, lrclib)
        assert manager.get(renamed) is not None

    def test_no_internet_is_not_remembered_as_not_found(self, manager, song):
        with pytest.raises(LrclibUnavailable):
            fetch(manager, song, FakeLrclib(DOWN))
        assert not os.path.exists(manager._path(song))

    def test_a_damaged_file_is_fetched_again(self, manager, song):
        fetch(manager, song, FakeLrclib([result("1")]))
        with open(manager._path(song), "w", encoding="utf-8") as f:
            f.write("{")
        assert manager.get(song) is None
        fetch(manager, song, FakeLrclib([result("2")]))
        assert manager.get(song)["id"] == "2"

    def test_a_song_deleted_meanwhile_leaves_nothing_behind(self, manager, song):
        lrclib = FakeLrclib([result("1")])
        with patch.object(lrclib, "search", side_effect=lambda q: os.remove(song) or [result("1")]):
            fetch(manager, song, lrclib)
        assert not os.path.exists(manager._path(song))


class TestQueue:
    def run(self, manager: LyricsManager) -> None:
        """Run the worker until it has nothing left to do."""
        manager.start()
        with patch("pikaraoke.lib.lyrics_manager.spawn_later") as later:
            while manager._pending:
                manager._worker.join(timeout=0.01)
        manager._worker.kill()
        self.retries = later.call_args_list

    def test_fetches_queued_songs(self, manager, song):
        manager._lrclib = FakeLrclib([result("1")])
        manager.queue_fetch(song)
        manager.queue_fetch(song)
        assert len(manager._pending) == 1
        self.run(manager)
        assert manager.get(song) is not None

    def test_the_song_up_next_goes_first(self, manager):
        for path in ("a", "b", "c"):
            manager.queue_fetch(path)
        manager.queue_fetch("b", next_up=True)
        assert [path for path, _ in manager._pending] == ["b", "a", "c"]

    def test_says_when_lyrics_have_arrived(self, manager, song, events):
        arrived = []
        events.on("lyrics_found", arrived.append)
        fetch(manager, song, FakeLrclib([]))
        assert arrived == []
        os.remove(manager._path(song))
        fetch(manager, song, FakeLrclib([result("1")]))
        assert arrived == [song]

    def test_karaoke_files_with_their_own_lyrics_are_left_alone(self, manager, songs_dir):
        cdg = songs_dir / "Song.zip"
        cdg.write_bytes(b"zip")
        lrclib = FakeLrclib([result("1")])
        fetch(manager, str(cdg), lrclib)
        assert lrclib.searches == []

    def test_retries_later_when_lrclib_is_down_but_not_forever(self, manager, song):
        manager._lrclib = FakeLrclib(DOWN)
        manager.queue_fetch(song)
        self.run(manager)
        assert [c.args[2:] for c in self.retries] == [(song, 1)]
        manager.queue_fetch(song, MAX_ATTEMPTS - 1)
        self.run(manager)
        assert self.retries == []

    def test_an_unexpected_answer_does_not_stop_the_worker(self, manager, song, songs_dir):
        other = songs_dir / "某人 - 没有的歌---aaaaaaaaaaa.mp4"
        other.write_bytes(b"video")
        lrclib = FakeLrclib([])
        lrclib.search = lambda q: [result("1")] if manager._current == str(other) else 1 / 0
        manager._lrclib = lrclib
        manager.queue_fetch(song)
        manager.queue_fetch(str(other))
        self.run(manager)
        assert manager.get(song) is None and manager.get(str(other)) is not None


class TestFollowsTheSong:
    @pytest.fixture
    def song_manager(self, tmp_path, songs_dir, manager):
        db = KaraokeDatabase(str(tmp_path / "songs.db"))
        yield SongManager(str(songs_dir), db, EventSystem(), lyrics=manager)
        db.close()

    @pytest.mark.parametrize("name", [FILE, "某人 - 没有的歌.mp4"], ids=["youtube", "local"])
    def test_rename_then_delete(self, manager, song_manager, songs_dir, name):
        path = songs_dir / name
        path.write_bytes(b"video")
        song_manager.register_download(str(path))
        fetch(manager, str(path), FakeLrclib([result("1")]))

        new_path = song_manager.rename(str(path), os.path.splitext(name)[0].replace("某人", "甲"))
        assert manager.get(new_path)["id"] == "1"

        song_manager.delete(new_path)
        assert manager.get(new_path) is None
        assert os.listdir(songs_dir / ".lyrics") == []

    def test_the_users_own_file_does_too(self, song_manager, songs_dir, song):
        (songs_dir / FILE.replace(".mp4", ".lrc")).write_text("x")
        song_manager.register_download(song)
        new_path = song_manager.rename(song, "New---dQw4w9WgXcQ")
        assert (songs_dir / "New---dQw4w9WgXcQ.lrc").exists()
        song_manager.delete(new_path)
        assert not (songs_dir / "New---dQw4w9WgXcQ.lrc").exists()
