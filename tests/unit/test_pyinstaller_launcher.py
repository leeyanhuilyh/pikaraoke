"""Unit tests for the standalone build's entry point."""

import importlib.util
import os
import sys
from unittest.mock import patch

LAUNCHER_PATH = os.path.join(
    os.path.dirname(__file__), "..", "..", "build_scripts", "pyinstaller", "launcher.py"
)
_spec = importlib.util.spec_from_file_location("pyinstaller_launcher", LAUNCHER_PATH)
launcher = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(launcher)


class TestRunModuleFromArgv:
    """Tests for run_module_from_argv, which lets pikaraoke.exe stand in for python."""

    def test_runs_module_with_its_own_arguments(self):
        """`pikaraoke.exe -m yt_dlp --version` runs yt_dlp with argv [exe, --version]."""
        seen_argv = []
        with (
            patch.object(sys, "argv", list(sys.argv)),
            patch.object(launcher.runpy, "run_module") as run_module,
        ):
            run_module.side_effect = lambda *a, **k: seen_argv.extend(sys.argv)
            assert launcher.run_module_from_argv(["pikaraoke.exe", "-m", "yt_dlp", "--version"])
        run_module.assert_called_once_with("yt_dlp", run_name="__main__", alter_sys=True)
        assert seen_argv == ["pikaraoke.exe", "--version"]

    def test_app_arguments_are_left_alone(self):
        """Anything else is the app's own command line."""
        with patch.object(launcher.runpy, "run_module") as run_module:
            assert not launcher.run_module_from_argv(["pikaraoke.exe", "-p", "5555"])
            assert not launcher.run_module_from_argv(["pikaraoke.exe", "-m"])
        run_module.assert_not_called()
