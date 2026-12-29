"""Saves the console output of each run to a log file, and clears out old ones.

Everything the app writes to the console goes through sys.stdout and sys.stderr:
logging, print, and the tracebacks of every thread, greenlet and request. Copying
those two streams saves all of it, where a logging handler would miss the rest.
"""

import faulthandler
import io
import logging
import os
import re
import sys
import time
import zipfile
from pathlib import Path
from typing import TextIO

from pikaraoke.lib.get_platform import get_data_directory

# Together, the most disk space the logs can take. A run that fills a file carries
# on in a new one, so what led up to a problem is always there.
MAX_LOG_FILES = 10
MAX_LOG_BYTES = 5 * 1024 * 1024

# pikaraoke-<date>-<time>-<process id>-<part>.log
_LOG_NAME = re.compile(r"pikaraoke-\d{8}-\d{6}-\d+-\d+\.log")


def logs_dir() -> Path:
    """Where the logs are saved, e.g. %APPDATA%/pikaraoke/logs on Windows."""
    return Path(get_data_directory()) / "logs"


def saved_logs(folder: Path) -> list[Path]:
    """The app's own log files in `folder`, newest first."""
    if not folder.is_dir():
        return []
    logs = [p for p in folder.iterdir() if _LOG_NAME.fullmatch(p.name) and p.is_file()]
    return sorted(logs, key=_modified, reverse=True)


def _modified(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except FileNotFoundError:
        return 0.0  # another running copy has just cleared it out


def remove_old_logs(folder: Path, current: Path) -> None:
    """Delete the oldest logs beyond MAX_LOG_FILES, never the one being written.

    `current` is set apart because its date can't be trusted to be the newest: a
    Raspberry Pi has no clock of its own and can start up in the past.
    """
    others = [path for path in saved_logs(folder) if path != current]
    for path in others[MAX_LOG_FILES - 1 :]:
        try:
            path.unlink()
        except OSError:
            # Windows won't delete a file another running copy has open. Not logged:
            # this runs in the middle of writing a log line. The next start retries.
            continue


def zip_logs(folder: Path) -> io.BytesIO:
    """All the saved logs in one zip, ready to send."""
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED, strict_timestamps=False) as zipped:
        for path in saved_logs(folder):
            zipped.write(path, path.name)
    archive.seek(0)
    return archive


class RunLog:
    """This run's log file, continued in a new file each time one is full."""

    def __init__(self, folder: Path) -> None:
        folder.mkdir(parents=True, exist_ok=True)
        self._folder = folder
        # The process id keeps two copies started in the same second apart
        self._run_name = f"pikaraoke-{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}"
        self._part = 0
        self._file = self._open_next()

    def _open_next(self) -> TextIO:
        path = self._folder / f"{self._run_name}-{self._part + 1}.log"
        # Line buffered, so every line has left the app before a freeze or a crash
        # pylint: disable-next=consider-using-with
        file = open(path, "w", encoding="utf-8", errors="backslashreplace", buffering=1)
        self._part += 1
        # A crash in native code prints no Python traceback, so have one written here
        faulthandler.enable(file)
        remove_old_logs(self._folder, current=path)
        return file

    def write(self, text: str) -> None:
        """Append to the log, first moving to a new file if this one is full."""
        if os.fstat(self._file.fileno()).st_size >= MAX_LOG_BYTES:
            full, self._file = self._file, self._open_next()
            full.close()
        self._file.write(text)


class _LoggedStream:
    """A console stream that also writes to the run's log."""

    def __init__(self, console: TextIO, log: RunLog) -> None:
        self._console = console
        self._log = log
        self._failed = False

    def write(self, text: str) -> int:
        """Write to the log, then to the console."""
        # The log goes first: the console can block, or not support a character
        try:
            self._log.write(text)
        except OSError as e:
            # E.g. a full disk. Keep trying, since space may free up, but say so once.
            if not self._failed:
                self._console.write(f"Could not write to the log file: {e}\n")
            self._failed = True
        return self._console.write(text)

    def __getattr__(self, name: str) -> object:
        return getattr(self._console, name)


def start_logging(log_level: int) -> None:
    """Send logging to the console, and everything on the console to a new log file.

    The app starts without a log file if one can't be made.
    """
    failure = None
    try:
        log = RunLog(logs_dir())
        sys.stdout = _LoggedStream(sys.stdout, log)
        sys.stderr = _LoggedStream(sys.stderr, log)
    except OSError as e:
        failure = e  # logged below, once logging is set up

    logging.basicConfig(
        format="[%(asctime)s] %(levelname)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        level=log_level,
    )
    if failure:
        logging.warning(f"Logs of this run are not saved: {failure}")
