"""Client for lrclib.net, a free and open lyrics database with a public API."""

import random
import time

from pikaraoke.lib.lyrics_matcher import LyricsResult
from pikaraoke.version import __version__

SEARCH_URL = "https://lrclib.net/api/search"
# LRCLIB asks clients for one request at a time, 200-500ms apart.
REQUEST_INTERVAL_SECONDS = 0.5
REQUEST_TIMEOUT_SECONDS = 10
# How long LRCLIB is left alone after it fails without saying for how long.
FAILURE_PAUSE_SECONDS = 60


class LrclibUnavailable(Exception):
    """LRCLIB could not be asked, which says nothing about the song."""


class Lrclib:
    """Searches LRCLIB the way its documentation asks clients to."""

    def __init__(self) -> None:
        self._last_request = 0.0
        self._paused_until = 0.0

    def search(self, query: str) -> list[LyricsResult]:
        """Up to 20 results that have lyrics and contain every word of the query.

        Raises:
            LrclibUnavailable: No answer, or still paused after the last failure.
        """
        return [
            LyricsResult(
                source="lrclib",
                id=str(r["id"]),
                title=r["trackName"],
                artist=r["artistName"],
                album=r.get("albumName") or "",
                duration=r.get("duration"),
                synced=r.get("syncedLyrics"),
                plain=r.get("plainLyrics"),
            )
            for r in self._get(query)
            if r.get("syncedLyrics") or r.get("plainLyrics")
        ]

    def _get(self, query: str) -> list[dict]:
        # Imported late: this module loads before gevent patches ssl, which requests uses.
        import requests

        if time.monotonic() < self._paused_until:
            raise LrclibUnavailable("paused after a failure")
        wait = self._last_request + REQUEST_INTERVAL_SECONDS - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        retry_after = None
        try:
            response = requests.get(
                SEARCH_URL,
                params={"q": query},
                # Says who is asking, as LRCLIB asks, without the fork's own version suffix.
                headers={"User-Agent": f"PiKaraoke/{__version__.split('+')[0]}"},
                timeout=REQUEST_TIMEOUT_SECONDS,
            )
            retry_after = response.headers.get("Retry-After")
            response.raise_for_status()
            return response.json()
        except (requests.RequestException, ValueError) as e:
            self._pause(retry_after)
            raise LrclibUnavailable(str(e)) from e
        finally:
            self._last_request = time.monotonic()

    def _pause(self, retry_after: str | None) -> None:
        seconds = float(retry_after) if (retry_after or "").isdigit() else FAILURE_PAUSE_SECONDS
        # Jitter, as LRCLIB asks, so that clients turned away together don't return together.
        self._paused_until = time.monotonic() + seconds * random.uniform(1, 1.3)
