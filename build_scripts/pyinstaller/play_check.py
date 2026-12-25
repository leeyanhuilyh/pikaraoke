"""Plays the current song like a browser would, to check the stream keeps going.

Registers as the splash screen and reports its playback position over Socket.IO,
which is what paces the renders, then fetches the HLS master playlist and keeps
polling the video and default audio playlists and their new segments, like
hls.js does, for the given number of seconds. Needs python-socketio[client].
Exits non-zero at the first failed request, or when a playlist still being
written covers less than the time played, which a player shows as a frozen song.
"""

import json
import sys
import time
import urllib.error
import urllib.request

import socketio

base, seconds = sys.argv[1], float(sys.argv[2])
splash = socketio.Client()
splash.connect(base)
splash.emit("register_splash")


def get(path: str) -> bytes:
    with urllib.request.urlopen(base + path, timeout=15) as response:
        return response.read()


url = None
for _attempt in range(30):
    url = json.loads(get("/now_playing"))["now_playing_url"]
    if url:
        break
    time.sleep(1)
if not url:
    sys.exit("Nothing started playing")
print(f"Playing {url}", flush=True)

master = get(url).decode()
# What a browser plays: the video and the default audio rendition
playlists = [
    "/stream/" + line.split('URI="')[1].split('"')[0]
    for line in master.splitlines()
    if line.startswith("#EXT-X-MEDIA") and "DEFAULT=YES" in line
] + ["/stream/" + line for line in master.splitlines() if line and not line.startswith("#")]
print(f"Following {playlists}", flush=True)
fetched: set[str] = set()
start = time.time()
path = url
try:
    while time.time() - start < seconds:
        for playlist in playlists:
            path = playlist
            splash.emit("playback_position", time.time() - start)
            body = get(playlist).decode()
            played = time.time() - start
            covered = sum(
                float(line[len("#EXTINF:") :].split(",")[0])
                for line in body.splitlines()
                if line.startswith("#EXTINF:")
            )
            if "#EXT-X-ENDLIST" not in body and covered < played:
                sys.exit(f"{played:5.1f}s into the song, {playlist} only covers {covered:.1f}s")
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
print(f"Played {seconds:.0f}s: {len(fetched)} files fetched", flush=True)
