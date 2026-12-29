"""How the splash screen shows the current song's lyrics, and what it shows."""

from typing import Any

from pikaraoke.lib.events import EventSystem
from pikaraoke.lib.lrc import credit_lines, karaoke_lines
from pikaraoke.lib.lyrics_manager import LyricsManager
from pikaraoke.lib.lyrics_matcher import FITS
from pikaraoke.lib.playback_controller import PlaybackController
from pikaraoke.lib.vocal_separator import VocalSeparator

# Two lines at a time over the video, filling in as they are sung.
KARAOKE = "karaoke"
# All of them on the right, scrolling along with the song.
SIDE = "side"
OFF = "off"
MODES = (KARAOKE, SIDE, OFF)


class LyricsDisplay:
    """Decides how lyrics are shown, unless someone has chosen on the remote."""

    def __init__(
        self,
        events: EventSystem,
        lyrics: LyricsManager,
        playback: PlaybackController,
        separator: VocalSeparator,
    ) -> None:
        self._events = events
        self._lyrics = lyrics
        self._playback = playback
        self._separator = separator
        self._off = False
        # The song a way to show lyrics was chosen for, and that way.
        self._choice: tuple[str | None, str] = (None, OFF)
        events.on("lyrics_found", self._on_change)
        events.on("vocal_span_changed", self._on_change)

    def state(self) -> dict[str, Any] | None:
        """What the splash screen and the remote need to know, None without lyrics.

        The lyrics themselves are left out, for the splash screen to fetch once
        (see content), as this goes to every phone on every change.
        """
        song_path = self._playback.now_playing_filename
        # Named only once it plays: until then the file is claimed, but not on screen.
        lyrics = self._lyrics.get(song_path) if song_path and self._playback.now_playing else None
        if not lyrics:
            return None
        first, last = self._separator.vocal_span(song_path)
        return {
            "id": f"{lyrics['source']}:{lyrics.get('id', '')}",
            "mode": self._mode(song_path, lyrics),
            "has_times": bool(lyrics["synced"]),
            "vocals_start": first,
            "vocals_end": last,
            "finding_vocals": self._separator.finding_vocals(song_path),
        }

    def _mode(self, song_path: str, lyrics: dict) -> str:
        if self._off:
            return OFF
        chosen_for, chosen = self._choice
        if chosen_for == song_path:
            return chosen
        if self._playback.now_playing_subtitle_url:
            return OFF  # the user's own .ass file is on screen already
        # Times made for a recording of another length would be wrong from the start.
        return KARAOKE if lyrics["synced"] and lyrics["timing"] == FITS else SIDE

    def content(self) -> dict[str, list]:
        """The current song's lyrics: `lines` with their times, if there are any, and `plain`."""
        song_path = self._playback.now_playing_filename
        lyrics = self._lyrics.get(song_path) if song_path else None
        if not lyrics:
            return {"lines": [], "plain": []}
        lines = karaoke_lines(lyrics["synced"] or "")
        plain = lyrics["plain"].splitlines()
        return {
            "lines": lines[credit_lines([line["text"] for line in lines]) :],
            "plain": plain[credit_lines(plain) :],
        }

    def set_mode(self, mode: str) -> None:
        """Choose how lyrics are shown.

        Where they are shown is a choice for this song, as it depends on whether
        their times fit. Turning them off lasts until they are turned on again.
        """
        self._off = mode == OFF
        self._choice = (self._playback.now_playing_filename, mode)
        self._events.emit("now_playing_update")

    def _on_change(self, song_path: str) -> None:
        if song_path == self._playback.now_playing_filename:
            self._events.emit("now_playing_update")
