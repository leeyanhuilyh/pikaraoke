"""Reads LRC lyrics: lines of text, each with the time it is sung."""

import re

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


def plain_text(lrc: str) -> str:
    """The words without their times."""
    return "\n".join(_TAG_RE.sub("", line).strip() for line in lrc.splitlines()).strip()
