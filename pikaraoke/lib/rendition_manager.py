"""Background pre-rendering of alternate audio HLS renditions.

The currently playing song's video never changes with pitch or vocals, so it
is rendered once and shared. A window of nearby semitones is rendered as
separate audio-only HLS renditions in the background, in two flavours - the
song's own audio, and its vocals-removed track when one has been separated -
all referenced from one master playlist as alternate AUDIO renditions. The
browser then switches pitch or vocals by picking a different audio track
(near-instant, no video interruption) instead of restarting playback.
"""

from __future__ import annotations

import logging
import os
import subprocess
import time
from threading import Event, Lock, Thread
from typing import TYPE_CHECKING, BinaryIO, NamedTuple

from pikaraoke.lib.ffmpeg import (
    HLS_SEGMENT_SECONDS,
    build_audio_only_ffmpeg_cmd,
    build_video_only_ffmpeg_cmd,
)
from pikaraoke.lib.preference_manager import PreferenceManager
from pikaraoke.lib.process_priority import (
    lower_priority,
    restore_priority,
    resume_process,
    suspend_process,
)
from pikaraoke.lib.stream_manager import PlaybackResult
from pikaraoke.lib.url_prefix import normalize_url_base_path
from pikaraoke.lib.vocal_separator import OFF

if TYPE_CHECKING:
    from pikaraoke.lib.file_resolver import FileResolver
    from pikaraoke.lib.vocal_separator import VocalSeparator

# Every rendition in this range is declared in the master playlist, so any
# of them can be switched to without restarting - pre-rendering only
# decides how fast that switch feels. +/-6 is what commercial karaoke
# machines offer, and it already reaches every key: +6 and -6 are the same
# pitch class an octave apart, so a wider range only adds shift artifacts.
MIN_SEMITONES = -6
MAX_SEMITONES = 6
READY_POLL_INTERVAL_SECONDS = 0.05
READY_TIMEOUT_SECONDS = 120
MIN_READY_SEGMENTS = 3
# Headroom past the playhead a switch waits for, so the player has
# something buffered ahead and doesn't stall the moment it switches.
SWITCH_LOOKAHEAD_SECONDS = 6
SWITCH_WAIT_TIMEOUT_SECONDS = 15

# How far past the playhead a rendition is kept rendered. Anything with
# this much audio in hand is suspended outright until the playhead catches
# up, so the window costs one render's worth of CPU rather than every
# pitch's at once. It only has to cover the gap between pacing passes plus
# the switch lookahead, so seconds would do; 30 is slack for a stall.
PACE_LEAD_SECONDS = 30
# The floor every rendition is brought to before any of them is allowed to
# build up the full lead above. A rendition is switchable as soon as it
# covers the playhead plus the switch lookahead, so this is what actually
# has to be true for a key change to work; the lead above is only slack.
# Keeping these separate is what stops the window being filled one pitch
# at a time: building a full lead on each before starting the next left
# the last pitches in the window unrendered a minute into the song, which
# is precisely the ones a singer was then refused.
PACE_MIN_LEAD_SECONDS = SWITCH_LOOKAHEAD_SECONDS + HLS_SEGMENT_SECONDS * 2
PACE_POLL_INTERVAL_SECONDS = 0.5


class Rendition(NamedTuple):
    """One audio track a song can be played with: a pitch, with or without vocals."""

    semitones: int
    vocals_on: bool = True


def semitone_label(semitones: int) -> str:
    """Filename-safe token for a semitone value: p3 / m3 / p0.

    A trailing separator is added by callers before use as a segment-count
    marker, since "p1" would otherwise also match "p12"'s segment files.
    """
    return f"p{semitones}" if semitones >= 0 else f"m{-semitones}"


def video_playlist_path(fr: "FileResolver") -> str:
    return f"{fr.tmp_dir}/{fr.stream_uid}_video.m3u8"


def rendition_label(rendition: Rendition) -> str:
    """Filename-safe token for a rendition: p3 / m3 with vocals, p3nv / m3nv without.

    The vocals-off suffix keeps its tokens from ever being a prefix of a
    vocals-on one, which the segment-count markers rely on.
    """
    label = semitone_label(rendition.semitones)
    return label if rendition.vocals_on else f"{label}nv"


def rendition_name(rendition: Rendition) -> str:
    """The HLS track NAME for a rendition, which the splash player parses: 3:on / -2:off."""
    return f"{rendition.semitones}:{'on' if rendition.vocals_on else 'off'}"


def audio_playlist_path(fr: "FileResolver", rendition: Rendition) -> str:
    return f"{fr.tmp_dir}/{fr.stream_uid}_audio_{rendition_label(rendition)}.m3u8"


def build_master_playlist(fr: "FileResolver", renditions: list[Rendition], base: Rendition) -> str:
    """Build the master HLS playlist declaring every switchable audio rendition.

    Alternate audio renditions must all be listed up front: unlike a media
    playlist, a master playlist is loaded once by the client and never
    re-polled for entries added later.
    """
    lines = ["#EXTM3U", "#EXT-X-VERSION:7"]
    for rendition in renditions:
        default = "YES" if rendition == base else "NO"
        # A player must never pick the karaoke track on its own.
        autoselect = "YES" if rendition.vocals_on else "NO"
        lines.append(
            f'#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="audio",NAME="{rendition_name(rendition)}",'
            f"DEFAULT={default},AUTOSELECT={autoselect},"
            f'URI="{fr.stream_uid}_audio_{rendition_label(rendition)}.m3u8"'
        )
    lines.append('#EXT-X-STREAM-INF:BANDWIDTH=5000000,CODECS="avc1.640028,fLaC",AUDIO="audio"')
    lines.append(f"{fr.stream_uid}_video.m3u8")
    return "\n".join(lines) + "\n"


def _terminate_all(processes: list[subprocess.Popen], timeout: float = 5) -> None:
    """Terminate processes gracefully, escalating to SIGKILL for any still
    running at a deadline they all share.

    Signalled together rather than one terminate-and-wait at a time: a song
    owns a dozen or more renditions, and waiting each one out in turn made
    teardown take seconds that the next song then had to wait for.
    """
    for proc in processes:
        # A suspended process never gets round to handling SIGTERM, so it
        # would sit out the timeout below. Deliberately outside the try: if
        # this were inside, a failure here would skip the terminate.
        resume_process(proc)
        try:
            proc.terminate()
        except OSError as e:
            logging.debug(f"Process termination exception: {e}")
    deadline = time.monotonic() + timeout
    for proc in processes:
        try:
            proc.wait(timeout=max(0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


def _count_segments(tmp_dir: str, marker: str) -> int:
    """Count finished segment files belonging to one rendition."""
    try:
        return len([f for f in os.listdir(tmp_dir) if marker in f and f.endswith(".m4s")])
    except OSError:
        return 0


def _wait_until_ready(
    tmp_dir: str, marker: str, playlist_path: str, proc: subprocess.Popen, stop_event: Event
) -> bool:
    """Poll until a rendition is safely playable.

    Either it has enough segments on disk to start streaming, or ffmpeg has
    already finished producing it - segment durations aren't guaranteed to
    land exactly on hls_time, so short content (or a short leftover tail)
    can finish with fewer than MIN_READY_SEGMENTS while still being
    complete and fully playable.
    """
    deadline = time.monotonic() + READY_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        exit_code = proc.poll()
        if exit_code is not None:
            if exit_code != 0:
                # A nonzero exit while we're mid-shutdown is us killing this
                # process on purpose (e.g. a restart superseded it), not a
                # real failure - don't log it as one.
                if not stop_event.is_set():
                    logging.error(f"FFmpeg exited with code {exit_code} rendering {marker}")
                return False
            return os.path.exists(playlist_path)
        if os.path.exists(playlist_path):
            if _count_segments(tmp_dir, marker) >= MIN_READY_SEGMENTS:
                return True
        time.sleep(READY_POLL_INTERVAL_SECONDS)
    return False


class RenditionManager:
    """Renders one shared video track plus a window of pitch-shifted audio
    tracks for the currently playing song, so a pitch or vocals change can
    switch HLS audio renditions instead of restarting playback."""

    def __init__(
        self,
        preferences: PreferenceManager,
        base_path: str = "",
        vocal_separator: "VocalSeparator | None" = None,
    ) -> None:
        self.preferences = preferences
        self.base_path = normalize_url_base_path(base_path)
        self._vocal_separator = vocal_separator
        self._video_process: subprocess.Popen | None = None
        self._audio_processes: dict[Rendition, subprocess.Popen] = {}
        self._ready: set[Rendition] = set()
        self._rendering: set[Rendition] = set()
        # Renditions frozen because they are far enough ahead of the
        # playhead (see _pace_renditions).
        self._suspended: set[Rendition] = set()
        # Vocals-removed renditions fed from a track separation is still
        # writing. Separation, not CPU, is what limits how far ahead these
        # get, so pacing neither suspends them nor gives them its slot.
        self._following: set[Rendition] = set()
        # Time each rendition has spent actually running, and when the one
        # currently running started, so render cost can be told apart from
        # time spent suspended.
        self._running_seconds: dict[Rendition, float] = {}
        self._running_since: dict[Rendition, float] = {}
        # The rendition currently being listened to. Only this one has to
        # keep pace with playback, so it is the only one held at foreground
        # priority (see _set_active).
        self._active: Rendition | None = None
        # The rendition a caller is blocked on right now, which pacing must
        # leave running however far ahead it already is.
        self._awaited: Rendition | None = None
        self._declared: list[Rendition] = []
        # Renditions kept pre-rendered ahead of the playhead, nearest the
        # starting key first.
        self._window: list[Rendition] = []
        self._position: float = 0
        self._source_path: str | None = None
        self._fr: "FileResolver | None" = None
        self._lock = Lock()
        self._stop_event = Event()
        self._pace_thread: Thread | None = None

    def _with_base_path(self, path: str) -> str:
        return f"{self.base_path}{path}" if self.base_path else path

    def is_rendered(self, semitones: int, vocals_on: bool = True) -> bool:
        with self._lock:
            return Rendition(semitones, vocals_on) in self._ready

    def is_switchable(self, semitones: int, vocals_on: bool = True) -> bool:
        """Whether this pitch and vocals state is declared in the song's master playlist.

        Every supported pitch is advertised to the player up front, whether
        or not it has been rendered yet, so the browser can switch to any
        of them. Only a pitch outside the declared range would need a new
        master playlist, and therefore a restart.
        """
        with self._lock:
            return Rendition(semitones, vocals_on) in self._declared

    def note_position(self, position: float) -> None:
        """Feed pacing the live playhead, so it knows how far ahead each
        rendition needs to be kept."""
        self._position = position

    def no_vocals_available(self) -> bool:
        """Whether the current song has a vocals-removed track yet, even a partial one."""
        return self._no_vocals_source() is not None

    def _no_vocals_source(self) -> tuple[str, bool] | None:
        """The current song's vocals-removed audio, as (path, still being written).

        Looked up each time rather than once at start: separation runs alongside
        playback, so a track can appear, and later finish, mid-song.
        """
        if self._vocal_separator is None or self._source_path is None:
            return None
        cached = self._vocal_separator.cached_track(self._source_path)
        if cached:
            return cached, False
        partial = self._vocal_separator.partial_track(self._source_path)
        return (partial, True) if partial else None

    def _open_no_vocals(self) -> tuple[str | None, BinaryIO | None]:
        """What a vocals-removed rendition renders from: a finished file's path, or
        the partial track's path with a handle open on it. (None, None) if neither."""
        for _attempt in range(2):
            source = self._no_vocals_source()
            if source is None:
                return None, None
            path, growing = source
            if not growing:
                return path, None
            try:
                return path, open(path, "rb")  # pylint: disable=consider-using-with
            except FileNotFoundError:
                # Separation finished and its partial track was swept between the
                # lookup and here: look again, and the cached track turns up.
                continue
        return None, None

    def _follow(self, partial: BinaryIO, path: str, proc: subprocess.Popen) -> None:
        """Feed a rendition the partial track as separation writes it, to the end.

        ffmpeg would take reaching the end of a file still being written for the
        end of the song, so it reads a pipe kept topped up from the file instead.
        """
        try:
            with partial:
                while not self._stop_event.is_set():
                    data = partial.read(1 << 16)
                    if data:
                        proc.stdin.write(data)
                        continue
                    if self._vocal_separator.partial_track(self._source_path) == path:
                        time.sleep(0.1)
                        continue
                    # Separation has finished, so whatever was written after the
                    # last read is all there is: hand it over and stop.
                    while data := partial.read(1 << 16):
                        proc.stdin.write(data)
                    break
        except (OSError, ValueError) as e:
            # The rendition was killed under us, e.g. the song ended.
            logging.debug(f"Stopped following the vocals-removed track: {e}")
        finally:
            try:
                proc.stdin.close()
            except OSError:
                pass

    def ensure_switchable(
        self,
        semitones: int,
        vocals_on: bool = True,
        position: float = 0,
        timeout: float = SWITCH_WAIT_TIMEOUT_SECONDS,
    ) -> bool:
        """Get a rendition playable enough to switch to at the playhead.

        The rendition has to cover where playback actually is, not just its
        opening: switching to one that has only rendered the first few
        seconds while the song is a minute in leaves the player waiting on
        a segment that doesn't exist yet, which stalls the video too.

        Doesn't need the rendition finished - its playlist grows as ffmpeg
        writes it, so anything past the playhead is enough to switch on.
        """
        fr = self._fr
        rendition = Rendition(semitones, vocals_on)
        if fr is None or not self.is_switchable(semitones, vocals_on):
            return False

        # Pre-rendering only covers a window around the starting key, so a
        # rendition outside it has nothing running yet and nothing queued to
        # wait for - start it here rather than leave the caller waiting on
        # a render that would never happen. Claiming it first stops pacing
        # suspending it back out from under this wait.
        with self._lock:
            self._awaited = rendition
        try:
            started = time.monotonic()
            if self._launch_render(fr, rendition, background=False) is None:
                # A vocals-removed track that hasn't started separating yet,
                # or a launch another thread is still in the middle of.
                with self._lock:
                    launching = rendition in self._rendering
                if not launching:
                    return False
            marker = f"{fr.stream_uid}_audio_{rendition_label(rendition)}_"
            playlist = audio_playlist_path(fr, rendition)
            needed = int((position + SWITCH_LOOKAHEAD_SECONDS) // HLS_SEGMENT_SECONDS) + 1

            deadline = time.monotonic() + timeout
            while True:
                if self._stop_event.is_set():
                    return False
                if os.path.exists(playlist):
                    # A finished rendition counts even if it has fewer
                    # segments than the playhead implies - near the end of a
                    # song there simply aren't any more to wait for.
                    if _count_segments(fr.tmp_dir, marker) >= needed or self._is_complete(
                        rendition
                    ):
                        logging.info(
                            f"Rendition {rendition_name(rendition)} switchable after "
                            f"{time.monotonic() - started:.1f}s"
                        )
                        self._set_active(rendition)
                        return True
                if time.monotonic() >= deadline:
                    logging.info(
                        f"Rendition {rendition_name(rendition)} not ready after "
                        f"{timeout:.0f}s, declining the switch"
                    )
                    return False
                time.sleep(READY_POLL_INTERVAL_SECONDS)
        finally:
            with self._lock:
                if self._awaited == rendition:
                    self._awaited = None

    def _set_active(self, rendition: Rendition) -> None:
        """Make one rendition the foreground render and push every other one down.

        Only the rendition being listened to has to keep pace with playback;
        the rest are discretionary. Without this sweep, stepping through keys
        leaves every pitch touched on the way at foreground priority,
        competing with the one actually playing - six quick steps means six
        rivals, which is enough to starve a later on-demand render.
        """
        with self._lock:
            self._active = rendition
            processes = dict(self._audio_processes)
        for other, proc in processes.items():
            if proc.poll() is not None:
                continue
            if other == rendition:
                restore_priority(proc)
            else:
                lower_priority(proc)

    def _is_complete(self, rendition: Rendition) -> bool:
        """Whether this rendition's ffmpeg finished writing successfully."""
        with self._lock:
            proc = self._audio_processes.get(rendition)
        return proc is not None and proc.poll() == 0

    def start(
        self, fr: "FileResolver", base_semitones: int, source_path: str | None = None
    ) -> PlaybackResult:
        """Start rendering video plus the base pitch, then keep the rest of
        the window paced ahead of the playhead while the song plays.

        Blocks only until video and the base pitch are ready to play - the
        same latency shape as the legacy single-stream path. The other
        windowed renditions are rendered by the pacing loop, which keeps them
        ahead of playback without racing them to the end of the song.

        Args:
            fr: The resolved song to render.
            base_semitones: The pitch playback starts at, with vocals on.
            source_path: The song's library path, which is what its separated
                track is cached under. Defaults to the resolved file.
        """
        from flask_babel import _

        self.kill_all()
        self._stop_event.clear()

        window = int(self.preferences.get_or_default("pitch_window_semitones"))
        cdg_pixel_scaling = self.preferences.get_or_default("cdg_pixel_scaling")
        base = Rendition(base_semitones, True)
        with self._lock:
            self._source_path = source_path or fr.file_path
        # Declared covers every supported pitch so none of them can force a
        # restart. The window only decides which ones get rendered ahead of
        # being asked for; the rest render on demand when picked.
        pitches = sorted({*range(MIN_SEMITONES, MAX_SEMITONES + 1), base_semitones})
        # The vocals-removed renditions are declared whenever separation is on,
        # even if this song's track is still being made: the master playlist is
        # only read once, so it can't gain them later. They just can't be
        # switched to until the track exists, and pacing skips them until then.
        modes = [True]
        if self._vocal_separator is not None and self._vocal_separator.mode != OFF:
            modes.append(False)
        declared = [Rendition(s, v) for v in modes for s in pitches]
        prerendered = [
            Rendition(s, v)
            for v in modes
            for s in range(base_semitones - window, base_semitones + window + 1)
            if MIN_SEMITONES <= s <= MAX_SEMITONES
        ]
        with self._lock:
            self._fr = fr
            self._declared = declared

        logging.info(
            f"Pitch pre-render: base={base_semitones}, window=±{window}, "
            f"vocals-off={'yes' if False in modes else 'no'}"
        )

        video_cmd = build_video_only_ffmpeg_cmd(
            fr,
            video_playlist_path(fr),
            f"{fr.tmp_dir}/{fr.stream_uid}_video_segment_%03d.m4s",
            f"{fr.stream_uid}_video_init.mp4",
            cdg_pixel_scaling,
        )
        self._video_process = video_cmd.run_async(pipe_stderr=True, pipe_stdin=True)
        video_ready = _wait_until_ready(
            fr.tmp_dir,
            f"{fr.stream_uid}_video_",
            video_playlist_path(fr),
            self._video_process,
            self._stop_event,
        )
        if not video_ready:
            self.kill_all()
            return PlaybackResult(success=False, error=_("Failed to prepare video stream"))

        if not self._render_one(fr, base, background=False):
            self.kill_all()
            return PlaybackResult(success=False, error=_("Failed to prepare audio stream"))
        self._set_active(base)

        master_path = f"{fr.tmp_dir}/{fr.stream_uid}.m3u8"
        with open(master_path, "w") as f:
            f.write(build_master_playlist(fr, declared, base))

        # Nearest-to-base first: singers nudge the key a step at a time
        # rather than jumping to the edge of the range, so the pitches most
        # likely to be picked next get their turn soonest. The same pitch
        # without vocals counts as half a step away: a toggle is about as
        # likely as a nudge, and both should be instant.
        with self._lock:
            self._position = 0
            self._window = sorted(
                prerendered,
                key=lambda r: abs(r.semitones - base_semitones) + (0 if r.vocals_on else 0.5),
            )
        logging.info(f"Pitch pre-render: pacing window {[rendition_name(r) for r in self._window]}")
        self._pace_thread = Thread(target=self._pace_renditions, args=(fr,), daemon=True)
        self._pace_thread.start()

        subtitle_url = None
        if fr.ass_file_path:
            subtitle_url = self._with_base_path(f"/subtitle/{fr.stream_uid}")

        return PlaybackResult(
            success=True,
            stream_url=self._with_base_path(f"/stream/{fr.stream_uid}.m3u8"),
            subtitle_url=subtitle_url,
            duration=fr.duration,
        )

    def _launch_render(
        self, fr: "FileResolver", rendition: Rendition, background: bool = True
    ) -> subprocess.Popen | None:
        """Start one rendition's ffmpeg, unless it is already running.

        Safe to call from both pacing and an on-demand switch, which can
        race for the same rendition. `background` sets this process's OS
        scheduling priority every time this is called for it, whether it
        was just started or was already running - so a render pacing
        started gets bumped back to normal priority the moment someone
        actually asks for it, rather than staying deprioritized while they
        wait on it. An already-running render that pacing suspended is
        resumed here, since a caller asking for it needs it making
        progress, not frozen.

        Returns None for a vocals-removed rendition whose track hasn't
        started separating yet, and while another thread is still spawning
        this rendition's ffmpeg.
        """
        with self._lock:
            existing = self._audio_processes.get(rendition)
            already_running = rendition in self._rendering

        if already_running:
            if existing is None:
                # Another thread claimed this rendition and is still spawning
                # its ffmpeg, which is only registered once it exists.
                # Spawning a second one here would orphan the first, untracked
                # and never killed, both writing the same segment files.
                return None
            proc = existing
            if not background:
                self._resume(rendition)
                logging.info(
                    f"Rendition {rendition_name(rendition)} already rendering, prioritizing it"
                )
        else:
            audio_source, partial = None, None
            if not rendition.vocals_on:
                audio_source, partial = self._open_no_vocals()
                if audio_source is None:
                    return None
            with self._lock:
                if rendition in self._rendering:
                    # Lost a race to another launch while opening the track.
                    if partial is not None:
                        partial.close()
                    return self._audio_processes.get(rendition)
                self._rendering.add(rendition)

            normalize_audio = self.preferences.get_or_default("normalize_audio")
            avsync = self.preferences.get_or_default("avsync")
            label = rendition_label(rendition)
            cmd = build_audio_only_ffmpeg_cmd(
                fr,
                rendition.semitones,
                audio_playlist_path(fr, rendition),
                f"{fr.tmp_dir}/{fr.stream_uid}_audio_{label}_segment_%03d.m4s",
                f"{fr.stream_uid}_audio_{label}_init.mp4",
                normalize_audio,
                avsync,
                None if partial else audio_source,
                audio_from_stdin=partial is not None,
            )
            proc = cmd.run_async(pipe_stderr=True, pipe_stdin=True)
            started = time.monotonic()
            with self._lock:
                self._audio_processes[rendition] = proc
                # It starts out running, so its running clock starts here
                # rather than at the first _resume.
                self._running_since[rendition] = started
                if partial is not None:
                    self._following.add(rendition)
            if partial is not None:
                Thread(
                    target=self._follow, args=(partial, audio_source, proc, rendition), daemon=True
                ).start()
            logging.info(
                f"Rendering {rendition_name(rendition)} "
                f"({'background' if background else 'on-demand'})"
            )
            Thread(
                target=self._log_full_completion, args=(rendition, proc, started), daemon=True
            ).start()

        if background:
            lower_priority(proc)
        else:
            restore_priority(proc)
        return proc

    def _follow(
        self, partial: BinaryIO, path: str, proc: subprocess.Popen, rendition: Rendition
    ) -> None:
        """Feed a rendition the partial track as separation writes it, to the end.

        ffmpeg would take reaching the end of a file still being written for the
        end of the song, so it reads a pipe kept topped up from the file instead.
        """
        try:
            with partial:
                while not self._stop_event.is_set():
                    data = partial.read(1 << 16)
                    if data:
                        proc.stdin.write(data)
                        continue
                    if self._vocal_separator.partial_track(self._source_path) == path:
                        time.sleep(0.1)
                        continue
                    # Separation has finished, so whatever was written after the
                    # last read is all there is: hand it over and stop.
                    while data := partial.read(1 << 16):
                        proc.stdin.write(data)
                    break
        except (OSError, ValueError) as e:
            # The rendition was killed under us, e.g. the song ended.
            logging.debug(f"Stopped following the vocals-removed track: {e}")
        finally:
            with self._lock:
                # From here it renders like any other rendition, and pacing
                # can take it back.
                self._following.discard(rendition)
            try:
                proc.stdin.close()
            except OSError:
                pass

    def _log_full_completion(
        self, rendition: Rendition, proc: subprocess.Popen, started: float
    ) -> None:
        """Log when a rendition's ffmpeg actually finishes writing the whole
        song - separate from "ready" above, which only needs the first few
        segments. Ready times alone can't tell a slow queue from a slow
        render; this is the number that answers that.

        Reports time spent actually running, not wall-clock: a paced
        rendition is suspended for most of its life, so wall-clock measures
        how long the song has been playing rather than what the render
        cost, which is worse than no number at all.
        """
        exit_code = proc.wait()
        if self._stop_event.is_set():
            # A nonzero exit here is us tearing this process down on
            # purpose (e.g. a restart superseded it), not worth logging.
            return
        running = self._running_total(rendition)
        elapsed = time.monotonic() - started
        name = rendition_name(rendition)
        if exit_code == 0:
            logging.info(
                f"Rendition {name} finished rendering (full song): "
                f"{running:.1f}s running, {elapsed:.1f}s elapsed"
            )
        else:
            logging.debug(
                f"Rendition {name} render process exited with code {exit_code} "
                f"after {running:.1f}s running"
            )

    def _render_one(
        self, fr: "FileResolver", rendition: Rendition, background: bool = True
    ) -> bool:
        """Render one audio-only rendition and mark it ready to play from."""
        label = rendition_label(rendition)
        started = time.monotonic()
        proc = self._launch_render(fr, rendition, background)
        if proc is None:
            return False
        ready = _wait_until_ready(
            fr.tmp_dir,
            f"{fr.stream_uid}_audio_{label}_",
            audio_playlist_path(fr, rendition),
            proc,
            self._stop_event,
        )
        if ready:
            with self._lock:
                self._ready.add(rendition)
            logging.info(
                f"Rendition {rendition_name(rendition)} ready after "
                f"{time.monotonic() - started:.1f}s"
            )
        return ready

    def _rendered_seconds(self, fr: "FileResolver", rendition: Rendition) -> float:
        """Roughly how much audio a rendition has on disk, from its segment count."""
        marker = f"{fr.stream_uid}_audio_{rendition_label(rendition)}_"
        return _count_segments(fr.tmp_dir, marker) * HLS_SEGMENT_SECONDS

    def _suspend(self, rendition: Rendition) -> None:
        """Freeze a rendition that is far enough ahead of the playhead."""
        with self._lock:
            proc = self._audio_processes.get(rendition)
            if proc is None or rendition in self._suspended:
                return
            self._suspended.add(rendition)
            running_since = self._running_since.pop(rendition, None)
            if running_since is not None:
                self._running_seconds[rendition] = self._running_seconds.get(rendition, 0) + (
                    time.monotonic() - running_since
                )
        if proc.poll() is None:
            suspend_process(proc)

    def _resume(self, rendition: Rendition) -> None:
        """Let a frozen rendition carry on from where it was suspended."""
        with self._lock:
            proc = self._audio_processes.get(rendition)
            if proc is None or rendition not in self._suspended:
                return
            self._suspended.discard(rendition)
            self._running_since[rendition] = time.monotonic()
        if proc.poll() is None:
            resume_process(proc)

    def _running_total(self, rendition: Rendition) -> float:
        """How long this rendition has actually been running, excluding the
        time it spent suspended."""
        with self._lock:
            total = self._running_seconds.get(rendition, 0)
            running_since = self._running_since.get(rendition)
            if running_since is not None:
                total += time.monotonic() - running_since
            return total

    def _pace_order(self) -> list[Rendition]:
        """Windowed renditions in the order they get their turn: whatever is
        playing first, since that one must never fall behind the playhead."""
        with self._lock:
            window = list(self._window)
            active = self._active
        if active in window:
            window.remove(active)
            window.insert(0, active)
        return window

    def _can_pace(self, rendition: Rendition) -> bool:
        """Whether pacing should count this rendition at all right now.

        A vocals-removed rendition is skipped until its track has started
        separating, and while it follows a track still being written, since
        separation decides its speed and holding the slot would only stall
        the other renditions behind it.
        """
        with self._lock:
            if rendition in self._following:
                return False
            started = rendition in self._audio_processes
        return rendition.vocals_on or started or self.no_vocals_available()

    def _neediest(self, fr: "FileResolver", threshold: float) -> Rendition | None:
        """The first unfinished rendition short of `threshold` seconds of
        audio, in the order renditions get their turn."""
        for rendition in self._pace_order():
            if not self._can_pace(rendition) or self._is_complete(rendition):
                continue
            if rendition not in self._audio_processes:
                return rendition
            if self._rendered_seconds(fr, rendition) < threshold:
                return rendition
        return None

    def _pace_once(self, fr: "FileResolver") -> None:
        """Give the single running slot to the rendition that needs it most,
        and freeze the rest.

        Renders run several times faster than playback, so nothing needs to
        run continuously: a rendition is let go until it holds
        PACE_LEAD_SECONDS past the playhead, then suspended outright. Only
        one runs at a time, which is what keeps the window's cost to one
        render's worth of CPU instead of every pitch racing to the end of
        the song at once.

        Being switchable comes first, for all of them, before any one of
        them builds slack: a rendition still short of PACE_MIN_LEAD_SECONDS
        cannot be switched to at all, so it outranks one that is merely
        below its full lead. Without that split the window filled strictly
        in order, and the pitches at the end of it were still unrendered a
        minute into the song.

        Renditions following a track separation is still writing are left
        running: they can't get ahead of separation anyway.
        """
        runner = self._neediest(fr, self._position + PACE_MIN_LEAD_SECONDS)
        if runner is None:
            runner = self._neediest(fr, self._position + PACE_LEAD_SECONDS)

        awaited = self._awaited
        for rendition in self._pace_order():
            with self._lock:
                following = rendition in self._following
            # A rendition someone is blocked on keeps running however far
            # ahead it is - the wait is on it covering the playhead right now.
            if rendition == runner or rendition == awaited or following:
                if rendition in self._audio_processes:
                    self._resume(rendition)
                else:
                    self._launch_render(fr, rendition, background=True)
            else:
                self._suspend(rendition)

    def _pace_renditions(self, fr: "FileResolver") -> None:
        """Keep every windowed rendition rendered a bounded distance past
        the playhead for as long as the song is playing."""
        while not self._stop_event.is_set():
            self._pace_once(fr)
            time.sleep(PACE_POLL_INTERVAL_SECONDS)

    def kill_all(self) -> None:
        """Tear down every process this manager owns (video + all audio renditions)."""
        self._stop_event.set()
        with self._lock:
            audio_processes = list(self._audio_processes.values())
            self._audio_processes.clear()
            self._ready.clear()
            self._rendering.clear()
            self._suspended.clear()
            self._following.clear()
            self._running_seconds.clear()
            self._running_since.clear()
            self._active = None
            self._awaited = None
            self._declared = []
            self._window = []
            self._position = 0
            self._source_path = None
            self._fr = None
            video_process = self._video_process
            self._video_process = None
        _terminate_all([p for p in (video_process, *audio_processes) if p is not None])
        if self._pace_thread and self._pace_thread.is_alive():
            self._pace_thread.join(timeout=1)
