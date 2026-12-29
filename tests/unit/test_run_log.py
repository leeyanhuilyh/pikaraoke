"""Tests for saving each run's console output and clearing out old logs."""

import faulthandler
import logging
import os
import subprocess
import sys
import threading
import zipfile
from pathlib import Path
from unittest.mock import patch

import pytest

from pikaraoke.lib import run_log

REPO = Path(__file__).resolve().parents[2]


@pytest.fixture
def folder(tmp_path):
    return tmp_path / "logs"


@pytest.fixture(autouse=True)
def restore_process_state():
    """start_logging replaces streams and handlers that belong to the test runner."""
    stdout, stderr = sys.stdout, sys.stderr
    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    yield
    faulthandler.enable(sys.__stderr__)
    sys.stdout, sys.stderr = stdout, stderr
    root.handlers[:] = handlers
    root.setLevel(level)


def _old_logs(folder: Path, count: int) -> list[Path]:
    """Logs of earlier runs, oldest first."""
    folder.mkdir(exist_ok=True)
    paths = [folder / f"pikaraoke-20260101-0000{i:02d}-{i + 1}-1.log" for i in range(count)]
    for i, path in enumerate(paths):
        path.write_text(f"run {i}")
        os.utime(path, (1_000_000 + i, 1_000_000 + i))
    return paths


class TestCleanup:
    def test_keeps_the_newest_and_this_run(self, folder):
        old = _old_logs(folder, 15)

        run_log.RunLog(folder)

        left = run_log.saved_logs(folder)
        assert len(left) == run_log.MAX_LOG_FILES
        assert left[1:] == old[: -run_log.MAX_LOG_FILES : -1]

    def test_leaves_everything_else_alone(self, folder):
        _old_logs(folder, 15)
        others = [
            folder / "notes.log",
            folder / "pikaraoke.log",
            folder / "pikaraoke-20260101-000000-1-1.log.bak",
        ]
        for path in others:
            path.write_text("mine")
            os.utime(path, (1, 1))
        (folder / "pikaraoke-20200101-000000-1-1.log").mkdir()

        run_log.RunLog(folder)

        assert all(path.exists() for path in others)
        assert (folder / "pikaraoke-20200101-000000-1-1.log").is_dir()

    def test_keeps_this_run_when_the_clock_is_behind(self, folder):
        """A Raspberry Pi can start up with a date before its last run."""
        for path in _old_logs(folder, 15):
            os.utime(path, (4_000_000_000, 4_000_000_000))

        log = run_log.RunLog(folder)
        log.write("still here\n")

        assert "still here" in [p.read_text() for p in run_log.saved_logs(folder)][-1]
        assert len(run_log.saved_logs(folder)) == run_log.MAX_LOG_FILES

    def test_a_log_that_cannot_be_deleted_does_not_stop_the_start(self, folder):
        """Windows refuses to delete a log that another running copy has open."""
        _old_logs(folder, 15)

        with patch.object(Path, "unlink", side_effect=PermissionError):
            run_log.RunLog(folder).write("started\n")

        assert run_log.saved_logs(folder)[0].read_text() == "started\n"


class TestFullFile:
    def test_continues_in_a_new_file_and_stays_within_the_limits(self, folder, monkeypatch):
        monkeypatch.setattr(run_log, "MAX_LOG_BYTES", 100)
        monkeypatch.setattr(run_log, "MAX_LOG_FILES", 3)
        log = run_log.RunLog(folder)

        for i in range(200):
            log.write(f"line {i:04d}\n")

        left = run_log.saved_logs(folder)
        assert len(left) == 3
        assert all(path.stat().st_size <= 100 + len("line 0000\n") for path in left)
        assert "line 0199" in "".join(path.read_text() for path in left)


class TestStartLogging:
    @pytest.fixture(autouse=True)
    def use_folder(self, folder, monkeypatch):
        monkeypatch.setattr(run_log, "logs_dir", lambda: folder)

    def _start(self):
        logging.getLogger().handlers[:] = []  # pytest's, which would stop basicConfig
        run_log.start_logging(logging.INFO)

    def test_saves_logging_prints_and_tracebacks(self, folder, capsys):
        self._start()
        logging.info("from logging")
        logging.debug("too detailed")
        print("from print")
        thread = threading.Thread(target=lambda: 1 / 0)
        # pytest collects thread exceptions itself; the default hook prints them
        with patch.object(threading, "excepthook", threading.__excepthook__):
            thread.start()
            thread.join()

        saved = run_log.saved_logs(folder)[0].read_text()
        assert "INFO: from logging\n" in saved
        assert "from print\n" in saved
        assert "ZeroDivisionError" in saved
        assert "too detailed" not in saved
        console = capsys.readouterr()
        assert console.out == "from print\n"
        assert "INFO: from logging\n" in console.err
        assert "ZeroDivisionError" in console.err

    def test_starts_without_a_file_when_none_can_be_made(self, folder, capsys):
        folder.write_text("a file where the folder should be")

        self._start()
        logging.info("still running")

        err = capsys.readouterr().err
        assert "not saved" in err
        assert "still running" in err

    def test_a_full_disk_is_reported_once_and_the_app_goes_on(self, capsys):
        self._start()

        with patch.object(run_log.RunLog, "write", side_effect=OSError("No space left")):
            print("one")
            print("two")

        out = capsys.readouterr().out
        assert out.count("No space left") == 1
        assert "one\n" in out and "two\n" in out

    def test_a_character_the_console_cannot_show_is_still_saved(self, folder):
        class OldConsole:
            def write(self, text):
                text.encode("cp1252")

        sys.stdout = OldConsole()
        self._start()
        with pytest.raises(UnicodeEncodeError):
            sys.stdout.write("告白氣球\n")

        assert "告白氣球" in run_log.saved_logs(folder)[0].read_text(encoding="utf-8")


def test_lines_are_on_disk_when_the_process_dies(tmp_path):
    """A crash or a kill gives the app no chance to flush or close anything."""
    script = (
        "import faulthandler, logging\n"
        "from pikaraoke.lib.run_log import start_logging\n"
        "start_logging(logging.INFO)\n"
        "logging.info('last words')\n"
        "faulthandler._sigsegv()\n"
    )
    env = {**os.environ, "HOME": str(tmp_path), "APPDATA": str(tmp_path)}
    result = subprocess.run(
        [sys.executable, "-c", script], cwd=REPO, env=env, capture_output=True, check=False
    )

    assert result.returncode != 0
    [log] = tmp_path.rglob("logs/*.log")
    assert "last words" in log.read_text()
    assert "Segmentation fault" in log.read_text() or "access violation" in log.read_text()


def test_zip_holds_every_saved_log_and_nothing_else(folder):
    old = _old_logs(folder, 3)
    (folder / "notes.txt").write_text("mine")

    with zipfile.ZipFile(run_log.zip_logs(folder)) as zipped:
        assert sorted(zipped.namelist()) == [path.name for path in old]
        assert zipped.read(old[2].name) == b"run 2"
