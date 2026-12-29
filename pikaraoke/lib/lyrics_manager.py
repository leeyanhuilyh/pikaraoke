"""Fetches each song's lyrics once, in the background, and keeps them with the song.

Lyrics are looked up when a song is downloaded or queued, and again if need be
when it is up next, so they are usually there by its turn. Nothing ever waits for
them: a song without internet, or whose lyrics LRCLIB doesn't have, plays as it
always did.
"""

import json
import logging
import os
import time
from dataclasses import asdict

from gevent import Greenlet, sleep, spawn, spawn_later
from gevent.event import Event

from pikaraoke.lib.events import EventSystem
from pikaraoke.lib.ffmpeg import get_media_duration
from pikaraoke.lib.file_resolver import is_cdg_file
from pikaraoke.lib.lrc import parse_lrc, plain_text
from pikaraoke.lib.lrclib import Lrclib, LrclibUnavailable
from pikaraoke.lib.lyrics_matcher import FITS, LyricsResult, Match, SongName
from pikaraoke.lib.song_list import LYRICS_DIR_NAME
from pikaraoke.lib.song_manager import SongManager
from pikaraoke.lib.vocal_separator import cache_key

# How many results are kept: the chosen one, and the next best.
MAX_KEPT_RESULTS = 5
# LRCLIB is added to all the time, so a song it lacked is worth asking for again.
NOT_FOUND_EXPIRY_SECONDS = 7 * 24 * 60 * 60
RETRY_SECONDS = 90
MAX_ATTEMPTS = 3
# Bumped when the saved file changes shape; older ones are fetched again.
FORMAT_VERSION = 1

_Fit = tuple[Match, LyricsResult]


def _rank(fit: _Fit) -> tuple:
    """Sort key, best first: line times that fit, then the right artist, then the length."""
    match, result = fit
    return (
        not (match.timing == FITS and result.synced),
        not match.artist_confirmed,
        not result.synced,
        match.length_difference if match.length_difference is not None else float("inf"),
    )


def find_lyrics(name: str, duration: float | None, lrclib: Lrclib) -> list[_Fit]:
    """Search for a song's lyrics until some turn up whose line times fit it.

    Args:
        name: The song's file name, without extension and YouTube ID.
        duration: The song's length in seconds, if known.

    Returns:
        What was found, best first.

    Raises:
        LrclibUnavailable: LRCLIB didn't answer, and had not found anything before that.
    """
    song = SongName(name)
    found: dict[str, _Fit] = {}
    for query in song.queries():
        try:
            results = lrclib.search(query)
        except LrclibUnavailable:
            if found:
                break
            raise
        for result in results:
            match = song.match(result, duration)
            if match:
                result.plain = result.plain or plain_text(result.synced or "")
                found.setdefault(result.id, (match, result))
        if any(_rank(fit)[:2] == (False, False) for fit in found.values()):
            break
    return sorted(found.values(), key=_rank)


class LyricsManager:
    """Keeps a file of lyrics for each song, filled in by a background worker."""

    def __init__(self, events: EventSystem, songs_dir: str) -> None:
        self._events = events
        self._songs_dir = songs_dir
        self._lrclib = Lrclib()
        self._pending: list[tuple[str, int]] = []  # (song path, attempts so far)
        self._current: str | None = None
        self._wake = Event()
        self._worker: Greenlet | None = None

    def start(self) -> None:
        """Start the background worker, a greenlet like the download worker's."""
        self._worker = spawn(self._process_queue)

    def get(self, song_path: str) -> dict | None:
        """This song's lyrics, or None when there are none (yet).

        Returns a dict with `synced` (LRC text, or None when only the words are
        known), `plain` (the words, one line each), `timing` ("fits" when the line
        times are for a recording of this length, else "differs" or "unknown"),
        and where they came from. A .lrc file the user put next to the song wins.
        """
        own = self._own_file(song_path)
        if own:
            text = _read_lyrics_file(own)
            synced = text if parse_lrc(text) else None
            return {"source": "file", "timing": FITS, "synced": synced, "plain": plain_text(text)}
        saved = self._load(song_path)
        return saved["results"][0] if saved and saved["results"] else None

    def queue_fetch(self, song_path: str, attempts: int = 0, next_up: bool = False) -> None:
        """Look this song's lyrics up in the background, unless that has been done.

        Args:
            attempts: How often this has failed already because LRCLIB was down.
            next_up: The song is about to play, so it goes ahead of the others.
        """
        waiting = any(path == song_path for path, _ in self._pending)
        if song_path == self._current or (waiting and not next_up):
            return
        self._pending = [p for p in self._pending if p[0] != song_path]
        self._pending.insert(0 if next_up else len(self._pending), (song_path, attempts))
        self._wake.set()

    def remove(self, song_path: str) -> None:
        """Delete a song's fetched lyrics, along with the song."""
        try:
            os.remove(self._path(song_path))
        except FileNotFoundError:
            pass
        except OSError as e:
            logging.warning(f"Could not remove lyrics of {song_path}: {e}")

    def move(self, old_path: str, new_path: str) -> None:
        """Keep a renamed song's lyrics. Downloads need nothing, as the YouTube ID stays."""
        old, new = self._path(old_path), self._path(new_path)
        if old == new or not os.path.isfile(old):
            return
        try:
            os.replace(old, new)
        except OSError as e:
            logging.warning(f"Could not move lyrics of {old_path}: {e}")

    def _path(self, song_path: str) -> str:
        key = cache_key(self._songs_dir, song_path)
        return os.path.join(self._songs_dir, LYRICS_DIR_NAME, f"{key}.json")

    def _own_file(self, song_path: str) -> str | None:
        base = os.path.splitext(song_path)[0]
        return next((base + e for e in (".lrc", ".LRC", ".Lrc") if os.path.isfile(base + e)), None)

    def _load(self, song_path: str) -> dict | None:
        try:
            with open(self._path(song_path), encoding="utf-8") as f:
                saved = json.load(f)
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as e:
            logging.warning(f"Unreadable lyrics of {song_path}, fetching them again: {e}")
            return None
        return saved if saved.get("version") == FORMAT_VERSION else None

    def _save(self, song_path: str, saved: dict) -> None:
        path = self._path(song_path)
        partial = path + ".partial"
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(partial, "w", encoding="utf-8") as f:
                json.dump(saved, f, ensure_ascii=False, indent=1)
            os.replace(partial, path)
        except OSError as e:
            logging.warning(f"Could not save lyrics of {song_path}: {e}")

    def _needs_fetch(self, song_path: str, name: str) -> bool:
        if self._own_file(song_path) or is_cdg_file(song_path):
            return False
        saved = self._load(song_path)
        if saved is None:
            return True
        if saved["results"]:
            return False
        # A rename is usually someone correcting the name, which can be what was missing.
        age = time.time() - saved["fetched_at"]
        return saved["searched_as"] != name or age > NOT_FOUND_EXPIRY_SECONDS

    def _process_queue(self) -> None:
        while True:
            if not self._pending:
                self._wake.clear()
                self._wake.wait()
                continue
            song_path, attempts = self._pending.pop(0)
            self._current = song_path
            try:
                self._fetch(song_path)
            except LrclibUnavailable as e:
                logging.warning(f"No answer from LRCLIB for the lyrics of {song_path}: {e}")
                if attempts + 1 < MAX_ATTEMPTS:
                    spawn_later(RETRY_SECONDS, self.queue_fetch, song_path, attempts + 1)
            except Exception as e:
                # Deliberately broad: whatever LRCLIB answers for one song must not
                # take the worker down and leave every later song without lyrics.
                logging.error(f"Error fetching lyrics of {song_path}: {e!r}")
            finally:
                self._current = None
            sleep(0)

    def _fetch(self, song_path: str) -> None:
        """Look up and save one song's lyrics."""
        name = SongManager.filename_from_path(song_path, tidy=False)
        if not os.path.isfile(song_path) or not self._needs_fetch(song_path, name):
            return
        duration = get_media_duration(song_path)
        found = find_lyrics(name, duration, self._lrclib)
        if not os.path.isfile(song_path):
            return  # deleted or renamed meanwhile, so there is nothing to save them with
        self._save(
            song_path,
            {
                "version": FORMAT_VERSION,
                "searched_as": name,
                "fetched_at": int(time.time()),
                "results": [asdict(r) | asdict(m) for m, r in found[:MAX_KEPT_RESULTS]],
            },
        )
        logging.info(f"Lyrics for '{name}': {summary(found)}")
        if found:
            self._events.emit("lyrics_found", song_path)


def _read_lyrics_file(path: str) -> str:
    try:
        with open(path, "rb") as f:
            content = f.read()
    except OSError as e:
        logging.warning(f"Could not read lyrics file {path}: {e}")
        return ""
    try:
        return content.decode("utf-8-sig")
    except UnicodeDecodeError:
        # What Chinese lyrics files that aren't UTF-8 are in.
        return content.decode("gb18030", "replace")


def summary(found: list[_Fit]) -> str:
    """One line on what was found, without the lyrics themselves."""
    if not found:
        return "none found"
    match, result = found[0]
    kind = "synced" if result.synced else "plain"
    length = f"length {match.timing}"
    if match.length_difference is not None:
        length += f", {match.length_difference:g}s off"
    artist = "" if match.artist_confirmed else ", artist not confirmed"
    return f"{kind}, {result.artist} - {result.title} ({length}{artist}), {len(found) - 1} more"
