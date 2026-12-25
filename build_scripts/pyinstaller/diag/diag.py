# TEMPORARY diagnostic for WinError 50; removed before review.
import sys

import _winapi

from gevent import monkey

monkey.patch_all()
import subprocess  # noqa: E402

yt = [sys.executable, "-m", "yt_dlp", "--version"]


def handles(stage):
    for name, n in (("in", _winapi.STD_INPUT_HANDLE), ("out", _winapi.STD_OUTPUT_HANDLE), ("err", _winapi.STD_ERROR_HANDLE)):
        h = _winapi.GetStdHandle(n)
        try:
            import ctypes
            t = ctypes.windll.kernel32.GetFileType(ctypes.c_void_p(h))
        except Exception as e:  # noqa
            t = repr(e)
        try:
            d = _winapi.DuplicateHandle(_winapi.GetCurrentProcess(), h, _winapi.GetCurrentProcess(), 0, 1, _winapi.DUPLICATE_SAME_ACCESS)
            _winapi.CloseHandle(d)
            ok = "dup ok"
        except OSError as e:
            ok = f"dup FAIL {e}"
        print(f"[{stage}] std{name}={h} type={t} {ok}", flush=True)
    try:
        print(f"[{stage}] yt-dlp:", subprocess.check_output(yt).strip(), flush=True)
    except Exception as e:  # noqa
        print(f"[{stage}] yt-dlp FAIL: {e!r}", flush=True)


handles("start")
import pikaraoke.app  # noqa: E402,F401

handles("after app import")
from pikaraoke.lib.get_platform import has_js_runtime  # noqa: E402
from pikaraoke.lib.ffmpeg import is_ffmpeg_installed  # noqa: E402

print("ffmpeg", is_ffmpeg_installed(), "js", has_js_runtime())
handles("after ffmpeg check")
