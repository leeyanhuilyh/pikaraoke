"""Reads LRC lyrics: lines of text, each with the time it is sung."""

import math
import re

# The longest a word or CJK character is likely to be sung for, and a space's share of it.
UNIT_SECONDS = 0.42
PAUSE_UNITS = 0.45
# How long before it is sung a line shows up, unless the line before starts later still.
READ_AHEAD_SECONDS = 6.0
# How long a line stays after it is sung, when there is no next one yet.
LINGER_SECONDS = 2.0

_WORD_RE = re.compile(r"[A-Za-z0-9\u00c0-\u024f'\u2019]+|[^\s\W]")
_TAG_RE = re.compile(r"\[[^\]]*\]|<\d+:\d+(?:[.:]\d+)?>")
_TIME_RE = re.compile(r"\[(\d+):(\d{1,2})(?:[.:](\d{1,3}))?\]")
_OFFSET_RE = re.compile(r"\[offset:\s*([+-]?\d+)\s*\]", re.IGNORECASE)


def parse_lrc(text: str) -> list[tuple[float, str]]:
    """(seconds, line) pairs in the order they are sung.

    Includes the empty lines, which mark where the line before them ends. Of
    lines at the same time only the first is kept: the others are translations.
    """
    offset = _OFFSET_RE.search(text)
    shift = int(offset.group(1)) / 1000 if offset else 0.0
    lines: dict[float, str] = {}
    for raw in text.splitlines():
        words = _TAG_RE.sub("", raw).strip()
        for minutes, seconds, fraction in _TIME_RE.findall(raw):
            at = int(minutes) * 60 + int(seconds) + float(f"0.{fraction or 0}")
            lines.setdefault(max(0.0, round(at - shift, 3)), words)
    return sorted(lines.items())


def karaoke_lines(lrc: str) -> list[dict]:
    """When to show, fill in and hide each line, for a two-line karaoke display.

    LRC only has the time each line starts. How long it is sung for is
    estimated: until the next line, but no longer than the words are likely to
    take, so that the fill doesn't crawl through an instrumental break.

    Returns dicts with `text` and, in seconds, `show`, `start`, `end` and `hide`.
    """
    entries = parse_lrc(lrc)
    sung = [(at, words) for at, words in entries if words]
    lines: list[dict] = []
    for i, (start, words) in enumerate(sung):
        # An empty line, too, marks the end of the one before it.
        bound = next((at for at, _ in entries if at > start), math.inf)
        following = sung[i + 1][0] if i + 1 < len(sung) else math.inf
        end = min(bound, start + _singing_seconds(words))
        previous = sung[i - 1][0] if i else -math.inf
        lines.append(
            {
                "text": words,
                "show": max(previous, start - READ_AHEAD_SECONDS, 0.0),
                "start": start,
                "end": round(end, 3),
                "hide": round(min(following, end + LINGER_SECONDS), 3),
            }
        )
    return lines


def _singing_seconds(words: str) -> float:
    """The longest a line is likely to be sung for: a word, or a CJK character, at a time."""
    units = len(_WORD_RE.findall(words)) + PAUSE_UNITS * words.count(" ")
    return max(1.0, units * UNIT_SECONDS)


def plain_text(lrc: str) -> str:
    """The words without their times."""
    return "\n".join(_TAG_RE.sub("", line).strip() for line in lrc.splitlines()).strip()
