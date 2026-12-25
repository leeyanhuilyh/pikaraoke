"""Entry point of the standalone Windows build.

The app runs its helpers as `sys.executable -m <module>` (yt-dlp, the vocal
separator). In the build sys.executable is pikaraoke.exe, so the executable
accepts that same `-m <module>` form and runs the bundled module.
"""

import ctypes
import os
import runpy
import sys


def run_module_from_argv(argv: list[str]) -> bool:
    """Run `<exe> -m <module> [args]` like Python would. False if argv is not that form."""
    if len(argv) < 3 or argv[1] != "-m":
        return False
    sys.argv = [argv[0]] + argv[3:]
    runpy.run_module(argv[2], run_name="__main__", alter_sys=True)
    return True


def keep_std_handles_in_step() -> None:
    """Have the C runtime update Windows' std handles when stdin/out/err are reopened.

    The bootloader never tells ucrtbase (the C runtime Python uses) that this is a
    console app, so os.dup2() onto stderr closes the old handle without registering
    the new one. sounddevice does exactly that while loading PortAudio, and every
    later subprocess that inherits stderr, yt-dlp included, then fails with
    "[WinError 50] The request is not supported".
    """
    if sys.platform == "win32":
        ctypes.cdll.ucrtbase._set_app_type(1)  # _crt_console_app


def main() -> None:
    """Put the bundled tools on PATH, then run a helper module or the app."""
    keep_std_handles_in_step()
    # ffmpeg and deno, found by name exactly like installed tools
    bundle_dir = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    bin_dir = os.path.join(bundle_dir, "bin")
    os.environ["PATH"] = bin_dir + os.pathsep + os.environ.get("PATH", "")

    if not run_module_from_argv(sys.argv):
        from pikaraoke.app import main as app_main

        app_main()


if __name__ == "__main__":
    main()
