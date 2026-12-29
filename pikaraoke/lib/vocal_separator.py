"""Vocal separation with an on-disk cache.

Separation is the most expensive operation in the app - a minute or more of CPU
for a single song - so the separated track is cached and reused for every later
play of that song, and a song is never separated twice.

The track is written as it is produced, so a song can start playing, and its
vocals-off track can follow along just behind, long before the whole song is
done. Only the vocals-removed track is kept: the original file already is the
"vocals on" side of the toggle.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import math
import os
import shutil
import subprocess
import sys
import tempfile
import time
from collections import deque

from gevent import Greenlet, sleep, spawn
from gevent.event import AsyncResult, Event

from pikaraoke.lib.events import EventSystem
from pikaraoke.lib.ffmpeg import (
    PCM_BYTES_PER_SECOND,
    PCM_CHANNELS,
    PCM_FORMAT,
    PCM_SAMPLE_RATE,
)
from pikaraoke.lib.get_platform import get_data_directory
from pikaraoke.lib.metadata_parser import extract_youtube_id
from pikaraoke.lib.preference_manager import PreferenceManager
from pikaraoke.lib.process_priority import lower_priority
from pikaraoke.lib.song_list import STEMS_DIR_NAME

# Separation modes, as stored in the vocal_separation preference.
OFF = "off"
BACKGROUND = "background"
BEFORE_PLAY = "before_play"
MODES = (OFF, BACKGROUND, BEFORE_PLAY)


# How much vocals-removed audio a song needs before it starts, in before_play
# mode. Separation then runs faster than playback, so it stays ahead from here.
PLAYBACK_HEAD_START_SECONDS = 15
HEAD_START_TIMEOUT_SECONDS = 180

# How far the vocals-removed track must be ahead of the playhead to switch to
# it: the player's own lookahead, plus the ~6s the track grows by at a time
# (one model chunk), plus a segment of slack.
VOCALS_OFF_MARGIN_SECONDS = 15
# Separation speed is measured over this much recent time, so a laptop that
# slows down as it heats up is judged on how fast it separates now.
RATE_WINDOW_SECONDS = 30
# Less than this and one model chunk more or less skews the estimate too far.
RATE_MIN_SPAN_SECONDS = 10
PROGRESS_POLL_SECONDS = 0.5
# Until a song's own separation speed can be measured, the speed remembered
# from earlier songs stands in for it, at this share: other work on the
# machine can make one song separate slower than the last.
REMEMBERED_SPEED_SHARE = 0.8
# The benchmark run the first time separation is needed is kept short, since a
# song may be waiting on it.
FIRST_BENCHMARK_SECONDS = 12
PROFILE_FILE = "separation_profile.json"

# FLAC rather than mp3: lossless, so the vocals-off tracks rendered from it
# lose nothing, and three times quicker to encode, at about three times the size.
_NO_VOCALS_SUFFIX = ".no_vocals.flac"
# What tracks were cached as before FLAC, still read so they aren't separated again.
_LEGACY_NO_VOCALS_SUFFIX = ".no_vocals.mp3"
_FINGERPRINT_SUFFIX = ".json"
# Where the singing starts and ends, a line of JSON for each model chunk.
_SPAN_SUFFIX = ".span"
# Raw PCM written while a separation runs, encoded to the mp3 once it finishes.
_PARTIAL_SUFFIX = ".partial.pcm"


def stems_dir(songs_dir: str) -> str:
    """Directory holding cached stems for a songs library."""
    return os.path.join(songs_dir, STEMS_DIR_NAME)


def cache_key(songs_dir: str, song_path: str) -> str:
    """Stable identity for a song's cache entry.

    Keyed on the YouTube ID where there is one, so renaming a downloaded song
    (including by the batch renamer) keeps its cached track. Songs without an
    ID fall back to their path, and so do lose the cache on a rename; the
    fingerprint check just treats that as a miss and separates again.
    """
    youtube_id = extract_youtube_id(song_path)
    if youtube_id:
        return youtube_id
    relative = os.path.relpath(song_path, songs_dir)
    return hashlib.sha1(relative.encode("utf-8", "replace")).hexdigest()[:16]


def _fingerprint(song_path: str) -> dict | None:
    """Size and mtime of the source, to detect a song replaced after separation."""
    try:
        stat = os.stat(song_path)
    except OSError as e:
        logging.debug(f"Could not stat {song_path}: {e}")
        return None
    return {"size": stat.st_size, "mtime": int(stat.st_mtime)}


class VocalSeparator:
    """Produces and caches a vocals-removed track for a song.

    A background worker separates songs one at a time, since one separation
    already saturates the CPU, in the order they were handed over, except that
    the song about to play always jumps the line (see prioritize).
    """

    def __init__(
        self,
        events: EventSystem,
        preferences: PreferenceManager,
        songs_dir: str,
        profile_path: str | None = None,
    ) -> None:
        self._events = events
        self._preferences = preferences
        self._songs_dir = songs_dir
        # What the benchmark found works best here, and how fast separation
        # has run lately: see profile.
        self._profile_path = profile_path or os.path.join(get_data_directory(), PROFILE_FILE)
        self._profile: dict | None = _load_profile(self._profile_path)
        self._benchmarks: list[tuple[str | None, float, AsyncResult]] = []
        self._pending: list[str] = []
        self._wake = Event()
        self._worker: Greenlet | None = None
        self._current: str | None = None
        self._process: subprocess.Popen | None = None
        self._interrupted = False
        # (time, seconds separated) each time the current song's track grew,
        # over the last RATE_WINDOW_SECONDS.
        self._progress: deque[tuple[float, float]] = deque()

    def start(self) -> None:
        """Start the background separation worker.

        A greenlet on the main gevent hub rather than an OS thread, for the same
        reason the download worker is one: the primitives it touches (Event,
        subprocess) are monkey-patched.
        """
        self._sweep_partials()
        self._worker = spawn(self._process_queue)
        logging.debug("Vocal separation worker started")

    @property
    def profile(self) -> dict | None:
        """This machine's separation setup: device ("cpu" or "gpu"), threads, speed
        (seconds of song separated per second), and the benchmark's head_start_seconds
        and setups. None until a benchmark has run."""
        return self._profile

    def benchmark(self, song_path: str | None = None, seconds: float | None = None) -> AsyncResult:
        """Time separation here and keep the fastest setup, ahead of any song waiting.

        Runs on the worker, after any separation already running, so the two
        never compete for the CPU. The result holds the new profile, or None if
        the benchmark failed.
        """
        result = AsyncResult()
        self._benchmarks.append((song_path, seconds or 0, result))
        self._wake.set()
        return result

    @property
    def mode(self) -> str:
        """Current separation mode, falling back to off for an unknown value."""
        mode = self._preferences.get_or_default("vocal_separation")
        return mode if mode in MODES else OFF

    def _path(self, song_path: str, suffix: str) -> str:
        return os.path.join(
            stems_dir(self._songs_dir), cache_key(self._songs_dir, song_path) + suffix
        )

    def cached_track(self, song_path: str) -> str | None:
        """Path to this song's cached vocals-removed track, if one is current.

        A cached track whose source has changed size or mtime since it was made
        belongs to a file that is no longer there, so it is reported as a miss.
        """
        track = next(
            (
                path
                for path in (self._path(song_path, suffix) for suffix in _TRACK_SUFFIXES)
                if os.path.isfile(path)
            ),
            None,
        )
        if track is None:
            return None
        try:
            with open(self._path(song_path, _FINGERPRINT_SUFFIX), encoding="utf-8") as f:
                recorded = json.load(f)
        except (OSError, ValueError) as e:
            logging.debug(f"Unreadable stem fingerprint for {song_path}: {e}")
            return None

        if recorded != _fingerprint(song_path):
            logging.info(f"Cached vocal track is stale, will re-separate: {song_path}")
            return None
        return track

    def partial_track(self, song_path: str) -> str | None:
        """The raw track being written right now for this song, if it is the one separating.

        It only ever grows, and stops growing once this returns None for it.
        """
        return self._path(song_path, _PARTIAL_SUFFIX) if song_path == self._current else None

    def seconds_ready(self, song_path: str) -> float:
        """How many seconds of this song's vocals-removed track exist so far."""
        if self.cached_track(song_path):
            return float("inf")
        partial = self.partial_track(song_path)
        if partial is None:
            return 0.0
        try:
            return os.path.getsize(partial) / PCM_BYTES_PER_SECOND
        except OSError:
            return 0.0

    def separation_rate(self, song_path: str) -> float | None:
        """Seconds of track separated per second lately, or None until that can be told.

        Measured up to now rather than to the last time the track grew, so a
        separation that has stalled reads as slowing down.
        """
        if song_path != self._current:
            return None
        remembered = self._profile and self._profile.get("speed")
        fallback = remembered * REMEMBERED_SPEED_SHARE if remembered else None
        if len(self._progress) < 2:
            return fallback
        first_time, first_seconds = self._progress[0]
        _last_time, last_seconds = self._progress[-1]
        span = time.monotonic() - first_time
        if span < RATE_MIN_SPAN_SECONDS:
            return fallback
        return (last_seconds - first_seconds) / span

    def seconds_until_vocals_off(
        self, song_path: str, position: float, duration: float | None
    ) -> float | None:
        """How long until the vocals-removed track can be switched to at `position`.

        Being ahead of the playhead right now isn't enough: on a slow laptop
        separation can run slower than the song plays, and the player then
        catches up with the end of the track and freezes. So the track has to
        be VOCALS_OFF_MARGIN_SECONDS ahead, and separation has to finish
        before the playhead would catch it up.

        Returns 0 when it can be switched to now, an estimate in seconds when
        separation will get far enough ahead, math.inf when it is too early to
        tell, and None when separation won't keep ahead of this song at all.
        """
        if self.cached_track(song_path):
            return 0.0
        if song_path != self._current:
            return math.inf if song_path in self._pending else None
        rate = self.separation_rate(song_path)
        if rate is None:
            return math.inf
        ready = self.seconds_ready(song_path)
        if duration:
            finishes_in = (duration - ready) / rate if rate > 0 else math.inf
            if finishes_in > duration - position - VOCALS_OFF_MARGIN_SECONDS:
                return None
        elif rate <= 1:
            return None
        ahead = ready - position
        if ahead >= VOCALS_OFF_MARGIN_SECONDS:
            return 0.0
        if rate <= 1:
            # Only just short of the end, with separation all but done.
            return math.inf
        return (VOCALS_OFF_MARGIN_SECONDS - ahead) / (rate - 1)

    def vocal_span(self, song_path: str) -> tuple[float | None, float | None]:
        """Second of the song its singing starts, and ends, each None until it is known.

        The end is only known once the whole song is separated: until then the
        last sound so far may be followed by more.
        """
        try:
            with open(self._path(song_path, _SPAN_SUFFIX), encoding="utf-8") as f:
                # The last line may still be being written, so it only counts with its end.
                lines = [line for line in f if line.endswith("\n")]
            span = json.loads(lines[-1]) if lines else None
        except FileNotFoundError:
            return None, None
        except (OSError, ValueError) as e:
            logging.debug(f"Unreadable vocal span of {song_path}: {e}")
            return None, None
        if not span:
            return None, None
        first, last = span
        return first, last if self.cached_track(song_path) else None

    def finding_vocals(self, song_path: str) -> bool:
        """Whether this song's vocal span is still being worked out, or about to be."""
        return song_path == self._current or song_path in self._pending

    def _is_done(self, song_path: str) -> bool:
        """Whether there is nothing left to do for a song: it has its track and vocal span.

        Songs separated before spans were kept lack theirs. An mp3 track is not
        in step with its song, so for those it stays unknown.
        """
        track = self.cached_track(song_path)
        if track is None:
            return False
        return track.endswith(_LEGACY_NO_VOCALS_SUFFIX) or os.path.isfile(
            self._path(song_path, _SPAN_SUFFIX)
        )

    def remove_cached(self, song_path: str) -> None:
        """Delete a song's cached track, so deleting a song reclaims its space."""
        for suffix in (*_TRACK_SUFFIXES, _FINGERPRINT_SUFFIX, _SPAN_SUFFIX, _PARTIAL_SUFFIX):
            path = self._path(song_path, suffix)
            try:
                os.remove(path)
            except FileNotFoundError:
                pass
            except OSError as e:
                logging.warning(f"Could not remove cached stem {path}: {e}")

    def queue_separation(self, song_path: str) -> None:
        """Hand a song to the background worker, unless it is cached or already in line."""
        if song_path == self._current or song_path in self._pending:
            return
        if self._is_done(song_path):
            return
        self._pending.append(song_path)
        self._wake.set()

    def prioritize(self, song_path: str) -> None:
        """Separate this song next, ahead of the queue and of whatever is separating now.

        For the song about to play: its vocals-off track has to stay ahead of
        playback, so it can't wait for another song to finish first. A song it
        interrupts goes back in line right behind it, and starts over.
        """
        if song_path == self._current or self.cached_track(song_path):
            return
        if song_path in self._pending:
            self._pending.remove(song_path)
        self._pending.insert(0, song_path)
        if self._current is not None and self._process is not None:
            logging.info(f"Pausing vocal separation of {self._current} for the song about to play")
            self._pending.insert(1, self._current)
            self._interrupted = True
            self._process.terminate()
        self._wake.set()

    def wait_for_head_start(
        self,
        song_path: str,
        seconds: float = PLAYBACK_HEAD_START_SECONDS,
        timeout: float = HEAD_START_TIMEOUT_SECONDS,
    ) -> bool:
        """Block until `seconds` of the song's vocals-removed track exist.

        Returns False if separation fails, or doesn't get there within `timeout`.
        """
        self.prioritize(song_path)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.seconds_ready(song_path) >= seconds:
                return True
            if song_path != self._current and song_path not in self._pending:
                return False  # it was separated and nothing was cached: it failed
            sleep(0.2)
        logging.warning(f"Vocal separation had no head start after {timeout:.0f}s: {song_path}")
        return False

    def _process_queue(self) -> None:
        """Separate queued songs one at a time, forever, benchmarking first when asked
        to, and before the first song when this machine has never been benchmarked."""
        while True:
            if self._benchmarks:
                self._run_benchmark(*self._benchmarks.pop(0))
                continue
            if not self._pending:
                self._wake.clear()
                self._wake.wait()
                continue
            if self._profile is None:
                self._run_benchmark(None, FIRST_BENCHMARK_SECONDS, AsyncResult())
            self._separate_next()

    def _run_benchmark(self, song_path: str | None, seconds: float, result: AsyncResult) -> None:
        """Run mdx's benchmark and keep what it found as this machine's profile."""
        cmd = [sys.executable, "-m", "pikaraoke.lib.mdx", "--benchmark"]
        if song_path:
            cmd.append(song_path)
        if seconds:
            cmd += ["--seconds", str(seconds)]
        cmd += ["--model-dir", os.path.join(get_data_directory(), "models")]
        logging.info(f"Benchmarking vocal separation on {song_path or 'generated audio'}")
        try:
            process = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
            )
        except OSError as e:
            logging.error(f"Could not start the vocal separation benchmark: {e}")
            result.set(None)
            return
        lower_priority(process)
        output, errors = process.communicate()
        try:
            found = json.loads(output.strip().splitlines()[-1])
        except (IndexError, ValueError):
            logging.error(
                f"Vocal separation benchmark failed (exit {process.returncode}): {errors}"
            )
            result.set(None)
            return
        found["benchmarked_at"] = int(time.time())
        logging.info(
            f"Vocal separation benchmark: {found['speed']}x playback speed on the "
            f"{found['device']} with {found['threads']} threads, "
            f"{found['head_start_seconds']}s to a head start"
        )
        self._save_profile(found)
        result.set(found)

    def _save_profile(self, profile: dict) -> None:
        self._profile = profile
        try:
            os.makedirs(os.path.dirname(self._profile_path), exist_ok=True)
            with open(self._profile_path, "w", encoding="utf-8") as f:
                json.dump(profile, f)
        except OSError as e:
            logging.warning(f"Could not save the vocal separation profile: {e}")

    def _remember_speed(self, seconds: float, elapsed: float) -> None:
        """Fold a finished separation's speed into the profile, half old and half new,
        so the next song can be judged before its own speed is known."""
        if self._profile is None or elapsed <= 0:
            return
        speed = seconds / elapsed
        old = self._profile.get("speed") or speed
        self._save_profile({**self._profile, "speed": round((old + speed) / 2, 2)})

    def _separate_next(self) -> None:
        """Separate the song at the front of the line, unless it is cached by now."""
        song_path = self._pending.pop(0)
        track = self.cached_track(song_path)
        if track:
            if not self._is_done(song_path):
                self._measure_span(song_path, track)
            return
        self._current = song_path
        try:
            self._separate(song_path)
        except Exception as e:
            # Deliberately broad: one song that cannot be separated must not
            # take the worker down and strand every song queued behind it.
            logging.error(f"Error separating {song_path}: {e}")
        finally:
            # Cleared only now, after the track is cached, so a reader of the
            # partial track never sees it stop growing before it's finished.
            self._current = None
            self._process = None
            self._interrupted = False
            self._sweep_partials()
            # Whether it worked or not, there is no more to come for this song.
            self._events.emit("vocal_span_changed", song_path)

    def _measure_span(self, song_path: str, track: str) -> None:
        """Work out the vocal span of a song that was separated before spans were kept."""
        cmd = [sys.executable, "-m", "pikaraoke.lib.mdx", "--measure", song_path, track]
        cmd += ["--span", self._path(song_path, _SPAN_SUFFIX)]
        cmd += ["--model-dir", os.path.join(get_data_directory(), "models")]
        try:
            process = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True
            )
        except OSError as e:
            logging.error(f"Could not start measuring the vocals: {e}")
            return
        lower_priority(process)
        output, _unused = process.communicate()
        if process.returncode != 0:
            logging.error(f"Measuring the vocals of {song_path} failed: {output}")
        self._events.emit("vocal_span_changed", song_path)

    def _separate(self, song_path: str) -> None:
        """Separate one song, writing its partial track as it goes, then cache it."""
        # Recorded before separation: a song replaced while it was separating
        # would otherwise be fingerprinted as the source of a track made from
        # the file it replaced.
        fingerprint = _fingerprint(song_path)
        if fingerprint is None:
            return
        partial = self._path(song_path, _PARTIAL_SUFFIX)
        os.makedirs(stems_dir(self._songs_dir), exist_ok=True)

        span = self._path(song_path, _SPAN_SUFFIX)
        with contextlib.suppress(FileNotFoundError):
            os.remove(span)  # an interrupted separation's, or of a file since replaced

        cmd = [sys.executable, "-m", "pikaraoke.lib.mdx", song_path, partial, "--span", span]
        cmd += ["--model-dir", os.path.join(get_data_directory(), "models")]
        if self._profile:
            cmd += ["--device", self._profile["device"], "--threads", str(self._profile["threads"])]
        logging.info(f"Separating vocals: {song_path}")
        try:
            self._process = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True
            )
        except OSError as e:
            logging.error(f"Could not start the vocal separator: {e}")
            return
        lower_priority(self._process)
        self._events.emit("vocals_separating", song_path)

        self._progress.clear()
        sampler = spawn(self._track_progress, song_path, partial)
        try:
            output, _unused = self._process.communicate()
        finally:
            sampler.kill()
        if self._interrupted:
            return
        if self._process.returncode != 0:
            logging.error(
                f"Vocal separation failed for {song_path} "
                f"(exit {self._process.returncode}): {output}"
            )
            return

        if len(self._progress) >= 2:
            (first_time, first_seconds), (last_time, last_seconds) = (
                self._progress[0],
                self._progress[-1],
            )
            self._remember_speed(last_seconds - first_seconds, last_time - first_time)

        with tempfile.TemporaryDirectory(prefix="pikaraoke-separation-") as work_dir:
            encoded = os.path.join(work_dir, "no_vocals.flac")
            if _encode_flac(partial, encoded):
                self._store(song_path, encoded, fingerprint)

    def _track_progress(self, song_path: str, partial: str) -> None:
        """Note each time the partial track grows, for separation_rate, and when the
        singing is found to start."""
        singing = False
        while True:
            try:
                seconds = os.path.getsize(partial) / PCM_BYTES_PER_SECOND
            except OSError:
                seconds = 0.0
            now = time.monotonic()
            if seconds > 0 and (not self._progress or seconds > self._progress[-1][1]):
                self._progress.append((now, seconds))
            while len(self._progress) > 2 and now - self._progress[0][0] > RATE_WINDOW_SECONDS:
                self._progress.popleft()
            if not singing and self.vocal_span(song_path)[0] is not None:
                singing = True
                self._events.emit("vocal_span_changed", song_path)
            sleep(PROGRESS_POLL_SECONDS)

    def _sweep_partials(self) -> None:
        """Delete partial tracks no longer being written.

        Those are finished separations, cached by now, and interrupted ones,
        which start over. One a player still has open can't be deleted on
        Windows, so it is left for the next sweep.
        """
        directory = stems_dir(self._songs_dir)
        try:
            names = os.listdir(directory)
        except OSError:
            return
        writing = self.partial_track(self._current) if self._current else None
        for name in names:
            path = os.path.join(directory, name)
            if name.endswith(_PARTIAL_SUFFIX) and path != writing:
                try:
                    os.remove(path)
                except OSError as e:
                    logging.debug(f"Partial track still in use, leaving it for later: {e}")

    def _store(self, song_path: str, produced: str, fingerprint: dict) -> str | None:
        """Move a finished track into the cache and record what it was made from."""
        directory = stems_dir(self._songs_dir)
        track = self._path(song_path, _NO_VOCALS_SUFFIX)
        try:
            os.makedirs(directory, exist_ok=True)
            # Across filesystems when the temp dir and the library differ.
            shutil.move(produced, track)
            with open(self._path(song_path, _FINGERPRINT_SUFFIX), "w", encoding="utf-8") as f:
                json.dump(fingerprint, f)
        except OSError as e:
            logging.error(f"Could not cache separated track for {song_path}: {e}")
            return None

        logging.info(f"Vocal separation complete: {song_path}")
        self._events.emit("vocals_separated", song_path, track)
        return track


def _load_profile(path: str) -> dict | None:
    try:
        with open(path, encoding="utf-8") as f:
            profile = json.load(f)
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as e:
        logging.warning(f"Unreadable vocal separation profile, benchmarking again: {e}")
        return None
    return profile if {"device", "threads", "speed"} <= profile.keys() else None


_TRACK_SUFFIXES = (_NO_VOCALS_SUFFIX, _LEGACY_NO_VOCALS_SUFFIX)


def _encode_flac(pcm_path: str, flac_path: str) -> bool:
    """Encode the separator's raw PCM to FLAC with ffmpeg, sample for sample."""
    cmd = ["ffmpeg", "-v", "error", "-y", "-f", PCM_FORMAT, "-ar", str(PCM_SAMPLE_RATE)]
    cmd += ["-ac", str(PCM_CHANNELS)]
    cmd += ["-i", pcm_path, "-c:a", "flac", flac_path]
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, check=False)
    except OSError as e:
        logging.error(f"Could not start ffmpeg to encode the separated track: {e}")
        return False
    if result.returncode != 0:
        logging.error(f"ffmpeg failed encoding the separated track: {result.stderr}")
        return False
    return True
