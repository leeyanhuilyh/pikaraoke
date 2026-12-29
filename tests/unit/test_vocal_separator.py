"""Unit tests for vocal_separator module."""

import json
import math
import os
import shutil
import subprocess
from unittest.mock import MagicMock, patch

import pytest

from pikaraoke.lib.events import EventSystem
from pikaraoke.lib.ffmpeg import PCM_BYTES_PER_SECOND
from pikaraoke.lib.preference_manager import PreferenceManager
from pikaraoke.lib.vocal_separator import (
    BACKGROUND,
    BEFORE_PLAY,
    OFF,
    VOCALS_OFF_MARGIN_SECONDS,
    VocalSeparator,
    _encode_flac,
    stems_dir,
)


@pytest.fixture
def events():
    return EventSystem()


@pytest.fixture
def preferences(tmp_path):
    return PreferenceManager(str(tmp_path / "config.ini"))


@pytest.fixture
def songs_dir(tmp_path):
    d = tmp_path / "songs"
    d.mkdir()
    return str(d)


@pytest.fixture
def separator(events, preferences, songs_dir, tmp_path):
    return VocalSeparator(
        events=events,
        preferences=preferences,
        songs_dir=songs_dir,
        profile_path=str(tmp_path / "profile.json"),
    )


def make_song(songs_dir: str, name: str = "Artist - Song---dQw4w9WgXcQ.mp4") -> str:
    path = os.path.join(songs_dir, name)
    with open(path, "wb") as f:
        f.write(b"video-bytes")
    return path


def write_cache(
    separator: VocalSeparator,
    song_path: str,
    fingerprint: dict | None = None,
    suffix: str = ".no_vocals.flac",
    span: list[float] | None = None,
) -> str:
    """Place a cached track and its fingerprint as a real separation would."""
    stat = os.stat(song_path)
    directory = stems_dir(separator._songs_dir)
    os.makedirs(directory, exist_ok=True)
    key = "dQw4w9WgXcQ"
    track = os.path.join(directory, key + suffix)
    with open(track, "wb") as f:
        f.write(b"audio-bytes")
    with open(os.path.join(directory, key + ".json"), "w", encoding="utf-8") as f:
        json.dump(
            fingerprint or {"size": stat.st_size, "mtime": int(stat.st_mtime)},
            f,
        )
    if span:
        write_span(separator, f"{json.dumps(span)}\n")
    return track


def write_span(separator: VocalSeparator, text: str) -> None:
    """What the separator writes about where the singing is, a line per model chunk."""
    with open(
        os.path.join(stems_dir(separator._songs_dir), "dQw4w9WgXcQ.span"), "w", encoding="utf-8"
    ) as f:
        f.write(text)


class TestMode:
    def test_defaults_to_off(self, separator):
        assert separator.mode == OFF

    def test_reads_the_preference(self, separator, preferences):
        preferences.set("vocal_separation", BACKGROUND)
        assert separator.mode == BACKGROUND

    def test_unknown_mode_falls_back_to_off(self, separator, preferences):
        """A hand-edited config must not turn into an unhandled mode."""
        preferences.set("vocal_separation", "sideways")
        assert separator.mode == OFF


class TestCachedTrack:
    def test_miss_when_nothing_separated(self, separator, songs_dir):
        assert separator.cached_track(make_song(songs_dir)) is None

    def test_hit_when_fingerprint_matches(self, separator, songs_dir):
        song = make_song(songs_dir)
        track = write_cache(separator, song)
        assert separator.cached_track(song) == track

    def test_miss_when_source_changed(self, separator, songs_dir):
        """A re-downloaded song must not play the previous file's backing track."""
        song = make_song(songs_dir)
        write_cache(separator, song, fingerprint={"size": 999, "mtime": 1})
        assert separator.cached_track(song) is None

    def test_miss_when_fingerprint_unreadable(self, separator, songs_dir):
        song = make_song(songs_dir)
        write_cache(separator, song)
        with open(os.path.join(stems_dir(separator._songs_dir), "dQw4w9WgXcQ.json"), "w") as f:
            f.write("not json")
        assert separator.cached_track(song) is None

    def test_cache_survives_a_rename_of_a_youtube_song(self, separator, songs_dir):
        """The cache is keyed on the YouTube ID, which a rename preserves."""
        song = make_song(songs_dir)
        write_cache(separator, song)
        renamed = os.path.join(songs_dir, "Better Name---dQw4w9WgXcQ.mp4")
        os.rename(song, renamed)
        assert separator.cached_track(renamed) is not None


class TestRemoveCached:
    def test_removes_track_and_fingerprint(self, separator, songs_dir):
        song = make_song(songs_dir)
        write_cache(separator, song)
        separator.remove_cached(song)
        assert separator.cached_track(song) is None
        assert os.listdir(stems_dir(separator._songs_dir)) == []

    def test_is_quiet_when_nothing_is_cached(self, separator, songs_dir):
        separator.remove_cached(make_song(songs_dir))


def partial_path(separator: VocalSeparator) -> str:
    return os.path.join(stems_dir(separator._songs_dir), "dQw4w9WgXcQ.partial.pcm")


class TestQueueSeparation:
    def test_skips_an_already_cached_song(self, separator, songs_dir):
        song = make_song(songs_dir)
        write_cache(separator, song, span=[10, 200])
        separator.queue_separation(song)
        assert separator._pending == []

    @pytest.mark.parametrize("suffix, queued", [(".no_vocals.flac", 1), (".no_vocals.mp3", 0)])
    def test_queues_a_cached_song_to_find_its_singing(self, separator, songs_dir, suffix, queued):
        """Separated before spans were kept. An mp3 track is out of step with its song."""
        song = make_song(songs_dir)
        write_cache(separator, song, suffix=suffix)
        separator.queue_separation(song)
        assert len(separator._pending) == queued

    def test_queues_an_unseparated_song(self, separator, songs_dir):
        song = make_song(songs_dir)
        separator.queue_separation(song)
        assert separator._pending == [song]

    def test_a_song_is_only_in_line_once(self, separator, songs_dir):
        song = make_song(songs_dir)
        separator.queue_separation(song)
        separator.queue_separation(song)
        separator._current = make_song(songs_dir, "Other---aaaaaaaaaaa.mp4")
        separator.queue_separation(separator._current)
        assert separator._pending == [song]


class TestPrioritize:
    def test_moves_the_song_to_the_front(self, separator, songs_dir):
        first, second = make_song(songs_dir, "A---aaaaaaaaaaa.mp4"), make_song(songs_dir)
        separator.queue_separation(first)
        separator.queue_separation(second)

        separator.prioritize(second)

        assert separator._pending == [second, first]

    def test_interrupts_another_song_and_puts_it_back_right_behind(self, separator, songs_dir):
        """The song about to play can't wait a minute for another one to finish first."""
        playing, other = make_song(songs_dir), make_song(songs_dir, "B---bbbbbbbbbbb.mp4")
        later = make_song(songs_dir, "C---ccccccccccc.mp4")
        separator._current = other
        separator._process = MagicMock()
        separator.queue_separation(later)

        separator.prioritize(playing)

        separator._process.terminate.assert_called_once()
        assert separator._pending == [playing, other, later]

    def test_leaves_the_song_already_separating_alone(self, separator, songs_dir):
        song = make_song(songs_dir)
        separator._current = song
        separator._process = MagicMock()

        separator.prioritize(song)

        separator._process.terminate.assert_not_called()
        assert separator._pending == []

    def test_does_nothing_for_a_cached_song(self, separator, songs_dir):
        song = make_song(songs_dir)
        write_cache(separator, song)
        separator.prioritize(song)
        assert separator._pending == []


class TestProgress:
    def test_partial_track_only_for_the_song_separating(self, separator, songs_dir):
        song = make_song(songs_dir)
        assert separator.partial_track(song) is None
        separator._current = song
        assert separator.partial_track(song) == partial_path(separator)

    def test_seconds_ready_counts_what_has_been_written(self, separator, songs_dir):
        song = make_song(songs_dir)
        separator._current = song
        os.makedirs(stems_dir(separator._songs_dir))
        with open(partial_path(separator), "wb") as f:
            f.write(b"\0" * PCM_BYTES_PER_SECOND * 3)
        assert separator.seconds_ready(song) == 3

    def test_a_cached_song_is_ready_all_the_way(self, separator, songs_dir):
        song = make_song(songs_dir)
        write_cache(separator, song)
        assert separator.seconds_ready(song) == float("inf")

    def test_a_song_not_being_separated_has_nothing_ready(self, separator, songs_dir):
        assert separator.seconds_ready(make_song(songs_dir)) == 0


def write_partial(separator: VocalSeparator, seconds: float) -> None:
    os.makedirs(stems_dir(separator._songs_dir), exist_ok=True)
    with open(partial_path(separator), "wb") as f:
        f.write(b"\0" * int(PCM_BYTES_PER_SECOND * seconds))


class TestVocalSpan:
    @pytest.fixture
    def song(self, separator, songs_dir):
        os.makedirs(stems_dir(songs_dir))
        return make_song(songs_dir)

    def test_unknown_until_there_is_singing(self, separator, song):
        assert separator.vocal_span(song) == (None, None)
        write_span(separator, "null\nnull\n")
        assert separator.vocal_span(song) == (None, None)

    def test_the_start_is_known_before_the_end(self, separator, song):
        write_span(separator, "null\n[12.5, 17.0]\n[12.5, 2")
        assert separator.vocal_span(song) == (12.5, None)

    def test_both_once_separated(self, separator, song):
        write_cache(separator, song, span=[12.5, 201.0])
        assert separator.vocal_span(song) == (12.5, 201.0)

    def test_deleted_with_the_song(self, separator, song, songs_dir):
        write_cache(separator, song, span=[12.5, 201.0])
        separator.remove_cached(song)
        assert os.listdir(stems_dir(songs_dir)) == []

    def test_says_when_the_start_is_found(self, separator, song, events):
        separator._current = song
        write_span(separator, "null\n")
        found = []
        events.on("vocal_span_changed", found.append)
        polls = iter([1, 2, 3])

        def poll(_seconds):
            write_span(separator, "[12.5, 17.0]\n")
            next(polls)

        with patch("pikaraoke.lib.vocal_separator.sleep", side_effect=poll):
            with pytest.raises(StopIteration):
                separator._track_progress(song, partial_path(separator))
        assert found == [song]


class TestSeparationRate:
    @staticmethod
    def _separating(separator, songs_dir, samples, now):
        song = make_song(songs_dir)
        separator._current = song
        separator._progress.extend(samples)
        patcher = patch("pikaraoke.lib.vocal_separator.time.monotonic", return_value=now)
        return song, patcher

    def test_seconds_separated_per_second_up_to_now(self, separator, songs_dir):
        song, clock = self._separating(separator, songs_dir, [(100, 6), (106, 18)], now=112)
        with clock:
            assert separator.separation_rate(song) == 1.0

    def test_a_stalled_separation_reads_as_slowing_down(self, separator, songs_dir):
        song, clock = self._separating(separator, songs_dir, [(100, 6), (106, 18)], now=124)
        with clock:
            assert separator.separation_rate(song) == 0.5

    def test_unknown_until_long_enough_to_judge(self, separator, songs_dir):
        song, clock = self._separating(separator, songs_dir, [(100, 6), (103, 12)], now=104)
        with clock:
            assert separator.separation_rate(song) is None

    def test_unknown_for_a_song_not_separating(self, separator, songs_dir):
        _song, clock = self._separating(separator, songs_dir, [(100, 6), (106, 18)], now=112)
        with clock:
            assert separator.separation_rate(make_song(songs_dir, "B---bbbbbbbbbbb.mp4")) is None

    def test_progress_notes_only_growth(self, separator, songs_dir):
        separator._current = make_song(songs_dir)
        write_partial(separator, 6)
        # The track grows to 12s, then doesn't grow by the next poll.
        sizes = iter([12, 12])

        def poll(_seconds):
            seconds = next(sizes, None)
            if seconds is None:
                raise StopIteration
            write_partial(separator, seconds)

        with patch("pikaraoke.lib.vocal_separator.sleep", side_effect=poll):
            with pytest.raises(StopIteration):
                separator._track_progress(separator._current, partial_path(separator))

        assert [seconds for _t, seconds in separator._progress] == [6, 12]


class TestSecondsUntilVocalsOff:
    """Whether the vocals-off track can be switched to without the song catching it up."""

    @staticmethod
    def _separating(separator, songs_dir, ready, rate):
        song = make_song(songs_dir)
        separator._current = song
        write_partial(separator, ready)
        return song, patch.object(separator, "separation_rate", return_value=rate)

    def test_now_for_a_separated_song(self, separator, songs_dir):
        song = make_song(songs_dir)
        write_cache(separator, song)
        assert separator.seconds_until_vocals_off(song, 100, 200) == 0

    def test_now_once_far_enough_ahead_and_fast_enough(self, separator, songs_dir):
        song, rate = self._separating(separator, songs_dir, ready=60, rate=3)
        with rate:
            assert separator.seconds_until_vocals_off(song, 30, 200) == 0

    def test_too_early_to_tell_before_the_speed_is_known(self, separator, songs_dir):
        song, rate = self._separating(separator, songs_dir, ready=12, rate=None)
        with rate:
            assert separator.seconds_until_vocals_off(song, 2, 200) == math.inf

    def test_estimates_the_wait_while_still_catching_up(self, separator, songs_dir):
        """At 3x it gains two seconds on the song every second it runs."""
        song, rate = self._separating(separator, songs_dir, ready=20, rate=3)
        with rate:
            wait = separator.seconds_until_vocals_off(song, 15, 200)
        assert wait == (VOCALS_OFF_MARGIN_SECONDS - 5) / 2

    def test_never_when_the_song_would_catch_up_before_separation_ends(self, separator, songs_dir):
        """Ahead now, but separating slower than the song plays: the player would run
        into the end of the track partway through and freeze."""
        song, rate = self._separating(separator, songs_dir, ready=60, rate=0.8)
        with rate:
            assert separator.seconds_until_vocals_off(song, 20, 240) is None

    def test_slower_than_the_song_is_fine_when_it_finishes_first(self, separator, songs_dir):
        song, rate = self._separating(separator, songs_dir, ready=200, rate=0.8)
        with rate:
            assert separator.seconds_until_vocals_off(song, 100, 240) == 0

    def test_too_early_to_tell_for_a_song_waiting_its_turn(self, separator, songs_dir):
        song = make_song(songs_dir)
        separator._pending.append(song)
        assert separator.seconds_until_vocals_off(song, 0, 200) == math.inf

    def test_never_for_a_song_no_longer_being_separated(self, separator, songs_dir):
        assert separator.seconds_until_vocals_off(make_song(songs_dir), 0, 200) is None


class TestWaitForHeadStart:
    def test_returns_once_enough_is_separated(self, separator, songs_dir):
        song = make_song(songs_dir)
        separator._current = song
        with patch.object(separator, "seconds_ready", side_effect=[2, 9, 16]):
            with patch("pikaraoke.lib.vocal_separator.sleep"):
                assert separator.wait_for_head_start(song, seconds=15) is True

    def test_gives_up_when_separation_ends_without_a_track(self, separator, songs_dir):
        """It isn't separating, isn't queued and isn't cached: it failed, so don't hang."""
        song = make_song(songs_dir)
        with patch.object(separator, "prioritize"):
            with patch("pikaraoke.lib.vocal_separator.sleep") as slept:
                assert separator.wait_for_head_start(song) is False
        slept.assert_not_called()

    def test_puts_the_song_first_in_line(self, separator, songs_dir):
        song = make_song(songs_dir)
        write_cache(separator, song)
        with patch.object(separator, "prioritize") as prioritized:
            separator.wait_for_head_start(song)
        prioritized.assert_called_once_with(song)


class TestSeparate:
    @staticmethod
    def fake_separator(pcm: bytes = b"raw-backing-track", returncode: int = 0):
        """A Popen stand-in that writes `pcm` where the separator writes its output."""
        calls = []

        def popen(cmd, **kwargs):
            calls.append(cmd)
            if returncode == 0:
                with open(cmd[4], "wb") as f:
                    f.write(pcm)
            process = MagicMock()
            process.communicate.return_value = ("" if returncode == 0 else "boom", None)
            process.returncode = returncode
            return process

        return popen, calls

    @staticmethod
    def run_next(separator, song, popen):
        separator._pending = [song]
        with patch("pikaraoke.lib.vocal_separator.subprocess.Popen", side_effect=popen):
            with patch("pikaraoke.lib.vocal_separator.lower_priority"):
                separator._separate_next()

    def test_skips_a_song_cached_since_it_was_queued(self, separator, songs_dir):
        song = make_song(songs_dir)
        write_cache(separator, song, span=[10, 200])
        popen, calls = self.fake_separator()
        self.run_next(separator, song, popen)
        assert calls == []

    def test_only_measures_a_cached_song_without_a_vocal_span(self, separator, songs_dir, events):
        song = make_song(songs_dir)
        track = write_cache(separator, song)
        changed = []
        events.on("vocal_span_changed", changed.append)
        popen, calls = self.fake_separator()
        self.run_next(separator, song, popen)
        assert len(calls) == 1 and calls[0][3:6] == ["--measure", song, track]
        assert changed == [song]

    def test_caches_what_the_separator_produced(self, separator, songs_dir, events):
        song = make_song(songs_dir)
        separated = []
        events.on("vocals_separated", lambda path, track: separated.append((path, track)))
        popen, _calls = self.fake_separator()

        def fake_encode(pcm_path, flac_path):
            with open(pcm_path, "rb") as f:
                assert f.read() == b"raw-backing-track"
            with open(flac_path, "wb") as f:
                f.write(b"backing-track")
            return True

        with patch("pikaraoke.lib.vocal_separator._encode_flac", fake_encode):
            self.run_next(separator, song, popen)

        track = separator.cached_track(song)
        with open(track, "rb") as f:
            assert f.read() == b"backing-track"
        assert separated == [(song, track)]

    def test_writes_the_partial_track_where_readers_follow_it(self, separator, songs_dir):
        song = make_song(songs_dir)
        popen, calls = self.fake_separator(returncode=1)
        self.run_next(separator, song, popen)
        assert calls[0][4] == partial_path(separator)

    def test_announces_the_start_so_the_vocals_button_can_switch_on(
        self, separator, songs_dir, events
    ):
        song = make_song(songs_dir)
        started = []
        events.on("vocals_separating", started.append)
        popen, _calls = self.fake_separator(returncode=1)
        self.run_next(separator, song, popen)
        assert started == [song]

    def test_nothing_is_cached_when_separation_fails(self, separator, songs_dir):
        song = make_song(songs_dir)
        popen, _calls = self.fake_separator(returncode=1)
        self.run_next(separator, song, popen)
        assert separator.cached_track(song) is None

    def test_an_interrupted_separation_is_not_cached(self, separator, songs_dir):
        """It was cut short to make way for the song about to play, and starts over later."""
        song = make_song(songs_dir)
        popen, _calls = self.fake_separator(returncode=-15)

        def interrupted(cmd, **kwargs):
            separator._interrupted = True
            return popen(cmd, **kwargs)

        with patch("pikaraoke.lib.vocal_separator._encode_flac") as encode:
            self.run_next(separator, song, interrupted)
        encode.assert_not_called()

    def test_runs_the_separator_in_its_own_process(self, separator, songs_dir):
        """In-process, its number crunching would stall the web server between chunks."""
        song = make_song(songs_dir)
        popen, calls = self.fake_separator(returncode=1)
        separator._pending = [song]
        with patch("pikaraoke.lib.vocal_separator.subprocess.Popen", side_effect=popen):
            with patch("pikaraoke.lib.vocal_separator.lower_priority") as lowered:
                with patch(
                    "pikaraoke.lib.vocal_separator.get_data_directory", return_value="/data"
                ):
                    separator._separate_next()

        cmd = calls[0]
        assert cmd[1:4] == ["-m", "pikaraoke.lib.mdx", song]
        assert cmd[cmd.index("--model-dir") + 1] == os.path.join("/data", "models")
        lowered.assert_called_once()

    def test_the_worker_is_free_again_afterwards(self, separator, songs_dir):
        song = make_song(songs_dir)
        popen, _calls = self.fake_separator(returncode=1)
        self.run_next(separator, song, popen)
        assert separator._current is None
        assert separator.partial_track(song) is None


class TestProfile:
    PROFILE = {"device": "cpu", "threads": 4, "speed": 3.0, "head_start_seconds": 6.5}

    @staticmethod
    def _separator(events, preferences, songs_dir, path):
        return VocalSeparator(events, preferences, songs_dir, profile_path=str(path))

    def test_none_before_any_benchmark(self, separator):
        assert separator.profile is None

    def test_a_saved_profile_is_read_back_by_the_next_start(
        self, events, preferences, songs_dir, tmp_path
    ):
        path = tmp_path / "profile.json"
        self._separator(events, preferences, songs_dir, path)._save_profile(self.PROFILE)
        assert self._separator(events, preferences, songs_dir, path).profile == self.PROFILE

    @pytest.mark.parametrize("content", ["not json", '{"device": "cpu"}'])
    def test_an_unusable_profile_counts_as_none(
        self, events, preferences, songs_dir, tmp_path, content
    ):
        path = tmp_path / "profile.json"
        path.write_text(content)
        assert self._separator(events, preferences, songs_dir, path).profile is None

    def test_separation_runs_with_the_profiles_setup(self, separator, songs_dir):
        separator._profile = dict(self.PROFILE, device="gpu")
        song = make_song(songs_dir)
        popen, calls = TestSeparate.fake_separator(returncode=1)
        TestSeparate.run_next(separator, song, popen)
        cmd = calls[0]
        assert cmd[cmd.index("--device") + 1] == "gpu"
        assert cmd[cmd.index("--threads") + 1] == "4"

    def test_a_finished_separation_is_averaged_into_the_remembered_speed(self, separator):
        separator._profile = dict(self.PROFILE)
        separator._remember_speed(50, 10)
        assert separator.profile["speed"] == 4.0

    def test_remembered_speed_stands_in_until_the_songs_own_is_known(self, separator, songs_dir):
        """Discounted, since other work can make this song slower than the last."""
        separator._profile = dict(self.PROFILE)
        song = make_song(songs_dir)
        separator._current = song
        assert separator.separation_rate(song) == pytest.approx(3.0 * 0.8)

    def test_a_legacy_mp3_track_is_still_used(self, separator, songs_dir):
        """Songs separated before the switch to FLAC aren't separated again."""
        song = make_song(songs_dir)
        track = write_cache(separator, song, suffix=".no_vocals.mp3")
        assert separator.cached_track(song) == track


class TestBenchmark:
    RESULT = {"device": "cpu", "threads": 4, "speed": 3.0, "head_start_seconds": 6.5}

    @staticmethod
    def _popen(stdout):
        process = MagicMock()
        process.communicate.return_value = (stdout, "")
        process.returncode = 0
        return MagicMock(return_value=process)

    def _run(self, separator, stdout, song=None):
        popen = self._popen(stdout)
        result = MagicMock()
        with patch("pikaraoke.lib.vocal_separator.subprocess.Popen", popen):
            with patch("pikaraoke.lib.vocal_separator.lower_priority"):
                separator._run_benchmark(song, 12, result)
        return popen.call_args.args[0], result.set.call_args.args[0]

    def test_keeps_what_the_benchmark_found(self, separator):
        cmd, found = self._run(separator, "Downloading\n" + json.dumps(self.RESULT))
        assert found["speed"] == 3.0
        assert separator.profile == found
        assert cmd[1:4] == ["-m", "pikaraoke.lib.mdx", "--benchmark"]
        assert cmd[cmd.index("--seconds") + 1] == "12"

    def test_times_the_song_it_is_given(self, separator, songs_dir):
        song = make_song(songs_dir)
        cmd, _found = self._run(separator, json.dumps(self.RESULT), song)
        assert cmd[4] == song

    def test_a_failed_benchmark_changes_nothing(self, separator):
        _cmd, found = self._run(separator, "")
        assert found is None
        assert separator.profile is None

    def test_the_worker_benchmarks_before_the_first_separation(self, separator, songs_dir):
        separator._pending = [make_song(songs_dir)]
        order = []
        with patch.object(
            separator, "_run_benchmark", side_effect=lambda *a: order.append("benchmark")
        ):
            with patch.object(separator, "_separate_next", side_effect=StopIteration):
                with pytest.raises(StopIteration):
                    separator._process_queue()
        assert order == ["benchmark"]

    def test_an_asked_for_benchmark_goes_ahead_of_waiting_songs(self, separator, songs_dir):
        separator._profile = dict(self.RESULT)
        separator._pending = [make_song(songs_dir)]
        result = separator.benchmark("/songs/test.mp4")
        ran = []

        def run(song, seconds, res):
            ran.append(song)
            assert res is result

        with patch.object(separator, "_run_benchmark", side_effect=run):
            with patch.object(separator, "_separate_next", side_effect=StopIteration):
                with pytest.raises(StopIteration):
                    separator._process_queue()
        assert ran == ["/songs/test.mp4"]


class TestSweepPartials:
    def test_deletes_partial_tracks_no_longer_being_written(self, separator, songs_dir):
        separating = make_song(songs_dir)
        separator._current = separating
        directory = stems_dir(separator._songs_dir)
        os.makedirs(directory)
        for name in (
            "dQw4w9WgXcQ.partial.pcm",
            "aaaaaaaaaaa.partial.pcm",
            "bbbbbbbbbbb.no_vocals.mp3",
        ):
            with open(os.path.join(directory, name), "wb") as f:
                f.write(b"x")

        separator._sweep_partials()

        assert sorted(os.listdir(directory)) == [
            "bbbbbbbbbbb.no_vocals.mp3",
            "dQw4w9WgXcQ.partial.pcm",
        ]


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs a real ffmpeg")
class TestEncodeFlac:
    def test_encoded_track_decodes_to_exactly_the_source(self, tmp_path):
        """Lossless and sample-aligned, so the vocals-off tracks rendered from it line
        up with the original and lose nothing."""
        pcm = str(tmp_path / "in.pcm")
        flac = str(tmp_path / "out.flac")
        subprocess.run(
            ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=d=3:r=44100"]
            + ["-ac", "2", "-f", "s16le", pcm],
            check=True,
        )
        assert _encode_flac(pcm, flac)

        decoded = subprocess.run(
            ["ffmpeg", "-v", "error", "-i", flac, "-f", "s16le", "-ac", "2", "-"],
            capture_output=True,
            check=True,
        ).stdout
        with open(pcm, "rb") as f:
            assert decoded == f.read()

    def test_reports_failure_for_a_missing_input(self, tmp_path):
        assert not _encode_flac(str(tmp_path / "missing.pcm"), str(tmp_path / "out.flac"))
