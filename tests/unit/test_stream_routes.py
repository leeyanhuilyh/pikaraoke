"""Unit tests for the stream routes' helpers."""

from unittest.mock import patch

import pytest

from pikaraoke.routes import stream
from pikaraoke.routes.stream import (
    PLAYLIST_FIRST_READ_ATTEMPTS,
    PLAYLISTS_KEPT,
    read_playlist,
)


@pytest.fixture(autouse=True)
def no_kept_playlists():
    stream._last_playlists.clear()
    yield
    stream._last_playlists.clear()


class TestReadPlaylist:
    """Tests for read_playlist, which rides out ffmpeg replacing the file."""

    def test_reads_the_playlist(self, tmp_path):
        playlist = tmp_path / "song.m3u8"
        playlist.write_text("#EXTM3U\n")
        assert read_playlist(str(playlist)) == "#EXTM3U\n"

    def test_retries_while_the_file_is_being_replaced(self, tmp_path):
        """On Windows, opening the playlist mid-rename fails with PermissionError."""
        playlist = tmp_path / "song.m3u8"
        playlist.write_text("#EXTM3U\n")
        real_open = open
        attempts = []

        def flaky_open(*args, **kwargs):
            attempts.append(args[0])
            if len(attempts) < 3:
                raise PermissionError(13, "Permission denied")
            return real_open(*args, **kwargs)

        with (
            patch("builtins.open", side_effect=flaky_open),
            patch("pikaraoke.routes.stream.time.sleep") as sleep,
        ):
            assert read_playlist(str(playlist)) == "#EXTM3U\n"
        assert len(attempts) == 3
        assert sleep.call_count == 2

    def test_serves_the_last_copy_while_the_file_stays_locked(self, tmp_path):
        """A render suspended mid-rename keeps the playlist locked until it resumes."""
        playlist = tmp_path / "song.m3u8"
        playlist.write_text("#EXTM3U\n#EXTINF:3.0,\n")
        assert read_playlist(str(playlist)).startswith("#EXTM3U")

        with (
            patch("builtins.open", side_effect=PermissionError(13, "Permission denied")),
            patch("pikaraoke.routes.stream.time.sleep"),
        ):
            assert read_playlist(str(playlist)) == "#EXTM3U\n#EXTINF:3.0,\n"

    def test_keeps_a_bounded_number_of_copies(self, tmp_path):
        for i in range(PLAYLISTS_KEPT + 5):
            playlist = tmp_path / f"{i}.m3u8"
            playlist.write_text(str(i))
            read_playlist(str(playlist))
        assert len(stream._last_playlists) == PLAYLISTS_KEPT
        assert str(tmp_path / f"{PLAYLISTS_KEPT + 4}.m3u8") in stream._last_playlists

    def test_gives_up_after_its_last_attempt_with_no_copy(self, tmp_path):
        with (
            patch("builtins.open", side_effect=PermissionError(13, "Permission denied")) as op,
            patch("pikaraoke.routes.stream.time.sleep"),
            pytest.raises(PermissionError),
        ):
            read_playlist(str(tmp_path / "song.m3u8"))
        assert op.call_count == PLAYLIST_FIRST_READ_ATTEMPTS
