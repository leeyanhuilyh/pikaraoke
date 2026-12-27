"""Unit tests for playback_controller module."""

from unittest.mock import MagicMock, patch

import pytest

from pikaraoke.lib.events import EventSystem
from pikaraoke.lib.playback_controller import PlaybackController, PlaybackResult
from pikaraoke.lib.preference_manager import PreferenceManager


@pytest.fixture
def test_prefs():
    """Create a PreferenceManager for testing."""
    return PreferenceManager("/nonexistent/test_config.ini")


class TestPlaybackResult:
    """Tests for PlaybackResult dataclass."""

    def test_success_result(self):
        """Test successful playback result."""
        result = PlaybackResult(
            success=True,
            stream_url="/stream/123.m3u8",
            subtitle_url="/subtitle/123",
            duration=180,
        )

        assert result.success is True
        assert result.stream_url == "/stream/123.m3u8"
        assert result.subtitle_url == "/subtitle/123"
        assert result.duration == 180
        assert result.error is None

    def test_failure_result(self):
        """Test failed playback result."""
        result = PlaybackResult(success=False, error="File not found")

        assert result.success is False
        assert result.error == "File not found"
        assert result.stream_url is None
        assert result.subtitle_url is None
        assert result.duration is None


class TestPlaybackControllerInit:
    """Tests for PlaybackController initialization."""

    def test_init_sets_attributes(self, test_prefs):
        """Test that init sets expected attributes."""
        events = EventSystem()
        filename_fn = lambda x, remove_youtube_id=True: x

        pc = PlaybackController(test_prefs, events, filename_fn)

        assert pc.preferences == test_prefs
        assert pc.events == events
        assert pc.filename_from_path == filename_fn
        assert pc.now_playing is None
        assert pc.now_playing_filename is None
        assert pc.now_playing_user is None
        assert pc.is_paused is True
        assert pc.is_playing is False


class TestPlaybackControllerPlayFile:
    """Tests for PlaybackController.play_file method."""

    @patch("pikaraoke.lib.playback_controller.os.path.isfile", return_value=True)
    @patch("pikaraoke.lib.playback_controller.time.sleep")
    def test_play_file_success(self, mock_sleep, mock_isfile, test_prefs):
        """Test successful playback."""
        events = EventSystem()
        filename_fn = lambda x, remove_youtube_id=True: "Test Song"

        pc = PlaybackController(test_prefs, events, filename_fn)

        # Mock StreamManager.play_file to return success
        mock_result = PlaybackResult(
            success=True,
            stream_url="/stream/123.m3u8",
            subtitle_url=None,
            duration=180,
        )
        pc.stream_manager.play_file = MagicMock(return_value=mock_result)

        # Simulate client connecting
        pc.is_playing = True

        result = pc.play_file("/songs/test.mp4", "TestUser", semitones=2)

        assert result.success is True
        assert pc.now_playing == "Test Song"
        assert pc.now_playing_filename == "/songs/test.mp4"
        assert pc.now_playing_user == "TestUser"
        assert pc.now_playing_transpose == 2
        assert pc.now_playing_duration == 180
        assert pc.is_paused is False

    @patch("pikaraoke.lib.playback_controller.os.path.isfile", return_value=True)
    @patch("pikaraoke.lib.playback_controller.time.sleep")
    @patch("flask_babel._", side_effect=lambda x: x)
    def test_play_file_timeout(self, mock_gettext, mock_sleep, mock_isfile, test_prefs):
        """Test playback timeout when client never connects."""
        events = EventSystem()
        filename_fn = lambda x, remove_youtube_id=True: "Test Song"

        pc = PlaybackController(test_prefs, events, filename_fn)

        # Mock StreamManager.play_file to return success
        mock_result = PlaybackResult(
            success=True,
            stream_url="/stream/123.m3u8",
            subtitle_url=None,
            duration=180,
        )
        pc.stream_manager.play_file = MagicMock(return_value=mock_result)
        pc.stream_manager.kill_ffmpeg = MagicMock()

        # Client never connects (is_playing stays False)
        result = pc.play_file("/songs/test.mp4", "TestUser", semitones=0)

        assert result.success is False
        assert result.error is not None

    @patch("pikaraoke.lib.playback_controller.os.path.isfile", return_value=True)
    def test_play_file_stream_failure(self, mock_isfile, test_prefs):
        """Test playback when stream setup fails."""
        events = EventSystem()
        filename_fn = lambda x, remove_youtube_id=True: "Test Song"

        pc = PlaybackController(test_prefs, events, filename_fn)

        # Mock StreamManager.play_file to return failure
        mock_result = PlaybackResult(success=False, error="Stream error")
        pc.stream_manager.play_file = MagicMock(return_value=mock_result)

        result = pc.play_file("/songs/test.mp4", "TestUser")

        assert result.success is False
        assert result.error == "Stream error"


class TestPlaybackControllerClaim:
    """The claim is what a rename request consults, so it must outlast no window."""

    @patch("pikaraoke.lib.playback_controller.os.path.isfile", return_value=True)
    @patch("pikaraoke.lib.playback_controller.time.sleep")
    def test_claims_before_delegating_to_the_stream(self, mock_sleep, mock_isfile, test_prefs):
        """play_file sleeps through transcoding, and gevent serves renames meanwhile."""
        pc = PlaybackController(test_prefs, EventSystem(), lambda x, remove_youtube_id=True: x)
        claimed = []
        pc.stream_manager.play_file = MagicMock(
            side_effect=lambda *a: claimed.append(pc.now_playing_filename)
            or PlaybackResult(success=True, stream_url="/s.m3u8", duration=1)
        )
        pc.is_playing = True

        pc.play_file("/songs/test.mp4", "TestUser")

        assert claimed == ["/songs/test.mp4"]

    @patch("pikaraoke.lib.playback_controller.os.path.isfile", return_value=True)
    def test_a_failed_stream_releases_the_claim(self, mock_isfile, test_prefs):
        pc = PlaybackController(test_prefs, EventSystem(), lambda x, remove_youtube_id=True: x)
        pc.stream_manager.play_file = MagicMock(
            return_value=PlaybackResult(success=False, error="Stream error")
        )

        pc.play_file("/songs/test.mp4", "TestUser")

        assert pc.now_playing_filename is None

    @patch("flask_babel._", side_effect=lambda x: x)
    def test_a_missing_file_releases_the_run_loops_claim(self, mock_gettext, test_prefs):
        """The run loop claims before calling in, so this path has one to release."""
        pc = PlaybackController(test_prefs, EventSystem(), lambda x, remove_youtube_id=True: x)
        pc.claim("/nonexistent/song.mp4")

        pc.play_file("/nonexistent/song.mp4", "TestUser")

        assert pc.now_playing_filename is None


class TestPlaybackControllerMissingFile:
    """Tests for file-existence guard in play_file."""

    @patch("flask_babel._", side_effect=lambda x: x)
    def test_returns_error_for_nonexistent_file(self, mock_gettext, test_prefs):
        events = EventSystem()
        filename_fn = lambda x, remove_youtube_id=True: x

        pc = PlaybackController(test_prefs, events, filename_fn)
        pc.stream_manager.play_file = MagicMock()

        result = pc.play_file("/nonexistent/song.mp4", "TestUser")

        assert result.success is False
        assert "not found" in result.error
        pc.stream_manager.play_file.assert_not_called()

    @patch("pikaraoke.lib.playback_controller.time.sleep")
    def test_existing_file_proceeds_normally(self, mock_sleep, test_prefs, tmp_path):
        events = EventSystem()
        filename_fn = lambda x, remove_youtube_id=True: "Test Song"

        pc = PlaybackController(test_prefs, events, filename_fn)

        song = tmp_path / "song.mp4"
        song.write_text("fake")

        mock_result = PlaybackResult(success=True, stream_url="/stream/123.m3u8", duration=180)
        pc.stream_manager.play_file = MagicMock(return_value=mock_result)
        pc.is_playing = True

        result = pc.play_file(str(song), "TestUser")

        assert result.success is True
        pc.stream_manager.play_file.assert_called_once()


class TestPlaybackControllerStartSong:
    """Tests for PlaybackController.start_song method."""

    def test_start_song_sets_playing(self, test_prefs):
        """Test that start_song sets is_playing to True."""
        events = EventSystem()
        filename_fn = lambda x, remove_youtube_id=True: x

        pc = PlaybackController(test_prefs, events, filename_fn)
        pc.now_playing = "Test Song"

        pc.start_song()

        assert pc.is_playing is True


class TestPlaybackControllerEndSong:
    """Tests for PlaybackController.end_song method."""

    @patch("pikaraoke.lib.playback_controller.time.sleep")
    @patch("pikaraoke.lib.playback_controller.delete_tmp_dir")
    def test_end_song_cleans_up(self, mock_delete, mock_sleep, test_prefs):
        """Test that end_song cleans up resources."""
        events = EventSystem()
        filename_fn = lambda x, remove_youtube_id=True: x

        pc = PlaybackController(test_prefs, events, filename_fn)
        pc.now_playing = "Test Song"
        pc.is_playing = True
        pc.stream_manager.kill_ffmpeg = MagicMock()

        # Track emitted events
        emitted_reasons = []
        events.on("song_ended", lambda reason=None: emitted_reasons.append(reason))

        pc.end_song()

        assert pc.is_playing is False
        assert pc.now_playing is None
        pc.stream_manager.kill_ffmpeg.assert_called_once()
        mock_delete.assert_called_once()
        mock_sleep.assert_called_once()
        assert emitted_reasons == [None]

    @patch("pikaraoke.lib.playback_controller.time.sleep")
    @patch("pikaraoke.lib.playback_controller.delete_tmp_dir")
    def test_end_song_emits_reason(self, mock_delete, mock_sleep, test_prefs):
        """The end reason reaches listeners; play history derives 'completed' from it."""
        events = EventSystem()
        filename_fn = lambda x, remove_youtube_id=True: x

        pc = PlaybackController(test_prefs, events, filename_fn)
        pc.stream_manager.kill_ffmpeg = MagicMock()

        emitted_reasons = []
        events.on("song_ended", lambda reason=None: emitted_reasons.append(reason))

        pc.end_song(reason="complete")

        assert emitted_reasons == ["complete"]

    @patch("pikaraoke.lib.playback_controller.time.sleep")
    @patch("pikaraoke.lib.playback_controller.delete_tmp_dir")
    def test_end_song_kills_rendition_manager_when_active(
        self, mock_delete, mock_sleep, test_prefs
    ):
        """A song played via pre-rendering must tear down all its processes, not just one."""
        events = EventSystem()
        filename_fn = lambda x, remove_youtube_id=True: x

        pc = PlaybackController(test_prefs, events, filename_fn)
        pc._using_rendition_manager = True
        pc.rendition_manager.kill_all = MagicMock()
        pc.stream_manager.kill_ffmpeg = MagicMock()

        pc.end_song()

        pc.rendition_manager.kill_all.assert_called_once()
        pc.stream_manager.kill_ffmpeg.assert_not_called()


class TestPlaybackControllerSkip:
    """Tests for PlaybackController.skip method."""

    @patch("pikaraoke.lib.playback_controller.time.sleep")
    @patch("pikaraoke.lib.playback_controller.delete_tmp_dir")
    @patch("flask_babel._", side_effect=lambda x: x)
    def test_skip_when_playing(self, mock_gettext, mock_delete, mock_sleep, test_prefs):
        """Test skip when a song is playing."""
        events = EventSystem()
        filename_fn = lambda x, remove_youtube_id=True: x

        pc = PlaybackController(test_prefs, events, filename_fn)
        pc.now_playing = "Test Song"
        pc.is_playing = True
        pc.stream_manager.kill_ffmpeg = MagicMock()

        result = pc.skip(log_action=True)

        assert result is True
        assert pc.is_playing is False

    def test_skip_when_not_playing(self, test_prefs):
        """Test skip when nothing is playing."""
        events = EventSystem()
        filename_fn = lambda x, remove_youtube_id=True: x

        pc = PlaybackController(test_prefs, events, filename_fn)

        result = pc.skip()

        assert result is False


class TestPlaybackControllerPause:
    """Tests for PlaybackController.pause method."""

    @patch("flask_babel._", side_effect=lambda x: x)
    def test_pause_when_playing(self, mock_gettext, test_prefs):
        """Test pause toggles pause state."""
        events = EventSystem()
        filename_fn = lambda x, remove_youtube_id=True: x

        pc = PlaybackController(test_prefs, events, filename_fn)
        pc.is_playing = True
        pc.is_paused = False

        result = pc.pause()

        assert result is True
        assert pc.is_paused is True

        # Pause again (unpause)
        result = pc.pause()

        assert result is True
        assert pc.is_paused is False

    def test_pause_when_not_playing(self, test_prefs):
        """Test pause when nothing is playing."""
        events = EventSystem()
        filename_fn = lambda x, remove_youtube_id=True: x

        pc = PlaybackController(test_prefs, events, filename_fn)

        result = pc.pause()

        assert result is False


class TestPlaybackControllerGetNowPlaying:
    """Tests for PlaybackController.get_now_playing method."""

    def test_get_now_playing_returns_state(self, test_prefs):
        """Test that get_now_playing returns current state."""
        events = EventSystem()
        filename_fn = lambda x, remove_youtube_id=True: x

        pc = PlaybackController(test_prefs, events, filename_fn)
        pc.now_playing = "Test Song"
        pc.now_playing_user = "TestUser"
        pc.now_playing_transpose = 2
        pc.is_paused = False

        state = pc.get_now_playing()

        assert state["now_playing"] == "Test Song"
        assert state["now_playing_user"] == "TestUser"
        assert state["now_playing_transpose"] == 2
        assert state["is_paused"] is False


class TestPlaybackControllerCanFastSwitch:
    """Tests for PlaybackController.can_fast_switch."""

    def test_false_when_rendition_manager_not_active(self, test_prefs):
        events = EventSystem()
        filename_fn = lambda x, remove_youtube_id=True: x

        pc = PlaybackController(test_prefs, events, filename_fn)
        pc.rendition_manager.is_switchable = MagicMock(return_value=True)

        assert pc.can_fast_switch(2) is False

    def test_false_outside_the_declared_range(self, test_prefs):
        events = EventSystem()
        filename_fn = lambda x, remove_youtube_id=True: x

        pc = PlaybackController(test_prefs, events, filename_fn)
        pc._using_rendition_manager = True
        pc.rendition_manager.is_switchable = MagicMock(return_value=False)

        assert pc.can_fast_switch(7) is False

    def test_true_for_a_declared_pitch_that_is_not_rendered_yet(self, test_prefs):
        """An unfinished rendition is still switchable - it's in the master playlist."""
        events = EventSystem()
        filename_fn = lambda x, remove_youtube_id=True: x

        pc = PlaybackController(test_prefs, events, filename_fn)
        pc._using_rendition_manager = True
        pc.rendition_manager.is_switchable = MagicMock(return_value=True)
        pc.rendition_manager.is_rendered = MagicMock(return_value=False)

        assert pc.can_fast_switch(2) is True


class TestPlaybackControllerTeardownRace:
    """The temp directory is shared by every song. A finished song's
    teardown deleted it while the next song was already writing into it,
    failing that song's ffmpeg with "no such file"."""

    @patch("pikaraoke.lib.playback_controller.time.sleep")
    @patch("pikaraoke.lib.playback_controller.delete_tmp_dir")
    def test_teardown_runs_while_holding_the_lock(self, mock_delete, mock_sleep, test_prefs):
        pc = PlaybackController(test_prefs, EventSystem(), lambda x, remove_youtube_id=True: x)
        pc.is_playing = True
        held_during = {}
        pc.stream_manager.kill_ffmpeg = MagicMock(
            side_effect=lambda: held_during.setdefault("kill", pc._teardown_lock.locked())
        )
        mock_delete.side_effect = lambda: held_during.setdefault(
            "delete", pc._teardown_lock.locked()
        )

        pc.end_song()

        assert held_during == {"kill": True, "delete": True}
        assert not pc._teardown_lock.locked()

    def test_next_song_waits_for_the_previous_teardown(self, test_prefs, tmp_path):
        import threading

        song = tmp_path / "song.mp4"
        song.write_text("x")
        pc = PlaybackController(test_prefs, EventSystem(), lambda x, remove_youtube_id=True: x)
        started = threading.Event()
        pc.stream_manager.play_file = MagicMock(
            side_effect=lambda *a: (started.set(), PlaybackResult(success=False, error="x"))[1]
        )

        pc._teardown_lock.acquire()  # a previous song still tearing down
        worker = threading.Thread(target=pc.play_file, args=(str(song), "user"))
        worker.start()
        try:
            assert not started.wait(0.2), "next song started during teardown"
        finally:
            pc._teardown_lock.release()
        worker.join(timeout=2)

        assert started.is_set()


class TestPlaybackControllerNotePlaybackPosition:
    """Tests for the playhead feed that pitch pre-rendering paces against."""

    def test_records_position_and_feeds_the_rendition_manager(self, test_prefs):
        events = EventSystem()
        filename_fn = lambda x, remove_youtube_id=True: x

        pc = PlaybackController(test_prefs, events, filename_fn)
        pc._using_rendition_manager = True
        pc.rendition_manager.note_position = MagicMock()

        pc.note_playback_position(42.5)

        assert pc.now_playing_position == 42.5
        pc.rendition_manager.note_position.assert_called_once_with(42.5)

    def test_records_position_without_a_rendition_manager(self, test_prefs):
        """The legacy single-stream path has nothing to pace, but position is
        still what the player and the UI read."""
        events = EventSystem()
        filename_fn = lambda x, remove_youtube_id=True: x

        pc = PlaybackController(test_prefs, events, filename_fn)
        pc.rendition_manager.note_position = MagicMock()

        pc.note_playback_position(42.5)

        assert pc.now_playing_position == 42.5
        pc.rendition_manager.note_position.assert_not_called()


class TestPlaybackControllerPlayFileRenditionManager:
    """Tests for the RenditionManager branch of PlaybackController.play_file."""

    @patch("pikaraoke.lib.playback_controller.os.path.isfile", return_value=True)
    @patch("pikaraoke.lib.playback_controller.time.sleep")
    def test_uses_rendition_manager_when_enabled_and_supported(
        self, mock_sleep, mock_isfile, test_prefs
    ):
        test_prefs.set("pitch_window_semitones", 3)
        events = EventSystem()
        filename_fn = lambda x, remove_youtube_id=True: "Test Song"

        pc = PlaybackController(
            test_prefs, events, filename_fn, streaming_format="hls", is_transpose_enabled=True
        )
        mock_result = PlaybackResult(success=True, stream_url="/stream/123.m3u8", duration=180)
        pc.rendition_manager.start = MagicMock(return_value=mock_result)
        pc.stream_manager.play_file = MagicMock()
        pc.is_playing = True

        result = pc.play_file("/songs/test.mp4", "TestUser", semitones=2)

        assert result.success is True
        pc.rendition_manager.start.assert_called_once()
        pc.stream_manager.play_file.assert_not_called()
        assert pc._using_rendition_manager is True

    @patch("pikaraoke.lib.playback_controller.os.path.isfile", return_value=True)
    @patch("pikaraoke.lib.playback_controller.time.sleep")
    def test_falls_back_to_stream_manager_when_window_is_zero(
        self, mock_sleep, mock_isfile, test_prefs
    ):
        test_prefs.set("pitch_window_semitones", 0)
        events = EventSystem()
        filename_fn = lambda x, remove_youtube_id=True: "Test Song"

        pc = PlaybackController(
            test_prefs, events, filename_fn, streaming_format="hls", is_transpose_enabled=True
        )
        mock_result = PlaybackResult(success=True, stream_url="/stream/123.m3u8", duration=180)
        pc.stream_manager.play_file = MagicMock(return_value=mock_result)
        pc.rendition_manager.start = MagicMock()
        pc.is_playing = True

        result = pc.play_file("/songs/test.mp4", "TestUser", semitones=2)

        assert result.success is True
        pc.stream_manager.play_file.assert_called_once()
        pc.rendition_manager.start.assert_not_called()
        assert pc._using_rendition_manager is False

    @patch("pikaraoke.lib.playback_controller.os.path.isfile", return_value=True)
    @patch("pikaraoke.lib.playback_controller.time.sleep")
    def test_falls_back_when_rubberband_unavailable(self, mock_sleep, mock_isfile, test_prefs):
        test_prefs.set("pitch_window_semitones", 3)
        events = EventSystem()
        filename_fn = lambda x, remove_youtube_id=True: "Test Song"

        pc = PlaybackController(
            test_prefs, events, filename_fn, streaming_format="hls", is_transpose_enabled=False
        )
        mock_result = PlaybackResult(success=True, stream_url="/stream/123.m3u8", duration=180)
        pc.stream_manager.play_file = MagicMock(return_value=mock_result)
        pc.rendition_manager.start = MagicMock()
        pc.is_playing = True

        pc.play_file("/songs/test.mp4", "TestUser", semitones=2)

        pc.stream_manager.play_file.assert_called_once()
        pc.rendition_manager.start.assert_not_called()


class TestPlaybackControllerResetNowPlaying:
    """Tests for PlaybackController.reset_now_playing method."""

    def test_reset_clears_all_state(self, test_prefs):
        """Test that reset clears all now playing state."""
        events = EventSystem()
        filename_fn = lambda x, remove_youtube_id=True: x

        pc = PlaybackController(test_prefs, events, filename_fn)
        pc.now_playing = "Test Song"
        pc.now_playing_user = "TestUser"
        pc.is_playing = True
        pc.is_paused = False

        pc.reset_now_playing()

        assert pc.now_playing is None
        assert pc.now_playing_user is None
        assert pc.is_playing is False
        assert pc.is_paused is True


class TestPlaybackControllerVocals:
    """Switching a song's vocals on and off without restarting playback."""

    @staticmethod
    def _controller(test_prefs, separator=None):
        return PlaybackController(
            test_prefs,
            EventSystem(),
            lambda x, remove_youtube_id=True: x,
            vocal_separator=separator,
        )

    def test_cannot_switch_when_the_rendition_manager_is_not_active(self, test_prefs):
        pc = self._controller(test_prefs)
        pc.rendition_manager.is_switchable = MagicMock(return_value=True)
        pc.rendition_manager.no_vocals_available = MagicMock(return_value=True)

        assert pc.can_switch_vocals(False) is False

    def test_cannot_turn_vocals_off_before_the_track_is_separated(self, test_prefs):
        pc = self._controller(test_prefs)
        pc._using_rendition_manager = True
        pc.rendition_manager.is_switchable = MagicMock(return_value=True)
        pc.rendition_manager.no_vocals_available = MagicMock(return_value=False)

        assert pc.can_switch_vocals(False) is False

    def test_can_turn_vocals_off_once_the_track_exists(self, test_prefs):
        pc = self._controller(test_prefs)
        pc._using_rendition_manager = True
        pc.rendition_manager.is_switchable = MagicMock(return_value=True)
        pc.rendition_manager.no_vocals_available = MagicMock(return_value=True)

        assert pc.can_switch_vocals(False) is True

    def test_turning_vocals_back_on_never_needs_the_separated_track(self, test_prefs):
        pc = self._controller(test_prefs)
        pc._using_rendition_manager = True
        pc.rendition_manager.is_switchable = MagicMock(return_value=True)
        pc.rendition_manager.no_vocals_available = MagicMock(return_value=False)

        assert pc.can_switch_vocals(True) is True

    def test_switch_is_checked_at_the_current_pitch(self, test_prefs):
        pc = self._controller(test_prefs)
        pc._using_rendition_manager = True
        pc.now_playing_transpose = 3
        pc.rendition_manager.is_switchable = MagicMock(return_value=True)
        pc.rendition_manager.no_vocals_available = MagicMock(return_value=True)

        pc.can_switch_vocals(False)

        pc.rendition_manager.is_switchable.assert_called_with(3, False)

    def test_a_pitch_change_stays_on_the_current_vocals_state(self, test_prefs):
        """Otherwise nudging the key with vocals off would bring the singer back."""
        pc = self._controller(test_prefs)
        pc._using_rendition_manager = True
        pc.now_playing_vocals = False
        pc.rendition_manager.is_switchable = MagicMock(return_value=True)

        pc.can_fast_switch(2)

        pc.rendition_manager.is_switchable.assert_called_with(2, False)

    def test_prepare_switch_waits_at_the_playhead(self, test_prefs):
        pc = self._controller(test_prefs)
        pc._using_rendition_manager = True
        pc.now_playing_position = 42
        pc.rendition_manager.ensure_switchable = MagicMock(return_value=True)

        assert pc.prepare_switch(1, False) is True

        pc.rendition_manager.ensure_switchable.assert_called_once_with(1, False, position=42)

    def test_vocals_off_wait_is_judged_at_the_playhead(self, test_prefs):
        pc = self._controller(test_prefs)
        pc._using_rendition_manager = True
        pc.now_playing_position = 42
        pc.rendition_manager.vocals_off_wait = MagicMock(return_value=5.0)

        assert pc.vocals_off_wait() == 5.0

        pc.rendition_manager.vocals_off_wait.assert_called_once_with(42)

    def test_no_vocals_off_wait_when_the_rendition_manager_is_not_active(self, test_prefs):
        pc = self._controller(test_prefs)

        assert pc.vocals_off_wait() is None

    def test_now_playing_reports_the_state_and_whether_the_button_works(self, test_prefs):
        pc = self._controller(test_prefs)
        pc._using_rendition_manager = True
        pc.is_playing = True
        pc.rendition_manager.is_switchable = MagicMock(return_value=True)
        pc.rendition_manager.no_vocals_available = MagicMock(return_value=True)

        state = pc.get_now_playing()

        assert state["now_playing_vocals"] is True
        assert state["vocals_switchable"] is True

    def test_button_is_reported_off_when_nothing_is_playing(self, test_prefs):
        pc = self._controller(test_prefs)
        pc._using_rendition_manager = True
        pc.rendition_manager.is_switchable = MagicMock(return_value=True)
        pc.rendition_manager.no_vocals_available = MagicMock(return_value=True)

        assert pc.get_now_playing()["vocals_switchable"] is False

    def test_a_new_song_starts_with_vocals_on(self, test_prefs):
        pc = self._controller(test_prefs)
        pc.now_playing_vocals = False

        pc.reset_now_playing()

        assert pc.now_playing_vocals is True

    @patch("pikaraoke.lib.playback_controller.os.path.isfile", return_value=True)
    @patch("pikaraoke.lib.playback_controller.time.sleep")
    def test_vocal_separation_alone_is_enough_to_use_the_rendition_manager(
        self, mock_sleep, mock_isfile, test_prefs
    ):
        """Pitch pre-rendering is off by default, and the vocals toggle must not need it."""
        test_prefs.set("pitch_window_semitones", 0)
        separator = MagicMock()
        separator.mode = "background"
        pc = self._controller(test_prefs, separator)
        mock_result = PlaybackResult(success=True, stream_url="/stream/1.m3u8", duration=180)
        pc.rendition_manager.start = MagicMock(return_value=mock_result)
        pc.stream_manager.play_file = MagicMock()
        pc.is_playing = True

        pc.play_file("/songs/test.mp4", "TestUser")

        pc.rendition_manager.start.assert_called_once()
        pc.stream_manager.play_file.assert_not_called()

    @patch("pikaraoke.lib.playback_controller.os.path.isfile", return_value=True)
    @patch("pikaraoke.lib.playback_controller.time.sleep")
    def test_the_songs_library_path_is_passed_on_to_find_its_separated_track(
        self, mock_sleep, mock_isfile, test_prefs
    ):
        separator = MagicMock()
        separator.mode = "background"
        pc = self._controller(test_prefs, separator)
        mock_result = PlaybackResult(success=True, stream_url="/stream/1.m3u8", duration=180)
        pc.rendition_manager.start = MagicMock(return_value=mock_result)
        pc.is_playing = True

        with patch("pikaraoke.lib.playback_controller.FileResolver"):
            pc.play_file("/songs/test.mp4", "TestUser")

        assert pc.rendition_manager.start.call_args.args[2] == "/songs/test.mp4"

    @patch("pikaraoke.lib.playback_controller.os.path.isfile", return_value=True)
    @patch("pikaraoke.lib.playback_controller.time.sleep")
    def test_stays_on_the_stream_manager_when_separation_is_off(
        self, mock_sleep, mock_isfile, test_prefs
    ):
        test_prefs.set("pitch_window_semitones", 0)
        separator = MagicMock()
        separator.mode = "off"
        pc = self._controller(test_prefs, separator)
        mock_result = PlaybackResult(success=True, stream_url="/stream/1.m3u8", duration=180)
        pc.stream_manager.play_file = MagicMock(return_value=mock_result)
        pc.rendition_manager.start = MagicMock()
        pc.is_playing = True

        pc.play_file("/songs/test.mp4", "TestUser")

        pc.rendition_manager.start.assert_not_called()
