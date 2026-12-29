import json, subprocess, sys, time
from concurrent.futures import ThreadPoolExecutor
from pikaraoke.lib.lyrics_manager import find_lyrics, summary
from pikaraoke.lib.lyrics_matcher import SongName
from pikaraoke.lib.lrc import parse_lrc
from pikaraoke.lib.lrclib import Lrclib, LrclibUnavailable
def yt(q):
    out = subprocess.run([sys.executable, "-m", "yt_dlp", "--flat-playlist", "-j", f"ytsearch1:{q}"], capture_output=True, text=True)
    try:
        v = json.loads(out.stdout.splitlines()[0]); return (v["title"], v["duration"])
    except Exception:
        print("yt search failed", q, out.stderr[-200:])
qs = [q for q in open("scripts/live_queries.txt", encoding="utf-8").read().split("\n") if q]
with ThreadPoolExecutor(4) as pool:
    songs = [s for s in pool.map(yt, qs) if s]
lib = Lrclib(); n = dict(found=0, synced_fits=0)
for name, dur in songs:
    t = time.time(); before = lib._last_request
    try:
        found = find_lyrics(name, dur, lib)
    except LrclibUnavailable as e:
        print(name, "UNAVAILABLE", e); continue
    n["found"] += bool(found); fits = bool(found) and found[0][0].timing == "fits" and bool(found[0][1].synced)
    n["synced_fits"] += fits
    print(f"\n{name} [{dur}s] {time.time()-t:.1f}s\n   {summary(found)}")
    for m, r in found[1:4]: print("      also", r.artist, "-", r.title, m.length_difference, m.artist_confirmed, bool(r.synced))
    if found and found[0][1].synced:
        ls = parse_lrc(found[0][1].synced); print("      lines", len(ls), "first at", ls[0][0], "last at", ls[-1][0], "longest line", max(len(x) for _, x in ls))
    if not found: print("      queries", SongName(name).queries())
print(len(songs), n)
