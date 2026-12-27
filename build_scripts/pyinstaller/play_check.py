"""Plays the current song like a browser would, switching key and vocals as it goes.

Registers as the splash screen and reports its playback position over Socket.IO,
which is what paces the renders, then follows the video playlist and whichever
audio rendition is selected, fetching new segments like hls.js does, for the
given number of seconds. Every few seconds it changes the key or the vocals
through the same routes the remote uses, and follows the switch.

Exits non-zero at the first failed request, when a playlist still being written
covers less than the time played (which a player shows as a frozen song), or
when not every switch could be made. Needs python-socketio[client].
"""

import glob
import json
import os
import sys
import time
import urllib.error
import urllib.request

import socketio

SWITCH_EVERY_SECONDS = 6
# Key changes, with vocals off and back on twice; vocals wait for separation
SWITCHES = ["transpose/1", "transpose/2", "vocals/off", "transpose/-1", "transpose/3"]
SWITCHES += ["vocals/on", "transpose/0", "vocals/off", "transpose/-2", "vocals/on"]

base, seconds = sys.argv[1], float(sys.argv[2])
# The songs folder, to report how far vocal separation has got
songs = sys.argv[3] if len(sys.argv) > 3 else None
PCM_BYTES_PER_SECOND = 44100 * 2 * 2


def get(path: str) -> bytes:
    with urllib.request.urlopen(base + path, timeout=30) as response:
        return response.read()


def separated_seconds() -> float | None:
    partials = glob.glob(os.path.join(songs, ".stems", "*.partial.pcm")) if songs else []
    return max((os.path.getsize(p) / PCM_BYTES_PER_SECOND for p in partials), default=None)


def post(path: str) -> None:
    request = urllib.request.Request(base + path, method="POST")
    with urllib.request.urlopen(request, timeout=30) as response:
        response.read()


def now_playing() -> dict:
    return json.loads(get("/now_playing"))


def covered_seconds(playlist: str) -> float:
    return sum(
        float(line[len("#EXTINF:") :].split(",")[0])
        for line in playlist.splitlines()
        if line.startswith("#EXTINF:")
    )


splash = socketio.Client()
splash.connect(base)
splash.emit("register_splash")

url = None
for _attempt in range(30):
    url = now_playing()["now_playing_url"]
    if url:
        break
    time.sleep(1)
if not url:
    sys.exit("Nothing started playing")
print(f"Playing {url}", flush=True)

master = get(url).decode()
audio = {
    line.split('NAME="')[1].split('"')[0]: "/stream/" + line.split('URI="')[1].split('"')[0]
    for line in master.splitlines()
    if line.startswith("#EXT-X-MEDIA")
}
video = ["/stream/" + line for line in master.splitlines() if line and not line.startswith("#")]
print(f"{len(audio)} audio renditions declared", flush=True)

fetched: set[str] = set()
start = time.time()
next_switch = start + 10
next_report = start
switches = list(SWITCHES)
switchable_at = None
path = url
try:
    while time.time() - start < seconds:
        np = now_playing()
        played = time.time() - start
        if time.time() >= next_report:
            separated = separated_seconds()
            done = "none" if separated is None else f"{separated:.0f}s"
            print(f"{played:5.1f}s played, {done} separated", flush=True)
            next_report = time.time() + 10
        if switchable_at is None and np["vocals_switchable"]:
            switchable_at = played
            print(f"{played:5.1f}s vocals switchable", flush=True)
        if switches and time.time() >= next_switch:
            switch = switches[0]
            if switch != "vocals/off" or np["vocals_switchable"]:
                path = "/" + switch
                asked = time.time()
                post(path)
                np = now_playing()
                kind, value = switch.split("/")
                if kind == "transpose":
                    made = np["now_playing_transpose"] == int(value)
                else:
                    made = np["now_playing_vocals"] == (value == "on")
                if made:
                    switches.pop(0)
                outcome = "switched" if made else "refused"
                print(
                    f"{played:5.1f}s {outcome} {switch} in {time.time() - asked:.1f}s", flush=True
                )
            next_switch = time.time() + SWITCH_EVERY_SECONDS
        vocals = "off" if np["now_playing_vocals"] is False else "on"
        track = f"{np['now_playing_transpose']}:{vocals}"
        splash.emit("playback_position", played)
        for playlist in [audio[track]] + video:
            path = playlist
            body = get(playlist).decode()
            covered = covered_seconds(body)
            if "#EXT-X-ENDLIST" not in body and covered < played:
                sys.exit(f"{played:5.1f}s into the song, {track} only covers {covered:.1f}s")
            for line in body.splitlines():
                name = line.split('URI="')[1].split('"')[0] if 'URI="' in line else line
                if name and not name.startswith("#") and name not in fetched:
                    path = "/stream/" + name
                    get(path)
                    fetched.add(name)
        time.sleep(1)
except (urllib.error.URLError, OSError) as e:
    sys.exit(f"{time.time() - start:5.1f}s into the song, {path} failed: {e}")
finally:
    splash.disconnect()
switchable = "never" if switchable_at is None else f"after {switchable_at:.0f}s"
print(
    f"Played {seconds:.0f}s: {len(fetched)} files fetched, "
    f"{len(SWITCHES) - len(switches)} of {len(SWITCHES)} switches made, "
    f"vocals switchable {switchable}",
    flush=True,
)
sys.exit(1 if switches else 0)
