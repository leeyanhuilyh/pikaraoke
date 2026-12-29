import json, subprocess, sys, time
import requests
from pikaraoke.lib.lyrics_manager import find_lyrics, summary
from pikaraoke.lib.lyrics_matcher import SongName
from pikaraoke.lib.lyrics_sources import create_sources, SourceUnavailable, Lrclib, Netease

for host in ("https://music.163.com/robots.txt", "https://lrclib.net/robots.txt"):
    try:
        r = requests.get(host, timeout=10, headers={"User-Agent": "PiKaraoke/1.23.0"})
        print(host, r.status_code, r.text[:600])
    except Exception as e:
        print(host, repr(e))

QUERIES = open("scripts/live_queries.txt", encoding="utf-8").read().split("\n")
songs = []
for q in filter(None, QUERIES):
    out = subprocess.run([sys.executable, "-m", "yt_dlp", "--flat-playlist", "-j", f"ytsearch1:{q}"], capture_output=True, text=True)
    try:
        v = json.loads(out.stdout.splitlines()[0]); songs.append((v["title"], v["duration"]))
    except Exception as e:
        print("yt search failed", q, out.stderr[-300:])
sources = {n: create_sources(n) for n in ("lrclib", "netease")}
both = [sources["lrclib"][0], sources["netease"][0]]
print("=== query behaviour")
for name, _ in songs[:6]:
    for q in SongName(name).queries():
        for s in both:
            try:
                res = s.search(q); print(s.name, repr(q), len(res), [(r.title, r.artist, r.duration) for r in res[:3]])
            except SourceUnavailable as e:
                print(s.name, repr(q), "UNAVAILABLE", str(e)[:200])
tot = dict(lrclib=0, netease=0, both=0)
for name, dur in songs:
    print(f"\n{name} [{dur}s]")
    for label, src in (("lrclib", sources["lrclib"]), ("netease", sources["netease"])):
        t = time.time(); found, ok = find_lyrics(name, dur, src)
        tot[label] += bool(found)
        print(f"   {label:8} {time.time()-t:4.1f}s {summary(found, ok)}")
        if found and label == "netease":
            first = (found[0][1].plain or "").splitlines()[:1]
            print("      first line looks like a credit:", any(":" in x or "：" in x for x in first))
print(len(songs), tot)
