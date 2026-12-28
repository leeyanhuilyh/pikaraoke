"""Tests for how Karaoke drives vocal separation around queueing and playback."""

import math
import threading
from functools import partial
from unittest.mock import MagicMock, patch

import pytest

from pikaraoke.karaoke import Karaoke, benchmark_summary

SONG = "/songs/Artist - Song---dQw4w9WgXcQ.mp4"


@pytest.fixture
def karaoke():
    """A stand-in carrying only what the separation methods touch."""
    k = MagicMock()
    k.separating_title = None
    k.song_manager.display_name_from_path.return_value = "Artist - Song"
    k.vocal_separator.cached_track.return_value = None
    return k


class TestSeparateQueuedSong:
    @pytest.mark.parametrize("mode", ["background", "before_play"])
    def test_queues_an_uncached_song(self, karaoke, mode):
        karaoke.vocal_separator.mode = mode
        Karaoke.separate_queued_song(karaoke, SONG)
        karaoke.vocal_separator.queue_separation.assert_called_once_with(SONG)

    def test_does_nothing_when_off(self, karaoke):
        karaoke.vocal_separator.mode = "off"
        Karaoke.separate_queued_song(karaoke, SONG)
        karaoke.vocal_separator.queue_separation.assert_not_called()


class TestPrepareVocals:
    def test_does_nothing_when_off(self, karaoke):
        karaoke.vocal_separator.mode = "off"
        Karaoke.prepare_vocals(karaoke, SONG)
        karaoke.vocal_separator.prioritize.assert_not_called()

    def test_does_nothing_for_a_song_already_separated(self, karaoke):
        karaoke.vocal_separator.mode = "before_play"
        karaoke.vocal_separator.cached_track.return_value = "/songs/.stems/x.no_vocals.mp3"
        Karaoke.prepare_vocals(karaoke, SONG)
        karaoke.vocal_separator.prioritize.assert_not_called()
        karaoke.vocal_separator.wait_for_head_start.assert_not_called()

    def test_background_mode_waits_briefly_for_vocals_off_and_shows_why(self, karaoke):
        """Its vocals-off track has to keep ahead of playback, so no other song goes
        first, and the song waits for vocals off to be ready from its first bar."""
        karaoke.vocal_separator.mode = "background"
        shown = []
        karaoke._wait_for_vocals_off.side_effect = lambda path: shown.append(
            karaoke.separating_title
        )

        Karaoke.prepare_vocals(karaoke, SONG)

        karaoke.vocal_separator.prioritize.assert_called_once_with(SONG)
        karaoke._wait_for_vocals_off.assert_called_once_with(SONG)
        karaoke.vocal_separator.wait_for_head_start.assert_not_called()
        assert shown == ["Artist - Song"]
        assert karaoke.separating_title is None

    def test_before_play_waits_for_a_head_start_and_shows_why(self, karaoke):
        karaoke.vocal_separator.mode = "before_play"
        shown = []
        karaoke.vocal_separator.wait_for_head_start.side_effect = lambda path: shown.append(
            karaoke.separating_title
        )

        Karaoke.prepare_vocals(karaoke, SONG)

        karaoke.vocal_separator.prioritize.assert_called_once_with(SONG)
        assert shown == ["Artist - Song"]
        assert karaoke.separating_title is None
        # Once to show the message, once to take it down.
        assert karaoke.update_now_playing_socket.call_count == 2

    def test_clears_the_message_even_if_waiting_fails(self, karaoke):
        """A stuck message on the splash screen would outlive the failed song."""
        karaoke.vocal_separator.mode = "before_play"
        karaoke.vocal_separator.wait_for_head_start.side_effect = RuntimeError("boom")

        with pytest.raises(RuntimeError):
            Karaoke.prepare_vocals(karaoke, SONG)

        assert karaoke.separating_title is None


class TestWaitForVocalsOff:
    @pytest.fixture(autouse=True)
    def no_probe(self):
        with patch("pikaraoke.karaoke.get_media_duration", return_value=240):
            with patch("pikaraoke.karaoke.time.sleep"):
                yield

    def test_returns_once_vocals_off_is_ready(self, karaoke):
        karaoke.vocal_separator.seconds_until_vocals_off.side_effect = [math.inf, 3.0, 0.0]
        Karaoke._wait_for_vocals_off(karaoke, SONG)
        assert karaoke.vocal_separator.seconds_until_vocals_off.call_count == 3
        karaoke.vocal_separator.seconds_until_vocals_off.assert_called_with(SONG, 0, 240)

    def test_does_not_wait_on_a_computer_too_slow_to_keep_up(self, karaoke):
        karaoke.vocal_separator.seconds_until_vocals_off.return_value = None
        Karaoke._wait_for_vocals_off(karaoke, SONG)
        assert karaoke.vocal_separator.seconds_until_vocals_off.call_count == 1

    def test_gives_up_after_the_longest_pause(self, karaoke):
        karaoke.vocal_separator.seconds_until_vocals_off.return_value = 5.0
        clock = iter(range(0, 1000, 5))
        with patch("pikaraoke.karaoke.time.monotonic", side_effect=lambda: next(clock)):
            Karaoke._wait_for_vocals_off(karaoke, SONG)
        # 20 s at 5 s a look, after the deadline is set.
        assert karaoke.vocal_separator.seconds_until_vocals_off.call_count == 3


class TestSeparateNextSong:
    def test_the_pause_before_a_song_starts_its_separation(self, karaoke):
        karaoke.vocal_separator.mode = "background"
        karaoke.queue_manager.queue = [{"file": SONG}, {"file": "/songs/other.mp4"}]
        Karaoke.separate_next_song(karaoke)
        karaoke.vocal_separator.prioritize.assert_called_once_with(SONG)

    def test_nothing_when_separation_is_off_or_the_queue_is_empty(self, karaoke):
        karaoke.queue_manager.queue = []
        Karaoke.separate_next_song(karaoke)
        karaoke.vocal_separator.mode = "off"
        karaoke.queue_manager.queue = [{"file": SONG}]
        Karaoke.separate_next_song(karaoke)
        karaoke.vocal_separator.prioritize.assert_not_called()


class TestBenchmarkMode:
    PROFILE = {"device": "gpu", "threads": 4, "speed": 3.2, "head_start_seconds": 6.1}

    @pytest.fixture
    def karaoke(self):
        k = MagicMock()
        k.benchmarking = False
        k.download_path = "/songs"
        k.song_manager.songs.find_by_id.return_value = SONG
        k.vocal_separator.benchmark.return_value.get.return_value = self.PROFILE
        k.download_manager.download_errors = []
        _bind(k, "_benchmark_song", "_benchmark_download_errors")
        return k

    def test_times_separation_on_the_test_song_then_plays_it(self, karaoke):
        Karaoke._benchmark(karaoke)

        karaoke.song_manager.songs.find_by_id.assert_called_with("/songs", "_PpoLowlXzE")
        karaoke.vocal_separator.benchmark.assert_called_once_with(SONG)
        # Played from scratch, so the pause and vocals off show this computer for real.
        karaoke.vocal_separator.remove_cached.assert_called_once_with(SONG)
        karaoke.queue_manager.enqueue.assert_called_once_with(SONG, "Benchmark")
        assert karaoke.log_and_send.call_args.args[1] == "success"
        assert karaoke.benchmarking is False

    def test_downloads_the_test_song_when_it_is_missing(self, karaoke):
        karaoke.song_manager.songs.find_by_id.side_effect = [None, None, SONG]
        with patch("pikaraoke.karaoke.time.sleep"):
            assert Karaoke._benchmark_song(karaoke) == SONG
        url = karaoke.download_manager.queue_download.call_args.args[0]
        assert url == "https://www.youtube.com/watch?v=_PpoLowlXzE"

    def test_stops_waiting_once_the_download_has_failed(self, karaoke):
        karaoke.song_manager.songs.find_by_id.return_value = None
        errors = karaoke.download_manager.download_errors

        def fail(*_args):
            errors.append({"url": "https://www.youtube.com/watch?v=_PpoLowlXzE"})

        karaoke.download_manager.queue_download.side_effect = fail
        with patch("pikaraoke.karaoke.time.sleep"):
            assert Karaoke._benchmark_song(karaoke) is None

    def test_a_failed_benchmark_plays_nothing(self, karaoke):
        karaoke.vocal_separator.benchmark.return_value.get.return_value = None
        Karaoke._benchmark(karaoke)
        karaoke.queue_manager.enqueue.assert_not_called()
        assert karaoke.log_and_send.call_args.args[1] == "danger"

    def test_only_one_at_a_time(self, karaoke):
        karaoke.benchmarking = True
        assert Karaoke.run_benchmark(karaoke) is False

    def test_summary_gives_the_speed_and_the_pause(self):
        text = benchmark_summary(self.PROFILE)
        assert "3.2x" in text and "graphics chip" in text and "7 seconds" in text

    def test_summary_says_when_the_computer_is_too_slow(self):
        text = benchmark_summary(dict(self.PROFILE, device="cpu", speed=0.4))
        assert "too slow" in text and "CPU" in text


def _bind(k, *names):
    """Run these Karaoke methods for real on the stand-in, so they can call each other."""
    for name in names:
        setattr(k, name, partial(getattr(Karaoke, name), k))


class TestSetVocals:
    @pytest.fixture
    def karaoke(self):
        k = MagicMock()
        k._vocals_off_request = None
        k.playback_controller.now_playing_transpose = 2
        k.playback_controller.can_switch_vocals.return_value = True
        k.playback_controller.prepare_switch.return_value = True
        k.playback_controller.vocals_off_wait.return_value = 0.0
        _bind(
            k,
            "_switch_vocals",
            "_refuse_vocals_switch",
            "_refuse_vocals_off_too_slow",
            "_cancel_vocals_off_request",
        )
        return k

    def test_switches_vocals_off_at_the_current_pitch(self, karaoke):
        assert Karaoke.set_vocals(karaoke, False) is True

        karaoke.playback_controller.prepare_switch.assert_called_once_with(2, False)
        assert karaoke.playback_controller.now_playing_vocals is False

    def test_tells_the_players_so_the_splash_switches_track(self, karaoke):
        Karaoke.set_vocals(karaoke, False)

        karaoke.events.emit.assert_called_with("now_playing_update")

    def test_refuses_when_the_song_cannot_switch_yet(self, karaoke):
        """Before its vocals are separated: the state must not flip to one nothing plays."""
        karaoke.playback_controller.can_switch_vocals.return_value = False
        karaoke.playback_controller.now_playing_vocals = True

        assert Karaoke.set_vocals(karaoke, False) is False

        assert karaoke.playback_controller.now_playing_vocals is True
        karaoke.playback_controller.prepare_switch.assert_not_called()
        karaoke.events.emit.assert_not_called()

    def test_refuses_while_the_vocals_off_track_is_still_catching_up(self, karaoke):
        """Separation can still be behind the playhead early in a song; switching to a
        track with nothing there yet would stall the player."""
        karaoke.playback_controller.prepare_switch.return_value = False
        karaoke.playback_controller.now_playing_vocals = True

        assert Karaoke.set_vocals(karaoke, False) is False

        assert karaoke.playback_controller.now_playing_vocals is True
        karaoke.events.emit.assert_not_called()

    @pytest.mark.parametrize(
        "wait, waits_for", [(12.0, 12.0), (math.inf, math.inf), (None, math.inf)]
    )
    def test_waits_while_separation_gets_far_enough_ahead(self, karaoke, wait, waits_for):
        """Even one that looks too slow right now: its speed is still settling."""
        karaoke.playback_controller.vocals_off_wait.return_value = wait
        karaoke.playback_controller.now_playing_vocals = True

        assert Karaoke.set_vocals(karaoke, False) is False

        karaoke._switch_vocals_off_when_ready.assert_called_once_with(waits_for)
        karaoke.playback_controller.prepare_switch.assert_not_called()
        assert karaoke.playback_controller.now_playing_vocals is True

    def test_turning_vocals_on_needs_no_wait(self, karaoke):
        karaoke.playback_controller.vocals_off_wait.return_value = None

        assert Karaoke.set_vocals(karaoke, True) is True

        karaoke.playback_controller.prepare_switch.assert_called_once_with(2, True)

    def test_a_new_press_cancels_a_waiting_vocals_off(self, karaoke):
        waiting = threading.Event()
        karaoke._vocals_off_request = waiting

        Karaoke.set_vocals(karaoke, True)

        assert waiting.is_set()
        assert karaoke._vocals_off_request is None


class TestAwaitVocalsOff:
    """The wait behind a vocals-off press made before separation was far enough ahead."""

    @pytest.fixture
    def karaoke(self):
        k = MagicMock()
        k.playback_controller.now_playing_url = "/stream/1.m3u8"
        _bind(k, "_refuse_vocals_off_too_slow")
        return k

    @staticmethod
    def _run(karaoke, cancel=None):
        cancel = cancel or threading.Event()
        karaoke._vocals_off_request = cancel
        with patch("pikaraoke.karaoke.VOCALS_OFF_POLL_SECONDS", 0):
            Karaoke._await_vocals_off(karaoke, cancel, "/stream/1.m3u8")

    def test_switches_once_separation_is_far_enough_ahead(self, karaoke):
        karaoke.playback_controller.vocals_off_wait.side_effect = [math.inf, 4.0, 0.0]

        self._run(karaoke)

        karaoke._switch_vocals.assert_called_once_with(False)
        assert karaoke._vocals_off_request is None

    def test_gives_up_once_separation_stays_too_slow(self, karaoke):
        karaoke.playback_controller.vocals_off_wait.return_value = None
        clock = iter(range(0, 1000, 5))

        with patch("pikaraoke.karaoke.time.monotonic", side_effect=lambda: next(clock)):
            self._run(karaoke)

        karaoke._switch_vocals.assert_not_called()
        assert karaoke.log_and_send.call_args.args[1] == "danger"
        assert karaoke._vocals_off_request is None

    def test_a_moment_of_looking_too_slow_does_not_give_up(self, karaoke):
        karaoke.playback_controller.vocals_off_wait.side_effect = [None, None, 8.0, None, 0.0]
        clock = iter(range(0, 1000, 15))

        with patch("pikaraoke.karaoke.time.monotonic", side_effect=lambda: next(clock)):
            self._run(karaoke)

        karaoke._switch_vocals.assert_called_once_with(False)

    def test_drops_the_request_when_the_song_changes(self, karaoke):
        karaoke.playback_controller.vocals_off_wait.return_value = 0.0
        karaoke.playback_controller.now_playing_url = "/stream/2.m3u8"

        self._run(karaoke)

        karaoke._switch_vocals.assert_not_called()

    def test_stops_when_cancelled(self, karaoke):
        cancel = threading.Event()
        cancel.set()

        self._run(karaoke, cancel)

        karaoke.playback_controller.vocals_off_wait.assert_not_called()
        karaoke._switch_vocals.assert_not_called()
