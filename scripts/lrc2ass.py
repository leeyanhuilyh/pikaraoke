"""Convert a line-level LRC (or an LRCLIB JSON search response) into karaoke ASS.

LRC carries only line start times. Syllable durations are therefore estimated by
spreading each line's span evenly across its characters: the wipe is in time with
the line, but not with the singer. Use forced alignment for true syllable timing.
"""

import argparse
import json
import re
import sys

TIMESTAMP = re.compile(r"\[(\d+):(\d{2})(?:[.:](\d{1,3}))?\]")
LATIN_RUN = re.compile(r"[A-Za-z0-9'\u2019]+")

HEADER = """[Script Info]
Title: {title}
ScriptType: v4.00+
WrapStyle: 2
ScaledBorderAndShadow: yes
PlayResX: 1280
PlayResY: 720

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Top,{font},{size},{sung},{unsung},&H00000000,&H64000000,-1,0,0,0,100,100,0,0,1,3,1,1,70,70,130,1
Style: Bottom,{font},{size},{sung},{unsung},&H00000000,&H64000000,-1,0,0,0,100,100,0,0,1,3,1,3,70,70,60,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""


def parse_lrc(text: str) -> list[tuple[float, str]]:
    """Return (start_seconds, line_text) pairs, including empty marker lines."""
    out: list[tuple[float, str]] = []
    for raw in text.splitlines():
        stamps = list(TIMESTAMP.finditer(raw))
        if not stamps:
            continue
        body = raw[stamps[-1].end() :].strip()
        for m in stamps:
            mm, ss, frac = m.groups()
            cs = int((frac or "0").ljust(3, "0")[:3]) / 1000.0
            out.append((int(mm) * 60 + int(ss) + cs, body))
    out.sort(key=lambda p: p[0])
    return out


def tokenize(line: str) -> list[str]:
    """Split into wipe units: Latin words stay whole, CJK splits per character."""
    tokens: list[str] = []
    i = 0
    while i < len(line):
        m = LATIN_RUN.match(line, i)
        if m:
            tokens.append(m.group())
            i = m.end()
        else:
            tokens.append(line[i])
            i += 1
    return tokens


def timestamp(seconds: float) -> str:
    seconds = max(0.0, seconds)
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{int(h)}:{int(m):02d}:{s:05.2f}"


def build_events(entries: list[tuple[float, str]], per_char: float, lookahead: float) -> list[str]:
    """Lay sung lines into two alternating slots with the next line pre-shown."""
    sung = [(t, x) for t, x in entries if x]
    if not sung:
        raise ValueError("no non-empty lyric lines found")
    # Every timestamp, empty markers included, bounds the line before it.
    bounds = [t for t, _ in entries]

    events: list[str] = []
    slot_free = {0: 0.0, 1: 0.0}
    for idx, (start, text) in enumerate(sung):
        tokens = tokenize(text)
        weights = [0.45 if t.isspace() else 1.0 for t in tokens]
        nxt = next((b for b in bounds if b > start + 0.05), start + per_char * len(tokens))
        # Cap the wipe so a long instrumental gap does not crawl across the line.
        end_sing = min(nxt, start + per_char * sum(weights))

        show = start - lookahead if idx == 0 else sung[idx - 1][0]
        show = max(show, slot_free[idx % 2])
        show = min(show, start)
        hide = sung[idx + 1][0] if idx + 1 < len(sung) else end_sing + 2.0
        hide = max(hide, end_sing)

        lead_cs = round((start - show) * 100)
        total_cs = round((end_sing - start) * 100)
        span = sum(weights)
        parts, spent = [], 0
        for n, (tok, w) in enumerate(zip(tokens, weights)):
            cs = total_cs - spent if n == len(tokens) - 1 else max(1, round(total_cs * w / span))
            spent += cs
            parts.append(f"{{\\kf{cs}}}{tok}")
        prefix = f"{{\\k{lead_cs}}} " if lead_cs > 0 else ""

        style = "Top" if idx % 2 == 0 else "Bottom"
        events.append(
            f"Dialogue: 0,{timestamp(show)},{timestamp(hide)},{style},,0,0,0,,{prefix}{''.join(parts)}"
        )
        slot_free[idx % 2] = hide
    return events


def load_lyrics(path: str, want_id: int | None) -> tuple[str, str]:
    """Return (synced_lrc, title) from an LRCLIB JSON response or a plain .lrc."""
    raw = open(path, encoding="utf-8").read()
    stripped = raw.lstrip()
    if not stripped.startswith(("[{", "{")):
        return raw, "LRC import"
    data = json.loads(raw)
    records = data if isinstance(data, list) else [data]
    usable = [r for r in records if r.get("syncedLyrics")]
    if not usable:
        raise ValueError("no record in the JSON has syncedLyrics")
    if want_id is not None:
        usable = [r for r in usable if r.get("id") == want_id] or usable
    r = usable[0]
    return r["syncedLyrics"], f"{r.get('trackName')} - {r.get('artistName')}"


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("input", help="LRCLIB JSON response or a plain .lrc file")
    p.add_argument("-o", "--output", required=True)
    p.add_argument("--id", type=int, help="LRCLIB record id to use")
    p.add_argument("--offset", type=float, default=0.0, help="shift all times, seconds")
    p.add_argument("--per-char", type=float, default=0.42, help="max seconds per character")
    p.add_argument("--lookahead", type=float, default=3.0, help="lead-in for the first line")
    p.add_argument("--font", default="Droid Sans Fallback")
    p.add_argument("--size", type=int, default=52)
    p.add_argument("--sung", default="&H00FFFF00", help="ASS colour after the wipe")
    p.add_argument("--unsung", default="&H00FFFFFF", help="ASS colour before the wipe")
    a = p.parse_args()

    try:
        lrc, title = load_lyrics(a.input, a.id)
        entries = [(t + a.offset, x) for t, x in parse_lrc(lrc)]
        events = build_events(entries, a.per_char, a.lookahead)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    header = HEADER.format(title=title, font=a.font, size=a.size, sung=a.sung, unsung=a.unsung)
    with open(a.output, "w", encoding="utf-8") as fh:
        fh.write(header + "\n".join(events) + "\n")
    print(f"wrote {a.output}: {len(events)} lines")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
