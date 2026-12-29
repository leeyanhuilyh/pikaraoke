"""Unit tests for lrclib module. All lyrics are made up."""

from unittest.mock import MagicMock, patch

import pytest
import requests

from pikaraoke.lib.lrclib import Lrclib, LrclibUnavailable

RECORD = {
    "id": 42,
    "trackName": "Made Up Song",
    "artistName": "Nobody",
    "albumName": None,
    "duration": 200.4,
    "instrumental": False,
    "plainLyrics": "one\ntwo",
    "syncedLyrics": "[00:10.00] one\n[00:12.00] two",
}


@pytest.fixture(autouse=True)
def sleep():
    with patch("pikaraoke.lib.lrclib.time.sleep") as sleep:
        yield sleep


@pytest.fixture
def get():
    with patch("pikaraoke.lib.lrclib.requests.get") as get:
        yield get


def answer(body=None, status: int = 200, headers: dict | None = None) -> MagicMock:
    response = MagicMock(status_code=status, headers=headers or {})
    response.json.return_value = body
    if status >= 400:
        response.raise_for_status.side_effect = requests.HTTPError(f"HTTP {status}")
    return response


def test_reads_results_and_skips_those_without_words(get):
    instrumental = {**RECORD, "id": 43, "plainLyrics": None, "syncedLyrics": None}
    get.return_value = answer([RECORD, instrumental])
    [found] = Lrclib().search("nobody made up song")
    assert (found.id, found.title, found.artist, found.album) == (
        "42",
        "Made Up Song",
        "Nobody",
        "",
    )
    assert found.duration == 200.4
    assert found.synced.startswith("[00:10.00]")


def test_says_who_is_asking(get):
    get.return_value = answer([])
    Lrclib().search("x")
    agent = get.call_args.kwargs["headers"]["User-Agent"]
    assert agent.startswith("PiKaraoke/") and "+" not in agent


@pytest.mark.parametrize(
    "failure",
    [
        {"side_effect": requests.ConnectionError("offline")},
        {"side_effect": requests.Timeout("slow")},
        {"return_value": answer(status=503)},
    ],
)
def test_is_left_alone_for_a_while_after_failing(get, failure):
    get.configure_mock(**failure)
    lrclib = Lrclib()
    for _ in range(3):
        with pytest.raises(LrclibUnavailable):
            lrclib.search("x")
    get.assert_called_once()


def test_not_json(get):
    get.return_value = answer()
    get.return_value.json.side_effect = requests.exceptions.JSONDecodeError("no", "", 0)
    with pytest.raises(LrclibUnavailable):
        Lrclib().search("x")


def test_honours_retry_after(get):
    get.return_value = answer(status=429, headers={"Retry-After": "300"})
    lrclib = Lrclib()
    with patch("pikaraoke.lib.lrclib.time.monotonic") as clock:
        clock.return_value = 1000
        with pytest.raises(LrclibUnavailable):
            lrclib.search("x")
        clock.return_value = 1299
        with pytest.raises(LrclibUnavailable):
            lrclib.search("x")
        assert get.call_count == 1
        clock.return_value = 1400
        get.return_value = answer([])
        assert lrclib.search("x") == []


def test_spaces_requests_out(get, sleep):
    get.return_value = answer([])
    lrclib = Lrclib()
    lrclib.search("x")
    lrclib.search("y")
    assert 0 < sleep.call_args.args[0] <= 0.5
