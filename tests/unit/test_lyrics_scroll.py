"""The side display's scrolling, in static/js/lyrics.js: run with Node where there is one."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

LYRICS_JS = Path(__file__).resolve().parents[2] / "pikaraoke" / "static" / "js" / "lyrics.js"
STEP = 0.03

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="needs Node")


def scroll(plan: list[list]) -> list[float]:
    """Progress after each [now, start, end] in the plan."""
    script = """
        const { LyricsScroll } = require(process.argv[1]);
        const scroll = new LyricsScroll();
        const plan = JSON.parse(require("fs").readFileSync(0, "utf8"));
        console.log(JSON.stringify(plan.map((at) => scroll.advance(...at))));
    """
    result = subprocess.run(
        ["node", "-e", script, str(LYRICS_JS)],
        input=json.dumps(plan),
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(result.stdout)


def times(until: float, since: float = 0) -> list[float]:
    return [since + i * STEP for i in range(round((until - since) / STEP) + 1)]


def biggest_step(progress: list[float]) -> float:
    return max(b - a for a, b in zip(progress, progress[1:]))


def test_goes_from_the_first_to_the_last_sound():
    progress = scroll([[t, 20, 200] for t in times(210)])
    at = dict(zip(times(210), progress))
    assert max(p for t, p in at.items() if t < 20) == 0
    assert progress[-1] == 1
    middle = min(at, key=lambda t: abs(t - 110))
    assert at[middle] == pytest.approx(0.5, abs=0.02)


def test_never_jumps_or_goes_back_when_the_end_becomes_known():
    """The end of the song stands in for the end of the singing until separation is done."""
    plan = [[t, 20, 240 if t < 60 else 200] for t in times(205)]
    progress = scroll(plan)
    assert all(b >= a for a, b in zip(progress, progress[1:]))
    # The new speed is taken on gradually, and never strays far from the average.
    assert biggest_step(progress) < 1.6 * STEP / 180
    assert progress[-1] == pytest.approx(1, abs=0.01)


def test_waits_for_the_first_sound_to_be_found():
    """On a computer that separates slower than the song plays, it is found late."""
    plan = [[t, None if t < 40 else 20, 200] for t in times(200)]
    progress = scroll(plan)
    assert progress[len(times(40)) - 2] == 0
    assert biggest_step(progress) < 1.6 * STEP / 160
    assert progress[-1] == pytest.approx(1, abs=0.02)


def test_follows_the_video_when_it_is_moved():
    plan = [[t, 20, 200] for t in times(110)] + [[0, 20, 200], [0.03, 20, 200], [110, 20, 200]]
    *_, back, _still, ahead = scroll(plan)
    assert back == 0
    assert ahead == 0.5


def test_stays_at_the_end():
    progress = scroll([[t, 20, 100] for t in times(130)])
    assert progress[-1] == 1 and max(progress) == 1
