"""Plays the current song like a browser would, to check the stream keeps going.

Fetches the HLS master playlist and keeps polling the video and default audio
playlists and their new segments, like hls.js does, for the given number of seconds.
Exits non-zero at the first failed request, or when a playlist that is still
being written stops growing, which is what a player sees as a frozen song.
"""

import json
import sys
import time
import urllib.error
import urllib.request

base, seconds = sys.argv[1], float(sys.argv[2])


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
STALL_SECONDS = 15
fetched: set[str] = set()
last_change: dict[str, tuple[str, float]] = {}
start = time.time()
path = url
try:
    while time.time() - start < seconds:
        for playlist in playlists:
            path = playlist
            body = get(playlist).decode()
            now = time.time()
            if last_change.get(playlist, ("", 0))[0] != body:
                last_change[playlist] = (body, now)
            elif "#EXT-X-ENDLIST" not in body and now - last_change[playlist][1] > STALL_SECONDS:
                sys.exit(f"{now - start:5.1f}s into the song, {playlist} stopped growing")
            for line in body.splitlines():
                name = line.split('URI="')[1].split('"')[0] if 'URI="' in line else line
                if name and not name.startswith("#") and name not in fetched:
                    path = "/stream/" + name
                    get(path)
                    fetched.add(name)
        time.sleep(1)
except (urllib.error.URLError, OSError) as e:
    sys.exit(f"{time.time() - start:5.1f}s into the song, {path} failed: {e}")
print(f"Played {seconds:.0f}s: {len(fetched)} files fetched", flush=True)
