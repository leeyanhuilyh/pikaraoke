"""Unit tests for rendition_manager module."""

import threading
import time
from unittest.mock import MagicMock, call, patch

import pytest

from pikaraoke.lib.preference_manager import PreferenceManager
from pikaraoke.lib.rendition_manager import (
    MAX_SEMITONES,
    MIN_SEMITONES,
    PACE_MIN_LEAD_SECONDS,
    Rendition,
    RenditionManager,
    _wait_until_ready,
    audio_playlist_path,
    build_master_playlist,
    rendition_label,
    rendition_name,
    semitone_label,
    video_playlist_path,
)


@pytest.fixture
def test_prefs():
    """Create a PreferenceManager for testing."""
    return PreferenceManager("/nonexistent/test_config.ini")


@pytest.fixture(autouse=True)
def no_reprioritize():
    """Keep psutil away from whatever pid a mocked Popen invents."""
    with (
        patch("pikaraoke.lib.rendition_manager.lower_priority"),
        patch("pikaraoke.lib.rendition_manager.restore_priority"),
    ):
        yield


def _separator(mode="background", track="/songs/.stems/x.no_vocals.mp3", partial=None):
    """A vocal separator stand-in in a given mode, with a finished track, a partial
    one still being written, or neither."""
    sep = MagicMock()
    sep.mode = mode
    sep.cached_track.return_value = track
    sep.partial_track.return_value = partial
    return sep


def _range_of(semitones, vocals_on=True):
    return [Rendition(s, vocals_on) for s in semitones]


def _make_mock_fr(tmp_dir="/tmp", stream_uid=12345, ass_file_path=None, duration=180):
    mock_fr = MagicMock()
    mock_fr.tmp_dir = tmp_dir
    mock_fr.stream_uid = stream_uid
    mock_fr.ass_file_path = ass_file_path
    mock_fr.duration = duration
    return mock_fr


class TestSemitoneLabel:
    """Tests for the semitone_label filename token."""

    def test_positive(self):
        assert semitone_label(4) == "p4"

    def test_negative(self):
        assert semitone_label(-4) == "m4"

    def test_zero(self):
        assert semitone_label(0) == "p0"


class TestPaths:
    """Tests for the rendition path helpers."""

    def test_video_playlist_path(self):
        fr = _make_mock_fr()
        assert video_playlist_path(fr) == "/tmp/12345_video.m3u8"

    def test_audio_playlist_path(self):
        fr = _make_mock_fr()
        assert audio_playlist_path(fr, Rendition(-3, True)) == "/tmp/12345_audio_m3.m3u8"

    def test_audio_playlist_path_without_vocals(self):
        fr = _make_mock_fr()
        assert audio_playlist_path(fr, Rendition(-3, False)) == "/tmp/12345_audio_m3nv.m3u8"


class TestRenditionNaming:
    """The label keys files and markers, the name is what the splash player parses."""

    def test_label_marks_only_the_vocals_off_rendition(self):
        assert rendition_label(Rendition(4, True)) == "p4"
        assert rendition_label(Rendition(4, False)) == "p4nv"

    def test_no_vocals_label_never_collides_with_another_pitch_marker(self):
        """Segment counts match on "<label>_", so p1nv must not look like p1 or p12."""
        markers = {
            rendition_label(Rendition(s, v)) + "_"
            for s in range(MIN_SEMITONES, MAX_SEMITONES + 1)
            for v in (True, False)
        }
        assert len(markers) == 2 * (MAX_SEMITONES - MIN_SEMITONES + 1)
        assert not any(a != b and b.startswith(a) for a in markers for b in markers)

    def test_name_carries_pitch_and_vocals_state(self):
        assert rendition_name(Rendition(3, True)) == "3:on"
        assert rendition_name(Rendition(-2, False)) == "-2:off"


class TestBuildMasterPlaylist:
    """Tests for build_master_playlist."""

    def test_declares_one_media_entry_per_offset(self):
        fr = _make_mock_fr()
        playlist = build_master_playlist(fr, _range_of([-1, 0, 1]), Rendition(0))

        assert playlist.count("#EXT-X-MEDIA:TYPE=AUDIO") == 3
        assert playlist.count("#EXT-X-STREAM-INF") == 1
        assert "12345_video.m3u8" in playlist

    def test_default_flag_on_base_semitone_only(self):
        fr = _make_mock_fr()
        renditions = _range_of([-1, 0, 1]) + _range_of([-1, 0, 1], vocals_on=False)
        playlist = build_master_playlist(fr, renditions, Rendition(1))

        default_lines = [line for line in playlist.splitlines() if "DEFAULT=YES" in line]
        assert len(default_lines) == 1
        assert 'NAME="1:on"' in default_lines[0]

    def test_a_player_never_auto_selects_the_vocals_off_track(self):
        fr = _make_mock_fr()
        renditions = _range_of([0]) + _range_of([0], vocals_on=False)
        playlist = build_master_playlist(fr, renditions, Rendition(0))

        off_line = next(line for line in playlist.splitlines() if 'NAME="0:off"' in line)
        assert "AUTOSELECT=NO" in off_line

    def test_every_pitch_gets_a_distinct_uri(self):
        fr = _make_mock_fr()
        renditions = _range_of(range(-6, 7)) + _range_of(range(-6, 7), vocals_on=False)
        playlist = build_master_playlist(fr, renditions, Rendition(0))

        uris = [line.split('URI="')[1] for line in playlist.splitlines() if 'URI="' in line]
        assert len(uris) == len(renditions)
        assert len(set(uris)) == len(renditions)


class TestRenditionManagerStart:
    """Tests for RenditionManager.start."""

    @patch("pikaraoke.lib.rendition_manager._wait_until_ready", return_value=True)
    @patch("pikaraoke.lib.rendition_manager.build_audio_only_ffmpeg_cmd")
    @patch("pikaraoke.lib.rendition_manager.build_video_only_ffmpeg_cmd")
    def test_start_success_returns_master_playlist_url(
        self, mock_video_cmd, mock_audio_cmd, mock_ready, test_prefs, tmp_path
    ):
        test_prefs.set("pitch_window_semitones", 2)
        mock_video_cmd.return_value.run_async.return_value = MagicMock()
        mock_audio_cmd.return_value.run_async.return_value = MagicMock()
        rm = RenditionManager(test_prefs)
        fr = _make_mock_fr(tmp_dir=str(tmp_path))

        with patch.object(rm, "_pace_renditions"):
            result = rm.start(fr, base_semitones=0)

        assert result.success is True
        assert result.stream_url == f"/stream/{fr.stream_uid}.m3u8"
        assert (tmp_path / f"{fr.stream_uid}.m3u8").exists()
        # The base pitch is what's being listened to from the first frame,
        # so it starts out as the one holding foreground priority.
        assert rm._active == Rendition(0)

    @patch("pikaraoke.lib.rendition_manager._wait_until_ready", return_value=False)
    @patch("pikaraoke.lib.rendition_manager.build_video_only_ffmpeg_cmd")
    def test_start_fails_if_video_never_becomes_ready(
        self, mock_video_cmd, mock_ready, test_prefs, tmp_path
    ):
        mock_video_cmd.return_value.run_async.return_value = MagicMock()
        rm = RenditionManager(test_prefs)
        fr = _make_mock_fr(tmp_dir=str(tmp_path))

        result = rm.start(fr, base_semitones=0)

        assert result.success is False

    @patch("pikaraoke.lib.rendition_manager._wait_until_ready", return_value=True)
    @patch("pikaraoke.lib.rendition_manager.build_audio_only_ffmpeg_cmd")
    @patch("pikaraoke.lib.rendition_manager.build_video_only_ffmpeg_cmd")
    def test_declares_the_full_range_regardless_of_the_window(
        self, mock_video_cmd, mock_audio_cmd, mock_ready, test_prefs, tmp_path
    ):
        """Every supported pitch is switchable; the window is only a head start."""
        test_prefs.set("pitch_window_semitones", 2)
        mock_video_cmd.return_value.run_async.return_value = MagicMock()
        mock_audio_cmd.return_value.run_async.return_value = MagicMock()
        rm = RenditionManager(test_prefs)
        fr = _make_mock_fr(tmp_dir=str(tmp_path))

        with patch.object(rm, "_pace_renditions"):
            rm.start(fr, base_semitones=0)

        assert rm._declared == _range_of(range(MIN_SEMITONES, MAX_SEMITONES + 1))
        # Nearest-to-base first, so the pitches a singer is most likely to
        # step to next are ready soonest.
        assert rm._window == _range_of([0, -1, 1, -2, 2])

    @patch("pikaraoke.lib.rendition_manager._wait_until_ready", return_value=True)
    @patch("pikaraoke.lib.rendition_manager.build_audio_only_ffmpeg_cmd")
    @patch("pikaraoke.lib.rendition_manager.build_video_only_ffmpeg_cmd")
    def test_window_clamped_to_the_supported_range(
        self, mock_video_cmd, mock_audio_cmd, mock_ready, test_prefs, tmp_path
    ):
        test_prefs.set("pitch_window_semitones", 5)
        mock_video_cmd.return_value.run_async.return_value = MagicMock()
        mock_audio_cmd.return_value.run_async.return_value = MagicMock()
        rm = RenditionManager(test_prefs)
        fr = _make_mock_fr(tmp_dir=str(tmp_path))

        with patch.object(rm, "_pace_renditions"):
            rm.start(fr, base_semitones=4)

        assert max(r.semitones for r in rm._window) == MAX_SEMITONES
        assert min(r.semitones for r in rm._window) == -1


def test_ffmpegs_reason_for_failing_is_logged(tmp_path, caplog):
    proc = MagicMock(**{"poll.return_value": 1, "stderr.read.return_value": b"Invalid data\n"})

    assert not _wait_until_ready(str(tmp_path), "video_", "x.m3u8", proc, threading.Event())

    assert "exited with code 1 rendering video_: Invalid data" in caplog.text


class TestRenditionManagerIsSwitchable:
    """Tests for is_switchable, which decides switch vs restart."""

    def test_true_for_a_declared_pitch(self, test_prefs):
        rm = RenditionManager(test_prefs)
        rm._declared = _range_of([-2, -1, 0, 1, 2])

        assert rm.is_switchable(2) is True

    def test_true_even_when_not_rendered_or_pre_rendered(self, test_prefs):
        """The master playlist advertises it, so the player can switch to it."""
        rm = RenditionManager(test_prefs)
        rm._declared = _range_of([-2, -1, 0, 1, 2])
        rm._ready = {Rendition(0)}

        assert rm.is_switchable(2) is True
        assert rm.is_rendered(2) is False

    def test_false_outside_the_declared_range(self, test_prefs):
        rm = RenditionManager(test_prefs)
        rm._declared = _range_of([-2, -1, 0, 1, 2])

        assert rm.is_switchable(7) is False


class TestRenditionManagerEnsureSwitchable:
    """Tests for ensure_switchable."""

    def test_false_without_an_active_song(self, test_prefs):
        rm = RenditionManager(test_prefs)

        assert rm.ensure_switchable(2) is False

    def _write_rendition(self, tmp_path, fr, semitones_label, segments):
        (tmp_path / f"{fr.stream_uid}_audio_{semitones_label}.m3u8").write_text("#EXTM3U")
        for i in range(segments):
            (tmp_path / f"{fr.stream_uid}_audio_{semitones_label}_segment_{i:03d}.m4s").write_bytes(
                b"x"
            )

    def test_true_at_song_start_with_only_the_opening_rendered(self, test_prefs, tmp_path):
        rm = RenditionManager(test_prefs)
        fr = _make_mock_fr(tmp_dir=str(tmp_path))
        rm._fr = fr
        rm._declared = _range_of([0, 1, 2])
        self._write_rendition(tmp_path, fr, "p2", segments=3)

        with patch.object(rm, "_launch_render"):
            assert rm.ensure_switchable(2, position=0, timeout=1) is True

    def test_starts_a_render_for_a_pitch_outside_the_pre_render_window(self, test_prefs, tmp_path):
        """Nothing is queued for it, so waiting alone would never succeed."""
        rm = RenditionManager(test_prefs)
        fr = _make_mock_fr(tmp_dir=str(tmp_path))
        rm._fr = fr
        rm._declared = _range_of([0, 1, 2, 5])
        self._write_rendition(tmp_path, fr, "p5", segments=3)

        with patch.object(rm, "_launch_render") as mock_launch:
            assert rm.ensure_switchable(5, position=0, timeout=1) is True

        mock_launch.assert_called_once_with(fr, Rendition(5), background=False)

    def test_false_when_rendition_has_not_reached_the_playhead(self, test_prefs, tmp_path):
        """The opening being rendered is not enough to switch 60s into a song."""
        rm = RenditionManager(test_prefs)
        fr = _make_mock_fr(tmp_dir=str(tmp_path))
        rm._fr = fr
        rm._declared = _range_of([0, 1, 2])
        self._write_rendition(tmp_path, fr, "p2", segments=3)

        with patch.object(rm, "_launch_render"):
            assert rm.ensure_switchable(2, position=60, timeout=0.2) is False

    def test_true_when_rendition_covers_the_playhead(self, test_prefs, tmp_path):
        rm = RenditionManager(test_prefs)
        fr = _make_mock_fr(tmp_dir=str(tmp_path))
        rm._fr = fr
        rm._declared = _range_of([0, 1, 2])
        # 60s playhead + 6s lookahead over 3s segments needs 23 segments.
        self._write_rendition(tmp_path, fr, "p2", segments=23)

        with patch.object(rm, "_launch_render"):
            assert rm.ensure_switchable(2, position=60, timeout=1) is True

    def test_true_for_a_finished_rendition_near_the_end_of_a_song(self, test_prefs, tmp_path):
        """A completed render has no more segments coming, however late the playhead."""
        rm = RenditionManager(test_prefs)
        fr = _make_mock_fr(tmp_dir=str(tmp_path))
        rm._fr = fr
        rm._declared = _range_of([0, 1, 2])
        self._write_rendition(tmp_path, fr, "p2", segments=4)
        finished = MagicMock()
        finished.poll.return_value = 0
        rm._audio_processes = {Rendition(2): finished}

        with patch.object(rm, "_launch_render"):
            assert rm.ensure_switchable(2, position=200, timeout=1) is True

    def test_false_when_segments_never_appear(self, test_prefs, tmp_path):
        rm = RenditionManager(test_prefs)
        rm._fr = _make_mock_fr(tmp_dir=str(tmp_path))
        rm._declared = _range_of([0, 1, 2])

        with patch.object(rm, "_launch_render"):
            assert rm.ensure_switchable(2, timeout=0.2) is False


class TestRenditionManagerReadiness:
    """Tests for is_rendered."""

    def test_is_rendered(self, test_prefs):
        rm = RenditionManager(test_prefs)
        rm._ready = {Rendition(0), Rendition(2)}

        assert rm.is_rendered(2) is True
        assert rm.is_rendered(5) is False
        assert rm.is_rendered(2, vocals_on=False) is False


class TestRenditionManagerPriority:
    """Tests for OS scheduling priority: background renders never outrank
    live playback or a render someone is actively waiting on."""

    @patch("pikaraoke.lib.rendition_manager.build_audio_only_ffmpeg_cmd")
    def test_background_render_is_lowered(self, mock_cmd, test_prefs, tmp_path):
        mock_cmd.return_value.run_async.return_value = MagicMock()
        rm = RenditionManager(test_prefs)
        fr = _make_mock_fr(tmp_dir=str(tmp_path))

        with (
            patch("pikaraoke.lib.rendition_manager.lower_priority") as mock_lower,
            patch("pikaraoke.lib.rendition_manager.restore_priority") as mock_restore,
        ):
            rm._launch_render(fr, Rendition(3), background=True)

        mock_lower.assert_called_once()
        mock_restore.assert_not_called()

    @patch("pikaraoke.lib.rendition_manager.build_audio_only_ffmpeg_cmd")
    def test_on_demand_render_is_kept_at_normal_priority(self, mock_cmd, test_prefs, tmp_path):
        mock_cmd.return_value.run_async.return_value = MagicMock()
        rm = RenditionManager(test_prefs)
        fr = _make_mock_fr(tmp_dir=str(tmp_path))

        with (
            patch("pikaraoke.lib.rendition_manager.lower_priority") as mock_lower,
            patch("pikaraoke.lib.rendition_manager.restore_priority") as mock_restore,
        ):
            rm._launch_render(fr, Rendition(3), background=False)

        mock_restore.assert_called_once()
        mock_lower.assert_not_called()

    @patch("pikaraoke.lib.rendition_manager.build_audio_only_ffmpeg_cmd")
    def test_already_running_background_render_is_boosted_on_demand(
        self, mock_cmd, test_prefs, tmp_path
    ):
        """A pitch already mid-render in the background queue, once someone
        actually asks for it, must stop being deprioritized - the caller is
        waiting on it now, not speculating."""
        mock_cmd.return_value.run_async.return_value = MagicMock()
        rm = RenditionManager(test_prefs)
        fr = _make_mock_fr(tmp_dir=str(tmp_path))

        with (
            patch("pikaraoke.lib.rendition_manager.lower_priority"),
            patch("pikaraoke.lib.rendition_manager.restore_priority"),
        ):
            rm._launch_render(fr, Rendition(3), background=True)  # started by the background queue

        with (
            patch("pikaraoke.lib.rendition_manager.lower_priority") as mock_lower,
            patch("pikaraoke.lib.rendition_manager.restore_priority") as mock_restore,
        ):
            proc = rm._launch_render(fr, Rendition(3), background=False)  # now requested on demand

        mock_restore.assert_called_once_with(proc)
        mock_lower.assert_not_called()
        mock_cmd.return_value.run_async.assert_called_once()  # no second process spawned

    @patch("pikaraoke.lib.rendition_manager.build_video_only_ffmpeg_cmd")
    @patch("pikaraoke.lib.rendition_manager.build_audio_only_ffmpeg_cmd")
    @patch("pikaraoke.lib.rendition_manager._wait_until_ready", return_value=True)
    def test_base_pitch_render_at_song_start_is_not_lowered(
        self, mock_ready, mock_audio_cmd, mock_video_cmd, test_prefs, tmp_path
    ):
        """The base pitch is needed immediately to start playback, not speculative."""
        mock_video_cmd.return_value.run_async.return_value = MagicMock()
        mock_audio_cmd.return_value.run_async.return_value = MagicMock()
        rm = RenditionManager(test_prefs)
        fr = _make_mock_fr(tmp_dir=str(tmp_path))

        with (
            patch.object(rm, "_pace_renditions"),
            patch("pikaraoke.lib.rendition_manager.lower_priority") as mock_lower,
            patch("pikaraoke.lib.rendition_manager.restore_priority") as mock_restore,
        ):
            result = rm.start(fr, base_semitones=0)

        assert result.success is True
        mock_lower.assert_not_called()
        mock_restore.assert_called_once()


class TestRenditionManagerKillAll:
    """Tests for kill_all tearing down every tracked process."""

    def test_terminates_video_and_all_audio_processes(self, test_prefs):
        rm = RenditionManager(test_prefs)
        video_proc = MagicMock()
        audio_proc1 = MagicMock()
        audio_proc2 = MagicMock()
        rm._video_process = video_proc
        rm._audio_processes = {Rendition(1): audio_proc1, Rendition(2): audio_proc2}
        rm._ready = {0, 1, 2}

        rm.kill_all()

        video_proc.terminate.assert_called_once()
        audio_proc1.terminate.assert_called_once()
        audio_proc2.terminate.assert_called_once()
        assert rm._audio_processes == {}
        assert rm._ready == set()
        assert rm._video_process is None

    def test_sets_stop_event(self, test_prefs):
        rm = RenditionManager(test_prefs)

        rm.kill_all()

        assert rm._stop_event.is_set()

    def test_safe_with_no_processes(self, test_prefs):
        rm = RenditionManager(test_prefs)

        rm.kill_all()  # should not raise


class TestRenditionManagerActivePitch:
    """Tests for _set_active: exactly one pitch holds foreground priority."""

    def test_active_pitch_is_restored_and_the_rest_are_lowered(self, test_prefs):
        rm = RenditionManager(test_prefs)
        procs = {s: MagicMock(**{"poll.return_value": None}) for s in (-1, 0, 1)}
        rm._audio_processes = {Rendition(s): p for s, p in procs.items()}

        with (
            patch("pikaraoke.lib.rendition_manager.lower_priority") as mock_lower,
            patch("pikaraoke.lib.rendition_manager.restore_priority") as mock_restore,
        ):
            rm._set_active(Rendition(1))

        mock_restore.assert_called_once_with(procs[1])
        assert {c.args[0] for c in mock_lower.call_args_list} == {procs[-1], procs[0]}
        assert rm._active == Rendition(1)

    def test_stepping_through_keys_leaves_only_the_last_one_foreground(self, test_prefs):
        """The bug this exists for: every pitch stepped through used to stay
        at foreground priority, so six quick steps left six rivals."""
        rm = RenditionManager(test_prefs)
        procs = {s: MagicMock(**{"poll.return_value": None}) for s in range(-2, 3)}
        rm._audio_processes = {Rendition(s): p for s, p in procs.items()}

        with (
            patch("pikaraoke.lib.rendition_manager.lower_priority") as mock_lower,
            patch("pikaraoke.lib.rendition_manager.restore_priority") as mock_restore,
        ):
            for pitch in (-1, -2, -1, 0, 1, 2):
                rm._set_active(Rendition(pitch))

        # Only the final pitch is foreground; the five it passed through are
        # all back down, each demoted on the step that superseded it.
        assert rm._active == Rendition(2)
        assert mock_restore.call_args_list[-1].args[0] is procs[2]
        assert procs[1] in {c.args[0] for c in mock_lower.call_args_list}

    def test_skips_a_process_that_already_exited(self, test_prefs):
        rm = RenditionManager(test_prefs)
        finished = MagicMock(**{"poll.return_value": 0})
        running = MagicMock(**{"poll.return_value": None})
        rm._audio_processes = {Rendition(0): finished, Rendition(1): running}

        with (
            patch("pikaraoke.lib.rendition_manager.lower_priority") as mock_lower,
            patch("pikaraoke.lib.rendition_manager.restore_priority") as mock_restore,
        ):
            rm._set_active(Rendition(1))

        mock_restore.assert_called_once_with(running)
        mock_lower.assert_not_called()

    def test_kill_all_clears_the_active_pitch(self, test_prefs):
        rm = RenditionManager(test_prefs)
        rm._audio_processes = {Rendition(2): MagicMock(**{"poll.return_value": None})}
        rm._set_active(Rendition(2))

        rm.kill_all()

        assert rm._active is None


class TestRenditionManagerPacing:
    """Tests for _pace_once: renditions are kept a bounded distance past the
    playhead and frozen the rest of the time, one running at a time."""

    @staticmethod
    def _rm_with_window(prefs, window, rendered):
        """A manager mid-song, with `rendered` seconds of audio per pitch."""
        rm = RenditionManager(prefs)
        rm._window = [Rendition(s) for s in window]
        rm._audio_processes = {
            Rendition(s): MagicMock(**{"poll.return_value": None}) for s in rendered
        }
        rm._rendering = {Rendition(s) for s in rendered}
        rm._rendered_seconds = lambda fr, r: rendered[r.semitones]
        return rm

    def test_a_rendition_far_enough_ahead_is_frozen(self, test_prefs, tmp_path):
        rm = self._rm_with_window(test_prefs, [0, 1], {0: 300, 1: 300})
        rm._position = 10

        with (
            patch.object(rm, "_suspend") as mock_suspend,
            patch.object(rm, "_resume") as mock_resume,
        ):
            rm._pace_once(_make_mock_fr(tmp_dir=str(tmp_path)))

        assert {c.args[0] for c in mock_suspend.call_args_list} == {Rendition(0), Rendition(1)}
        mock_resume.assert_not_called()

    def test_only_one_rendition_runs_at_a_time(self, test_prefs, tmp_path):
        """The whole point of pacing: three pitches all behind their target
        must not all run at once, or they starve each other."""
        rm = self._rm_with_window(test_prefs, [0, 1, -1], {0: 0, 1: 0, -1: 0})
        rm._position = 60

        with (
            patch.object(rm, "_suspend") as mock_suspend,
            patch.object(rm, "_resume") as mock_resume,
        ):
            rm._pace_once(_make_mock_fr(tmp_dir=str(tmp_path)))

        assert len(mock_resume.call_args_list) == 1
        assert {c.args[0] for c in mock_suspend.call_args_list} == {Rendition(1), Rendition(-1)}

    def test_the_playing_pitch_gets_the_slot_first(self, test_prefs, tmp_path):
        """Whatever is being listened to must never fall behind the playhead,
        so it outranks pitches nobody is hearing yet."""
        rm = self._rm_with_window(test_prefs, [0, 1, 2], {0: 0, 1: 0, 2: 0})
        rm._position = 60
        rm._active = Rendition(2)

        with (
            patch.object(rm, "_suspend"),
            patch.object(rm, "_resume") as mock_resume,
        ):
            rm._pace_once(_make_mock_fr(tmp_dir=str(tmp_path)))

        mock_resume.assert_called_once_with(Rendition(2))

    def test_a_pitch_someone_is_waiting_on_keeps_running(self, test_prefs, tmp_path):
        """A caller blocked in ensure_switchable needs its target making
        progress, however far ahead of the playhead it already is."""
        rm = self._rm_with_window(test_prefs, [0, 1], {0: 0, 1: 300})
        rm._position = 10
        rm._awaited = Rendition(1)

        with (
            patch.object(rm, "_suspend") as mock_suspend,
            patch.object(rm, "_resume") as mock_resume,
        ):
            rm._pace_once(_make_mock_fr(tmp_dir=str(tmp_path)))

        assert Rendition(1) in {c.args[0] for c in mock_resume.call_args_list}
        assert Rendition(1) not in {c.args[0] for c in mock_suspend.call_args_list}

    def test_an_unstarted_pitch_is_launched(self, test_prefs, tmp_path):
        rm = self._rm_with_window(test_prefs, [0, 1], {0: 300})
        rm._rendered_seconds = lambda fr, r: 300 if r.semitones == 0 else 0
        rm._position = 10

        with (
            patch.object(rm, "_suspend"),
            patch.object(rm, "_launch_render") as mock_launch,
        ):
            rm._pace_once(_make_mock_fr(tmp_dir=str(tmp_path)))

        mock_launch.assert_called_once()
        assert mock_launch.call_args.args[1] == Rendition(1)

    def test_a_finished_rendition_is_left_alone(self, test_prefs, tmp_path):
        """Nothing to pace once ffmpeg has written the whole song."""
        rm = self._rm_with_window(test_prefs, [0], {0: 30})
        rm._audio_processes[Rendition(0)].poll.return_value = 0
        rm._position = 600

        with (
            patch.object(rm, "_suspend") as mock_suspend,
            patch.object(rm, "_resume") as mock_resume,
        ):
            rm._pace_once(_make_mock_fr(tmp_dir=str(tmp_path)))

        mock_resume.assert_not_called()
        assert mock_suspend.call_args_list == [call(Rendition(0))]

    def test_lead_is_measured_from_the_playhead_not_the_start(self, test_prefs, tmp_path):
        """Content that was plenty at the start of the song stops being
        enough once the playhead has moved past it."""
        rm = self._rm_with_window(test_prefs, [0], {0: 40})
        fr = _make_mock_fr(tmp_dir=str(tmp_path))

        rm._position = 0
        with patch.object(rm, "_suspend") as early_suspend, patch.object(rm, "_resume"):
            rm._pace_once(fr)

        rm._position = 120
        with patch.object(rm, "_suspend"), patch.object(rm, "_resume") as late_resume:
            rm._pace_once(fr)

        assert early_suspend.call_args_list == [call(Rendition(0))]
        late_resume.assert_called_once_with(Rendition(0))


class TestRenditionManagerSuspendResume:
    """Tests for the suspend/resume bookkeeping."""

    def test_suspend_freezes_a_running_render_once(self, test_prefs):
        rm = RenditionManager(test_prefs)
        proc = MagicMock(**{"poll.return_value": None})
        rm._audio_processes = {Rendition(1): proc}

        with patch("pikaraoke.lib.rendition_manager.suspend_process") as mock_suspend:
            rm._suspend(Rendition(1))
            rm._suspend(Rendition(1))

        mock_suspend.assert_called_once_with(proc)
        assert rm._suspended == {Rendition(1)}

    def test_resume_thaws_only_a_suspended_render(self, test_prefs):
        rm = RenditionManager(test_prefs)
        proc = MagicMock(**{"poll.return_value": None})
        rm._audio_processes = {Rendition(1): proc}

        with patch("pikaraoke.lib.rendition_manager.resume_process") as mock_resume:
            rm._resume(Rendition(1))  # not suspended: nothing to do
            rm._suspended.add(Rendition(1))
            rm._resume(Rendition(1))

        mock_resume.assert_called_once_with(proc)
        assert rm._suspended == set()

    def test_asking_for_a_suspended_pitch_resumes_it(self, test_prefs, tmp_path):
        """ensure_switchable's launch path has to thaw a frozen rendition -
        a caller waiting on one that stays frozen would wait forever."""
        rm = RenditionManager(test_prefs)
        proc = MagicMock(**{"poll.return_value": None})
        rm._audio_processes = {Rendition(1): proc}
        rm._rendering = {Rendition(1)}
        rm._suspended = {Rendition(1)}

        with patch("pikaraoke.lib.rendition_manager.resume_process") as mock_resume:
            rm._launch_render(_make_mock_fr(tmp_dir=str(tmp_path)), Rendition(1), background=False)

        mock_resume.assert_called_once_with(proc)
        assert rm._suspended == set()


class TestRenditionManagerPacingFairness:
    """Tests for the switchable-first rule in _pace_once.

    The bug these exist for: pacing used to bring one rendition all the way
    up to its full lead before starting the next, so the pitches at the end
    of the window were still unrendered a minute into the song - and those
    are exactly the ones a singer got refused.
    """

    @staticmethod
    def _rm(prefs, window, rendered):
        rm = RenditionManager(prefs)
        rm._window = [Rendition(s) for s in window]
        rm._audio_processes = {
            Rendition(s): MagicMock(**{"poll.return_value": None}) for s in rendered
        }
        rm._rendering = {Rendition(s) for s in rendered}
        rm._rendered_seconds = lambda fr, r: rendered[r.semitones]
        return rm

    def test_an_unswitchable_pitch_outranks_one_merely_short_of_its_lead(
        self, test_prefs, tmp_path
    ):
        """Pitch -1 has enough to switch to and just lacks slack; pitch 1 has
        nothing. Pitch 1 has to go first or it cannot be switched to at all."""
        rm = self._rm(test_prefs, [0, -1, 1], {0: 300, -1: 20, 1: 0})
        rm._position = 5

        with (
            patch.object(rm, "_suspend") as mock_suspend,
            patch.object(rm, "_resume") as mock_resume,
        ):
            rm._pace_once(_make_mock_fr(tmp_dir=str(tmp_path)))

        mock_resume.assert_called_once_with(Rendition(1))
        assert Rendition(-1) in {c.args[0] for c in mock_suspend.call_args_list}

    def test_every_pitch_becomes_switchable_before_any_builds_slack(self, test_prefs, tmp_path):
        """Walk pacing forward over a cold window and check the order it
        fills: everything crosses the switchable floor before anything goes
        on to build the full lead."""
        window = [0, -1, 1, -2, 2]
        rendered = {s: 0.0 for s in window}
        rm = self._rm(test_prefs, window, rendered)
        rm._rendered_seconds = lambda fr, r: rendered[r.semitones]
        rm._position = 0
        fr = _make_mock_fr(tmp_dir=str(tmp_path))

        floor = rm._position + PACE_MIN_LEAD_SECONDS
        reached_floor: list[int] = []
        for _tick in range(400):
            runner = rm._neediest(fr, floor) or rm._neediest(fr, rm._position + 30)
            if runner is None:
                break
            # One slice of rendering, far faster than realtime as on real
            # hardware, then note anything that just crossed the floor.
            rendered[runner.semitones] += 3
            for s in window:
                if rendered[s] >= floor and s not in reached_floor:
                    reached_floor.append(s)
            if len(reached_floor) == len(window):
                break

        assert sorted(reached_floor) == sorted(window)
        # Nothing ran away with a big lead while others sat at zero.
        assert max(rendered.values()) - min(rendered.values()) <= PACE_MIN_LEAD_SECONDS

    def test_the_playing_pitch_still_outranks_an_unswitchable_one(self, test_prefs, tmp_path):
        """Switchable-first must not demote what is actually playing: if that
        falls behind the playhead the song itself stalls."""
        rm = self._rm(test_prefs, [0, 1], {0: 0, 1: 0})
        rm._position = 60
        rm._active = Rendition(1)

        with patch.object(rm, "_suspend"), patch.object(rm, "_resume") as mock_resume:
            rm._pace_once(_make_mock_fr(tmp_dir=str(tmp_path)))

        mock_resume.assert_called_once_with(Rendition(1))

    def test_lead_building_resumes_once_everything_is_switchable(self, test_prefs, tmp_path):
        """With all of them past the floor, the slot goes back to topping up
        leads in nearest-the-key order."""
        rm = self._rm(test_prefs, [0, -1, 1], {0: 20, -1: 20, 1: 20})
        rm._position = 0

        with patch.object(rm, "_suspend"), patch.object(rm, "_resume") as mock_resume:
            rm._pace_once(_make_mock_fr(tmp_dir=str(tmp_path)))

        mock_resume.assert_called_once_with(Rendition(0))


class TestRenditionManagerRunningTime:
    """Tests for telling render cost apart from time spent suspended."""

    def test_running_total_excludes_suspended_time(self, test_prefs):
        rm = RenditionManager(test_prefs)
        rm._audio_processes = {Rendition(1): MagicMock(**{"poll.return_value": None})}
        rm._suspended = {Rendition(1)}

        with patch("pikaraoke.lib.rendition_manager.resume_process"):
            rm._resume(Rendition(1))
        rm._running_since[Rendition(1)] = time.monotonic() - 5  # pretend it ran 5s
        with patch("pikaraoke.lib.rendition_manager.suspend_process"):
            rm._suspend(Rendition(1))

        frozen_total = rm._running_total(Rendition(1))
        time.sleep(0.05)

        assert 5 <= frozen_total < 6
        # Still suspended, so the total must not have moved on.
        assert rm._running_total(Rendition(1)) == frozen_total

    def test_a_launched_rendition_starts_its_running_clock(self, test_prefs, tmp_path):
        with patch("pikaraoke.lib.rendition_manager.build_audio_only_ffmpeg_cmd") as mock_cmd:
            mock_cmd.return_value.run_async.return_value = MagicMock()
            rm = RenditionManager(test_prefs)
            rm._launch_render(_make_mock_fr(tmp_dir=str(tmp_path)), Rendition(1))

        assert Rendition(1) in rm._running_since
        assert rm._running_total(Rendition(1)) >= 0


class TestRenditionManagerLaunchRace:
    """Tests for two callers racing to launch the same pitch."""

    @patch("pikaraoke.lib.rendition_manager.build_audio_only_ffmpeg_cmd")
    def test_a_launch_already_in_flight_is_not_spawned_twice(self, mock_cmd, test_prefs, tmp_path):
        """Pacing ticking while an on-demand switch is mid-spawn used to start
        a second ffmpeg for the same pitch, orphaning the first."""
        rm = RenditionManager(test_prefs)
        rm._rendering = {Rendition(3)}  # claimed by another thread, not yet registered

        result = rm._launch_render(
            _make_mock_fr(tmp_dir=str(tmp_path)), Rendition(3), background=True
        )

        assert result is None
        mock_cmd.assert_not_called()


class TestTerminateAll:
    """Tests for stopping a song's processes at song end."""

    def test_signals_every_process_before_waiting_on_any(self):
        """Terminating one at a time made teardown take seconds with a dozen
        renditions; they now all stop in parallel."""
        from pikaraoke.lib.rendition_manager import _terminate_all

        calls = []
        procs = []
        for i in range(3):
            proc = MagicMock()
            proc.terminate.side_effect = lambda i=i: calls.append(f"terminate {i}")
            proc.wait.side_effect = lambda timeout=None, i=i: calls.append(f"wait {i}")
            procs.append(proc)

        with patch("pikaraoke.lib.rendition_manager.resume_process"):
            _terminate_all(procs)

        assert calls[:3] == ["terminate 0", "terminate 1", "terminate 2"]
        assert calls[3:] == ["wait 0", "wait 1", "wait 2"]

    def test_kills_a_process_that_outlives_the_deadline(self):
        import subprocess

        from pikaraoke.lib.rendition_manager import _terminate_all

        stubborn = MagicMock()
        stubborn.wait.side_effect = [subprocess.TimeoutExpired("ffmpeg", 5), 0]

        with patch("pikaraoke.lib.rendition_manager.resume_process"):
            _terminate_all([stubborn])

        stubborn.kill.assert_called_once()

    def test_resumes_before_terminating(self):
        """A suspended process ignores SIGTERM until it is resumed."""
        from pikaraoke.lib.rendition_manager import _terminate_all

        order = []
        proc = MagicMock()
        proc.terminate.side_effect = lambda: order.append("terminate")
        with patch(
            "pikaraoke.lib.rendition_manager.resume_process",
            side_effect=lambda p: order.append("resume"),
        ):
            _terminate_all([proc])

        assert order == ["resume", "terminate"]


class TestVocalsOffRenditions:
    """The vocals-removed renditions, which exist only when a song has been separated."""

    @staticmethod
    def _started(test_prefs, tmp_path, separator, window=1):
        test_prefs.set("pitch_window_semitones", window)
        rm = RenditionManager(test_prefs, vocal_separator=separator)
        fr = _make_mock_fr(tmp_dir=str(tmp_path))
        fr.file_path = "/songs/Song---abc12345678.mp4"
        with patch("pikaraoke.lib.rendition_manager._wait_until_ready", return_value=True):
            with patch("pikaraoke.lib.rendition_manager.build_video_only_ffmpeg_cmd"):
                with patch("pikaraoke.lib.rendition_manager.build_audio_only_ffmpeg_cmd"):
                    with patch.object(rm, "_pace_renditions"):
                        rm.start(fr, base_semitones=0, source_path=fr.file_path)
        return rm

    def test_declared_alongside_vocals_on_when_separation_is_enabled(self, test_prefs, tmp_path):
        rm = self._started(test_prefs, tmp_path, _separator())

        pitches = range(MIN_SEMITONES, MAX_SEMITONES + 1)
        assert rm._declared == _range_of(pitches) + _range_of(pitches, vocals_on=False)

    def test_not_declared_when_separation_is_off(self, test_prefs, tmp_path):
        rm = self._started(test_prefs, tmp_path, _separator(mode="off"))

        assert all(r.vocals_on for r in rm._declared)

    def test_not_declared_without_a_separator(self, test_prefs, tmp_path):
        rm = self._started(test_prefs, tmp_path, None)

        assert all(r.vocals_on for r in rm._declared)

    def test_still_declared_while_the_song_is_being_separated(self, test_prefs, tmp_path):
        """The master playlist is read once, so a track that finishes later needs its slot now."""
        rm = self._started(test_prefs, tmp_path, _separator(track=None))

        assert Rendition(0, False) in rm._declared

    def test_same_pitch_without_vocals_is_rendered_ahead_of_the_next_pitch(
        self, test_prefs, tmp_path
    ):
        """A toggle is about as likely as a one-step key change, and both should be instant."""
        rm = self._started(test_prefs, tmp_path, _separator())

        assert rm._window[:2] == [Rendition(0), Rendition(0, False)]
        assert rm._window.index(Rendition(0, False)) < rm._window.index(Rendition(1))

    def test_nothing_without_vocals_is_paced_before_its_track_exists(self, test_prefs, tmp_path):
        rm = self._started(test_prefs, tmp_path, _separator(track=None))

        assert not any(rm._can_pace(r) for r in rm._window if not r.vocals_on)
        assert rm._neediest(rm._fr, 60).vocals_on

    def test_no_vocals_available_follows_the_separator_cache(self, test_prefs, tmp_path):
        separator = _separator(track=None)
        rm = self._started(test_prefs, tmp_path, separator)
        assert rm.no_vocals_available() is False

        separator.cached_track.return_value = "/songs/.stems/x.no_vocals.mp3"
        assert rm.no_vocals_available() is True

    def test_render_uses_the_separated_track_as_its_audio_source(self, test_prefs, tmp_path):
        rm = self._started(test_prefs, tmp_path, _separator(track="/stems/x.no_vocals.mp3"))
        fr = rm._fr

        with patch("pikaraoke.lib.rendition_manager.build_audio_only_ffmpeg_cmd") as build:
            rm._launch_render(fr, Rendition(2, False))

        assert build.call_args.args[-1] == "/stems/x.no_vocals.mp3"

    def test_vocals_on_render_uses_the_songs_own_audio(self, test_prefs, tmp_path):
        rm = self._started(test_prefs, tmp_path, _separator())
        fr = rm._fr

        with patch("pikaraoke.lib.rendition_manager.build_audio_only_ffmpeg_cmd") as build:
            rm._launch_render(fr, Rendition(2, True))

        assert build.call_args.args[-1] is None

    def test_render_is_refused_until_the_track_exists(self, test_prefs, tmp_path):
        rm = self._started(test_prefs, tmp_path, _separator(track=None))

        with patch("pikaraoke.lib.rendition_manager.build_audio_only_ffmpeg_cmd") as build:
            assert rm._launch_render(rm._fr, Rendition(2, False)) is None

        build.assert_not_called()

    def test_cannot_switch_to_vocals_off_before_its_track_exists(self, test_prefs, tmp_path):
        rm = self._started(test_prefs, tmp_path, _separator(track=None))

        assert rm.ensure_switchable(0, vocals_on=False, timeout=0.2) is False

    def test_switch_wait_looks_for_the_vocals_off_files(self, test_prefs, tmp_path):
        rm = self._started(test_prefs, tmp_path, _separator())
        fr = rm._fr
        (tmp_path / f"{fr.stream_uid}_audio_p0nv.m3u8").write_text("#EXTM3U")
        for i in range(3):
            (tmp_path / f"{fr.stream_uid}_audio_p0nv_segment_{i:03d}.m4s").write_bytes(b"x")

        with patch.object(rm, "_launch_render", return_value=MagicMock()):
            assert rm.ensure_switchable(0, vocals_on=False, position=0, timeout=1) is True

    def test_song_state_is_dropped_when_torn_down(self, test_prefs, tmp_path):
        rm = self._started(test_prefs, tmp_path, _separator())

        rm.kill_all()

        assert rm._source_path is None
        assert rm.no_vocals_available() is False


class FakeStdin:
    """A rendition's stdin: collects what is written, and can play dead like a killed ffmpeg."""

    def __init__(self, broken=False):
        self.written = bytearray()
        self.closed = False
        self.broken = broken

    def write(self, data):
        if self.broken:
            raise BrokenPipeError
        self.written += data

    def close(self):
        self.closed = True


class TestFollowingAPartialTrack:
    """A vocals-off rendition started while its song is still being separated."""

    @staticmethod
    def _manager(test_prefs, separator):
        rm = RenditionManager(test_prefs, vocal_separator=separator)
        rm._source_path = "/songs/Song---abc12345678.mp4"
        return rm

    def test_a_partial_track_counts_as_available(self, test_prefs):
        rm = self._manager(test_prefs, _separator(track=None, partial="/stems/x.partial.pcm"))
        assert rm.no_vocals_available() is True

    def test_renders_from_stdin_and_feeds_it_the_partial_track(self, test_prefs, tmp_path):
        partial = tmp_path / "x.partial.pcm"
        partial.write_bytes(b"pcm")
        rm = self._manager(test_prefs, _separator(track=None, partial=str(partial)))
        rm._fr = _make_mock_fr(tmp_dir=str(tmp_path))

        with patch("pikaraoke.lib.rendition_manager.build_audio_only_ffmpeg_cmd") as build:
            with patch("pikaraoke.lib.rendition_manager.Thread") as thread:
                rm._launch_render(rm._fr, Rendition(0, False))

        assert build.call_args.kwargs["audio_from_stdin"] is True
        assert build.call_args.args[-1] is None
        assert any(c.kwargs["target"] == rm._follow for c in thread.call_args_list)
        assert Rendition(0, False) in rm._following

    def test_feeds_everything_and_closes_once_separation_finishes(self, test_prefs, tmp_path):
        partial = tmp_path / "x.partial.pcm"
        partial.write_bytes(b"first part")
        separator = _separator(track=None, partial=str(partial))
        rm = self._manager(test_prefs, separator)
        stdin = FakeStdin()
        writes = iter([b" second part", b" last part"])

        def keep_writing(_seconds):
            # The separator appends between polls, then finishes after the last part.
            with open(partial, "ab") as f:
                chunk = next(writes, None)
                if chunk is None:
                    separator.partial_track.return_value = None
                    return
                f.write(chunk)

        with patch("pikaraoke.lib.rendition_manager.time.sleep", side_effect=keep_writing):
            rm._follow(
                open(partial, "rb"), str(partial), MagicMock(stdin=stdin), Rendition(0, False)
            )

        assert bytes(stdin.written) == b"first part second part last part"
        assert stdin.closed

    def test_picks_up_what_was_written_just_before_separation_finished(self, test_prefs, tmp_path):
        """The last chunk can land between the follower's read and its check that
        separation is done; it must still be delivered."""
        partial = tmp_path / "x.partial.pcm"
        partial.write_bytes(b"")
        separator = _separator(track=None, partial=str(partial))
        rm = self._manager(test_prefs, separator)
        stdin = FakeStdin()

        def finish_right_after_the_read(_song):
            with open(partial, "ab") as f:
                f.write(b"final chunk")
            return None

        separator.partial_track.side_effect = finish_right_after_the_read
        rm._follow(open(partial, "rb"), str(partial), MagicMock(stdin=stdin), Rendition(0, False))

        assert bytes(stdin.written) == b"final chunk"

    def test_stops_quietly_when_the_rendition_was_killed(self, test_prefs, tmp_path):
        partial = tmp_path / "x.partial.pcm"
        partial.write_bytes(b"data")
        rm = self._manager(test_prefs, _separator(track=None, partial=str(partial)))
        stdin = FakeStdin(broken=True)

        rm._follow(open(partial, "rb"), str(partial), MagicMock(stdin=stdin), Rendition(0, False))

        assert stdin.closed

    def test_stops_when_the_song_ends(self, test_prefs, tmp_path):
        partial = tmp_path / "x.partial.pcm"
        partial.write_bytes(b"")
        rm = self._manager(test_prefs, _separator(track=None, partial=str(partial)))
        rm._stop_event.set()
        stdin = FakeStdin()

        rm._follow(open(partial, "rb"), str(partial), MagicMock(stdin=stdin), Rendition(0, False))

        assert stdin.closed

    def test_uses_the_cached_track_if_the_partial_one_was_just_cleaned_up(
        self, test_prefs, tmp_path
    ):
        """Separation can finish, and its partial track be deleted, between the lookup
        and opening it: the finished track is there by then."""
        separator = _separator(track=None, partial=str(tmp_path / "gone.partial.pcm"))
        rm = self._manager(test_prefs, separator)

        with patch(
            "pikaraoke.lib.rendition_manager.open", side_effect=FileNotFoundError, create=True
        ):
            separator.cached_track.side_effect = [None, "/stems/x.no_vocals.mp3"]
            assert rm._open_no_vocals() == ("/stems/x.no_vocals.mp3", None)


class TestPacingWhileSeparating:
    """Every rendition following separation competes with it for the CPU, so only the
    key being sung gets one ahead of being asked for."""

    @staticmethod
    def _rm(prefs, separator, active=Rendition(0)):
        rm = RenditionManager(prefs, vocal_separator=separator)
        rm._source_path = "/songs/Song---abc12345678.mp4"
        rm._active = active
        return rm

    def test_only_the_sung_key_follows_a_track_still_being_written(self, test_prefs):
        rm = self._rm(test_prefs, _separator(track=None, partial="/stems/x.partial.pcm"))

        assert rm._can_pace(Rendition(0, False)) is True
        assert rm._can_pace(Rendition(1, False)) is False
        assert rm._can_pace(Rendition(1)) is True

    def test_follows_the_new_key_after_a_key_change(self, test_prefs):
        rm = self._rm(
            test_prefs, _separator(track=None, partial="/stems/x.partial.pcm"), Rendition(2)
        )

        assert rm._can_pace(Rendition(2, False)) is True
        assert rm._can_pace(Rendition(0, False)) is False

    def test_every_key_once_the_track_is_finished(self, test_prefs):
        rm = self._rm(test_prefs, _separator(track="/stems/x.no_vocals.mp3"))

        assert rm._can_pace(Rendition(-3, False)) is True

    def test_one_already_running_keeps_its_turn(self, test_prefs):
        rm = self._rm(test_prefs, _separator(track=None, partial="/stems/x.partial.pcm"))
        rm._audio_processes = {Rendition(1, False): MagicMock()}

        assert rm._can_pace(Rendition(1, False)) is True

    def test_vocals_off_wait_asks_the_separator_about_this_song(self, test_prefs):
        separator = _separator(track=None, partial="/stems/x.partial.pcm")
        separator.seconds_until_vocals_off.return_value = 7.0
        rm = self._rm(test_prefs, separator)
        rm._fr = _make_mock_fr(duration=240)

        assert rm.vocals_off_wait(30) == 7.0
        separator.seconds_until_vocals_off.assert_called_once_with(
            "/songs/Song---abc12345678.mp4", 30, 240
        )

    def test_no_vocals_off_wait_without_a_separator(self, test_prefs):
        rm = RenditionManager(test_prefs)
        rm._source_path = "/songs/Song---abc12345678.mp4"

        assert rm.vocals_off_wait(30) is None


class TestPacingAroundFollowedTracks:
    """A vocals-off rendition reading a track still being separated is held back by
    separation, not CPU, so pacing must neither freeze it nor hand it the slot."""

    @staticmethod
    def _rm(prefs, tmp_path):
        rm = RenditionManager(prefs, vocal_separator=_separator())
        window = [Rendition(0), Rendition(0, False), Rendition(1)]
        rm._window = window
        rm._audio_processes = {r: MagicMock(**{"poll.return_value": None}) for r in window}
        rm._rendering = set(window)
        rm._rendered_seconds = lambda fr, r: 300 if r == Rendition(0) else 0
        rm._following = {Rendition(0, False)}
        rm._position = 10
        return rm, _make_mock_fr(tmp_dir=str(tmp_path))

    def test_a_followed_rendition_does_not_take_the_slot(self, test_prefs, tmp_path):
        rm, fr = self._rm(test_prefs, tmp_path)

        assert rm._neediest(fr, 60) == Rendition(1)

    def test_a_followed_rendition_is_never_frozen(self, test_prefs, tmp_path):
        rm, fr = self._rm(test_prefs, tmp_path)

        with patch.object(rm, "_suspend") as mock_suspend, patch.object(rm, "_resume"):
            rm._pace_once(fr)

        assert Rendition(0, False) not in {c.args[0] for c in mock_suspend.call_args_list}

    def test_following_ends_when_separation_finishes(self, test_prefs, tmp_path):
        partial = tmp_path / "x.partial.pcm"
        partial.write_bytes(b"pcm")
        separator = _separator(track=None, partial=None)
        rm = RenditionManager(test_prefs, vocal_separator=separator)
        rm._source_path = "/songs/Song---abc12345678.mp4"
        rm._following = {Rendition(0, False)}

        rm._follow(
            open(partial, "rb"), str(partial), MagicMock(stdin=FakeStdin()), Rendition(0, False)
        )

        assert rm._following == set()
