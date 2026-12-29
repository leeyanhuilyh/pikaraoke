"""Show which lyrics PiKaraoke would pick for songs, without printing or saving them.

Usage:
    uv run python scripts/check_lyrics.py "D:\\path\\to\\songs"
    uv run python scripts/check_lyrics.py songs.tsv

A folder is searched for songs. A .tsv file has a name and a length in seconds
on each line.
"""

import argparse
import csv
import os

from pikaraoke.lib.ffmpeg import get_media_duration
from pikaraoke.lib.lrclib import Lrclib
from pikaraoke.lib.lyrics_manager import find_lyrics, summary
from pikaraoke.lib.song_manager import SongManager

VIDEO_EXTENSIONS = (".mp4", ".webm", ".mkv", ".avi", ".mov")


def songs_in(path: str) -> list[tuple[str, float | None]]:
    """(name, length) of each song in a folder or a .tsv file."""
    if os.path.isfile(path):
        with open(path, encoding="utf-8", newline="") as f:
            return [(name, float(length)) for name, length in csv.reader(f, delimiter="\t")]
    return [
        (
            SongManager.filename_from_path(file, tidy=False),
            get_media_duration(os.path.join(d, file)),
        )
        for d, _, files in os.walk(path)
        for file in sorted(files)
        if file.lower().endswith(VIDEO_EXTENSIONS)
    ]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("songs", help="folder of songs, or a .tsv file of names and lengths")
    args = parser.parse_args()

    lrclib = Lrclib()
    songs = songs_in(args.songs)
    hits = 0
    for name, length in songs:
        found = find_lyrics(name, length, lrclib)
        hits += bool(found)
        print(f"{name} ({length}s)\n    {summary(found)}", flush=True)
    print(f"\nLyrics for {hits} of {len(songs)} songs")


if __name__ == "__main__":
    main()
