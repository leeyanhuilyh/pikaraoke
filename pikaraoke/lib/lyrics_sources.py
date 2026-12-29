"""Websites that lyrics can be fetched from."""

import logging
import random
import re
import time

import requests

from pikaraoke.lib.lyrics_matcher import LyricsResult
from pikaraoke.version import __version__

# LRCLIB asks for 200-500ms between requests; the same is only polite elsewhere.
REQUEST_INTERVAL_SECONDS = 0.5
REQUEST_TIMEOUT_SECONDS = 10
# How long a website is left alone after it fails without saying for how long.
FAILURE_PAUSE_SECONDS = 60

_LRC_TAG_RE = re.compile(r"\[[^\]]*\]")
_LRC_TIME_RE = re.compile(r"\[\d+:\d+")


class SourceUnavailable(Exception):
    """The website could not be asked, which says nothing about the song."""


class LyricsSource:
    """A website that can be searched for lyrics, one request at a time."""

    name: str

    def __init__(self) -> None:
        self._last_request = 0.0
        self._paused_until = 0.0

    def search(self, query: str) -> list[LyricsResult]:
        """Results for a search, with their lyrics or (see `load`) still without."""
        raise NotImplementedError

    def load(self, result: LyricsResult) -> None:
        """Fill in a result's lyrics, for a website that doesn't send them with a search."""

    def _get_json(self, url: str, params: dict) -> dict | list:
        """GET a JSON answer, or raise SourceUnavailable and leave the website alone a while."""
        if time.monotonic() < self._paused_until:
            raise SourceUnavailable(f"{self.name} is paused after a failure")
        wait = self._last_request + REQUEST_INTERVAL_SECONDS - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        retry_after = None
        try:
            response = requests.get(
                url,
                params=params,
                # Says who is asking, without the fork's own version suffix.
                headers={"User-Agent": f"PiKaraoke/{__version__.split('+')[0]}"},
                timeout=REQUEST_TIMEOUT_SECONDS,
            )
            retry_after = response.headers.get("Retry-After")
            response.raise_for_status()
            return response.json()
        except (requests.RequestException, ValueError) as e:
            self._pause(retry_after)
            raise SourceUnavailable(f"{self.name}: {e}") from e
        finally:
            self._last_request = time.monotonic()

    def _pause(self, retry_after: str | None) -> None:
        seconds = float(retry_after) if (retry_after or "").isdigit() else FAILURE_PAUSE_SECONDS
        # Jitter, as LRCLIB asks, so that clients turned away together don't return together.
        self._paused_until = time.monotonic() + seconds * random.uniform(1, 1.3)


class Lrclib(LyricsSource):
    """lrclib.net: a free, open lyrics database with a public API."""

    name = "lrclib"

    def search(self, query: str) -> list[LyricsResult]:
        records = self._get_json("https://lrclib.net/api/search", {"q": query})
        return [
            LyricsResult(
                source=self.name,
                id=str(r["id"]),
                title=r["trackName"],
                artist=r["artistName"],
                album=r.get("albumName") or "",
                duration=r.get("duration"),
                synced=r.get("syncedLyrics"),
                plain=r.get("plainLyrics"),
            )
            for r in records
            if r.get("syncedLyrics") or r.get("plainLyrics")
        ]


class Netease(LyricsSource):
    """music.163.com, a Chinese streaming service with most Mandarin songs.

    Not a public API: these are the addresses its own website uses. They answer
    without a login today, and may stop doing so without notice.
    """

    name = "netease"

    def search(self, query: str) -> list[LyricsResult]:
        answer = self._get_json(
            "https://music.163.com/api/cloudsearch/pc",
            {"s": query, "type": 1, "limit": 20, "offset": 0},
        )
        self._check(answer)
        return [
            LyricsResult(
                source=self.name,
                id=str(song["id"]),
                title=song["name"],
                artist=" / ".join(a["name"] for a in song["ar"] if a.get("name")),
                album=(song.get("al") or {}).get("name") or "",
                duration=song["dt"] / 1000 if song.get("dt") else None,
                artist_aliases=tuple(
                    alias
                    for a in song["ar"]
                    for alias in [*(a.get("alias") or []), *(a.get("tns") or [])]
                ),
            )
            for song in (answer.get("result") or {}).get("songs") or []
        ]

    def load(self, result: LyricsResult) -> None:
        answer = self._get_json(
            "https://music.163.com/api/song/lyric", {"id": result.id, "lv": 1, "tv": -1}
        )
        self._check(answer)
        lyrics = _without_credits((answer.get("lrc") or {}).get("lyric") or "")
        if _LRC_TIME_RE.search(lyrics):
            result.synced = lyrics
        result.plain = plain_text(lyrics) or None

    def _check(self, answer: dict | list) -> None:
        """Refusals come as a 200 with the real status in the answer."""
        code = answer.get("code") if isinstance(answer, dict) else None
        if code != 200:
            self._pause(None)
            raise SourceUnavailable(f"{self.name} answered with code {code}")


SOURCES: dict[str, type[LyricsSource]] = {s.name: s for s in (Lrclib, Netease)}


def create_sources(names: str) -> list[LyricsSource]:
    """The sources in a comma-separated list, in that order. "off" or nothing is none."""
    sources = []
    for name in names.lower().replace(" ", "").split(","):
        if name in SOURCES:
            sources.append(SOURCES[name]())
        elif name not in ("", "off", "false", "none"):
            logging.warning(f"Unknown lyrics source '{name}', known are: {', '.join(SOURCES)}")
    return sources


def plain_text(lrc: str) -> str:
    """Lyrics without their line times."""
    return "\n".join(_LRC_TAG_RE.sub("", line).strip() for line in lrc.splitlines()).strip()


# NetEase puts the credits in front of the first line, timed as if they were sung.
_CREDIT_RE = re.compile(
    r"^\s*[^:：]{0,20}(?:作?[词詞曲]|[编編监監]|制作|製作|录音|錄音|混音|母带|母帶|吉他|贝斯|貝斯|鼓|键盘|鍵盤"
    r"|和[声聲]|弦乐|弦樂|演唱|歌手|出品|发行|發行|企划|企劃|统筹|統籌|OP|SP|Producer|Composer|Lyricist"
    r"|Arranger|Mix|Master|Guitar|Bass|Drums?|Vocals?|Strings?)[^:：]{0,20}[:：]",
    re.IGNORECASE,
)
_NO_WORDS = ("纯音乐，请欣赏", "暂无歌词")


def _without_credits(lrc: str) -> str:
    """Drop the leading credits, so the first line is the first one sung."""
    if any(words in lrc for words in _NO_WORDS):
        return ""
    # Lines of JSON hold credits too, in a form only NetEase's own app reads.
    lines = [line for line in lrc.splitlines() if not line.startswith("{")]
    first_sung = 0
    for i, line in enumerate(lines):
        text = _LRC_TAG_RE.sub("", line).strip()
        if _CREDIT_RE.match(text):
            first_sung = i + 1
        elif text and i > 0:  # the very first line is often the song's title
            break
    return "\n".join(lines[first_sung:]).strip()
