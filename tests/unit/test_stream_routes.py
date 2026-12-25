"""Unit tests for the stream routes' helpers."""

from unittest.mock import patch

import pytest

from pikaraoke.routes.stream import PLAYLIST_READ_ATTEMPTS, read_playlist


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

    def test_gives_up_after_its_last_attempt(self, tmp_path):
        with (
            patch("builtins.open", side_effect=PermissionError(13, "Permission denied")) as op,
            patch("pikaraoke.routes.stream.time.sleep"),
            pytest.raises(PermissionError),
        ):
            read_playlist(str(tmp_path / "song.m3u8"))
        assert op.call_count == PLAYLIST_READ_ATTEMPTS
