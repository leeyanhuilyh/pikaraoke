"""Fetches each song's lyrics once, in the background, and keeps them with the song.

Lyrics are looked up when a song is downloaded or queued, so they are usually
there by its turn. Nothing ever waits for them: a song without internet, or
whose lyrics no website has, plays as it always did.
"""

import json
import logging
import os
import time
from dataclasses import asdict

from gevent import Greenlet, sleep, spawn, spawn_later
from gevent.event import Event

from pikaraoke.lib.ffmpeg import get_media_duration
from pikaraoke.lib.lyrics_matcher import FITS, LyricsResult, Match, SongName
from pikaraoke.lib.lyrics_sources import (
    LyricsSource,
    SourceUnavailable,
    create_sources,
    plain_text,
)
from pikaraoke.lib.preference_manager import PreferenceManager
from pikaraoke.lib.song_list import LYRICS_DIR_NAME
from pikaraoke.lib.song_manager import SongManager
from pikaraoke.lib.vocal_separator import cache_key

# How many results are kept: the chosen one, and the next best to pick from.
MAX_KEPT_RESULTS = 5
# How many results' lyrics are loaded from a website that sends them one by one.
MAX_LOADED_RESULTS = 3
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
        match.length_difference if match.length_difference is not None else float("inf"),
        not result.synced,
    )


def find_lyrics(
    name: str, duration: float | None, sources: list[LyricsSource]
) -> tuple[list[_Fit], bool]:
    """Look a song up, one website after another until one has lyrics whose times fit.

    Args:
        name: The song's file name, without extension and YouTube ID.
        duration: The song's length in seconds, if known.

    Returns:
        What was found, best first, and whether every website that was needed answered.
    """
    song = SongName(name)
    found: list[_Fit] = []
    all_answered = True
    for source in sources:
        try:
            for query in song.queries():
                fits = _search(song, duration, source, query)
                known = {(r.source, r.id) for _, r in found}
                found += [f for f in fits if (f[1].source, f[1].id) not in known]
                found.sort(key=_rank)
                if found and _rank(found[0])[:2] == (False, False):
                    return found, True
        except SourceUnavailable as e:
            logging.warning(f"Lyrics source unavailable: {e}")
            all_answered = False
    return found, all_answered


def _search(
    song: SongName, duration: float | None, source: LyricsSource, query: str
) -> list[_Fit]:
    """One search's results that fit the song and have lyrics, best first."""
    fits = [(m, r) for r in source.search(query) if (m := song.match(r, duration))]
    fits.sort(key=_rank)
    if fits and not any(r.synced or r.plain for _, r in fits):
        fits = fits[:MAX_LOADED_RESULTS]
        for _, result in fits:
            source.load(result)
    for _, result in fits:
        if result.synced and not result.plain:
            result.plain = plain_text(result.synced)
    return [(m, r) for m, r in fits if r.synced or r.plain]


class LyricsManager:
    """Keeps a file of lyrics for each song, filled in by a background worker."""

    def __init__(self, preferences: PreferenceManager, songs_dir: str) -> None:
        self._songs_dir = songs_dir
        self._sources = create_sources(preferences.get_or_default("lyrics_sources"))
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
            try:
                with open(own, encoding="utf-8-sig") as f:
                    text = f.read()
            except (OSError, ValueError) as e:
                logging.warning(f"Could not read lyrics file {own}: {e}")
            else:
                return {"source": "file", "timing": FITS, "synced": text, "plain": plain_text(text)}
        saved = self._load(song_path)
        return saved["results"][0] if saved and saved["results"] else None

    def queue_fetch(self, song_path: str, attempts: int = 0) -> None:
        """Look this song's lyrics up in the background, unless that has been done."""
        waiting = any(path == song_path for path, _ in self._pending)
        if not self._sources or waiting or song_path == self._current:
            return
        self._pending.append((song_path, attempts))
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
        if self._own_file(song_path):
            return False
        saved = self._load(song_path)
        if saved is None or not saved["complete"]:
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
                complete = self._fetch(song_path)
            except Exception as e:
                # Deliberately broad: whatever a website answers for one song must
                # not take the worker down and leave every later song without lyrics.
                logging.error(f"Error fetching lyrics of {song_path}: {e!r}")
                complete = True
            finally:
                self._current = None
            if not complete and attempts + 1 < MAX_ATTEMPTS:
                spawn_later(RETRY_SECONDS, self.queue_fetch, song_path, attempts + 1)
            sleep(0)

    def _fetch(self, song_path: str) -> bool:
        """Look up and save one song's lyrics. False when a website didn't answer."""
        name = SongManager.filename_from_path(song_path, tidy=False)
        if not os.path.isfile(song_path) or not self._needs_fetch(song_path, name):
            return True
        duration = get_media_duration(song_path)
        found, complete = find_lyrics(name, duration, self._sources)
        if not os.path.isfile(song_path):
            return True  # deleted or renamed meanwhile, so there is nothing to save them with
        if found or complete:
            self._save(
                song_path,
                {
                    "version": FORMAT_VERSION,
                    "searched_as": name,
                    "song_duration": duration,
                    "fetched_at": int(time.time()),
                    "complete": complete,
                    "results": [_as_saved(*fit) for fit in found[:MAX_KEPT_RESULTS]],
                },
            )
        logging.info(f"Lyrics for '{name}': {summary(found, complete)}")
        return complete


def _as_saved(match: Match, result: LyricsResult) -> dict:
    fields = asdict(result) | asdict(match)
    del fields["artist_aliases"]
    return fields


def summary(found: list[_Fit], complete: bool) -> str:
    """One line on what was found, without the lyrics themselves."""
    if not found:
        return "none found" if complete else "none yet, a website didn't answer"
    match, result = found[0]
    kind = "synced" if result.synced else "plain"
    length = {FITS: "length fits"}.get(match.timing, f"length {match.timing}")
    if match.length_difference is not None:
        length += f", {match.length_difference:g}s off"
    artist = "" if match.artist_confirmed else ", artist not confirmed"
    return (
        f"{kind} from {result.source}, {result.artist} - {result.title} "
        f"({length}{artist}), {len(found) - 1} more"
    )
