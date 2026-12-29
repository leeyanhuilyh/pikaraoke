# PyInstaller spec for the standalone Windows build (a folder, not a single exe,
# so it starts fast and onnxruntime's DLLs load normally). Run it through
# build.ps1, which first puts ffmpeg.exe and deno.exe in build/tools.
import glob
import os

from PyInstaller.utils.hooks import collect_data_files

repo_root = os.path.abspath(os.path.join(SPECPATH, "..", ".."))
tools = glob.glob(os.path.join(repo_root, "build", "tools", "*"))

a = Analysis(
    [os.path.join(SPECPATH, "launcher.py")],
    pathex=[repo_root],
    binaries=[(tool, "bin") for tool in tools],
    datas=collect_data_files("pikaraoke") + collect_data_files("yt_dlp_ejs"),
    hiddenimports=[
        # Run as `-m` subprocesses, so nothing imports them for PyInstaller to find
        "pikaraoke.lib.mdx",
        "yt_dlp.__main__",
        # Flask-SocketIO loads its async driver by name at runtime
        "engineio.async_drivers.gevent",
    ],
    # sympy (and mpmath, which it needs) come with onnxruntime-directml for model
    # conversion tools the app never uses.
    excludes=["tkinter", "sympy", "mpmath"],
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    exclude_binaries=True,
    name="pikaraoke",
    icon=os.path.join(repo_root, "pikaraoke", "static", "icons", "logo.ico"),
    console=True,
    upx=False,
)
coll = COLLECT(exe, a.binaries, a.datas, name="PiKaraoke", upx=False)
