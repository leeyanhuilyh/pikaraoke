"""Entry point of the standalone Windows build.

The app runs its helpers as `sys.executable -m <module>` (yt-dlp, the vocal
separator). In the build sys.executable is pikaraoke.exe, so the executable
accepts that same `-m <module>` form and runs the bundled module.
"""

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


def main() -> None:
    """Put the bundled tools on PATH, then run a helper module or the app."""
    # ffmpeg and deno, found by name exactly like installed tools
    bundle_dir = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    bin_dir = os.path.join(bundle_dir, "bin")
    os.environ["PATH"] = bin_dir + os.pathsep + os.environ.get("PATH", "")

    if sys.argv[1:2] == ["--diag-file"]:  # TEMPORARY diagnostic
        path = sys.argv[2]
        sys.argv = [path]
        with open(path, encoding="utf-8") as f:
            exec(compile(f.read(), path, "exec"), {"__name__": "__main__"})
        return
    if not run_module_from_argv(sys.argv):
        from pikaraoke.app import main as app_main

        app_main()


if __name__ == "__main__":
    main()
