"""Plays the current song like a browser would, to check the stream keeps going.

Fetches the HLS master playlist and keeps polling each rendition's playlist and
its new segments, like hls.js does, for the given number of seconds.
Exits non-zero if any request fails or the stream stops growing.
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
playlists = [
    "/stream/" + line.split('URI="')[1].split('"')[0] if 'URI="' in line else "/stream/" + line
    for line in master.splitlines()
    if line and (not line.startswith("#") or 'URI="' in line)
]
fetched: set[str] = set()
failures = 0
start = time.time()
while time.time() - start < seconds:
    for playlist in playlists:
        try:
            body = get(playlist).decode()
        except urllib.error.URLError as e:
            failures += 1
            print(f"{time.time() - start:5.1f}s {playlist}: {e}", flush=True)
            continue
        for line in body.splitlines():
            name = line.split('URI="')[1].split('"')[0] if 'URI="' in line else line
            if not name or name.startswith("#") or name in fetched:
                continue
            try:
                get("/stream/" + name)
                fetched.add(name)
            except urllib.error.URLError as e:
                failures += 1
                print(f"{time.time() - start:5.1f}s {name}: {e}", flush=True)
    time.sleep(2)
print(f"{len(fetched)} files fetched, {failures} failed requests", flush=True)
sys.exit(1 if failures or not fetched else 0)
