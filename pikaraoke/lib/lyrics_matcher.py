"""Works out which song a file name means, and which lyrics belong to it.

A YouTube name is a jumble of artist, title, translations and labels, in no
fixed order: "周杰倫 Jay Chou【告白氣球 Love Confession】Official MV". Rather than
guess which part is the title, the name is cut into phrases, and a lyrics
result is the right song when its own title and artist are among them.
"""

import re
import unicodedata
from dataclasses import dataclass

from pikaraoke.lib.chinese import to_simplified
from pikaraoke.lib.metadata_parser import (
    _CJK,
    _KARAOKE_KEYWORDS_ALT,
    regex_tidy,
    remove_accents,
)

# How far a lyrics result's length may be from the song's for its line times to
# fit. LRCLIB itself uses 2s; the third is for the rounding on either side.
TIMING_TOLERANCE_SECONDS = 3

MAX_QUERIES = 5

# How a result's length compares to the song's, as saved with the lyrics.
FITS = "fits"
DIFFERS = "differs"
UNKNOWN = "unknown"

_CJK_RUN_RE = re.compile(rf"[{_CJK}]+")
_NOT_CJK_RE = re.compile(rf"[^{_CJK}]+")
# Mandarin labels put titles in these, which regex_tidy drops or runs into the artist.
_TITLE_BRACKETS_RE = re.compile(r"[【「《『〈]([^】」》』〉]*)[】」》』〉]")
_BRACKETED_RE = re.compile(r"[(\[【《「『〈<][^)\]】》」』〉>]*[)\]】》」』〉>]")

# Everything that ends one phrase and starts the next: brackets of any kind,
# bars, slashes, a spaced dash, a dash touching a CJK character, and credits. Not
# commas, as "Here, After, Us" is one title and not three.
_SEPARATOR_RE = re.compile(
    r"[()\[\]{}【】《》「」『』〈〉<>|/\\:;~_\u29f8\u2502\u2013\u2014]"
    rf"|\s-+\s|(?<=[{_CJK}])\s*-+\s*|\s*-+\s*(?=[{_CJK}])"
    r"|(?<![a-z])(?:feat|ft|featuring)(?![a-z])\.?",
    re.IGNORECASE,
)

# What separates the artist from the title once regex_tidy has been over a name.
_SIDE_RE = re.compile(r"\s-+\s|\s*\|\s*")
_CREDIT_RE = re.compile(r"(?<![a-z])(?:feat|ft|featuring)(?![a-z]).*$", re.IGNORECASE)

# Labels that say something about the video rather than name the song, and that
# regex_tidy leaves: the Chinese ones, and any that aren't at the end.
_NOISE_RE = re.compile(
    r"(?:官方|完整|歌[詞词]|正式|原|修[復复]|限定|特[別别]|[現现][場场]|[純纯]享|[動动][態态]|劇情|剧情|高清|伴奏|KTV|live|mv)+版"
    r"|官方|[華华][納纳]|完整|高清|高[畫画][質质]|高音[質质]|[無无][損损]"
    r"|(?:[動动][態态])?歌[詞词][版板]?|(?:中文|[繁簡简][體体]?)?字幕|拼音"
    r"|電視劇|电视剧|(?:[動动][畫画])?[電电]影|[動动][畫画]|(?:主[題题]|片[頭头尾]|插)曲"
    r"|伴奏|[導导]唱|卡拉OK|[純纯]音[樂乐]|[無无]人[聲声]|消音|翻唱|[現现][場场]"
    # Not \b, which sees no word boundary in "官方MV"
    r"|(?<![a-z0-9])(?:official|music\s+video|lyrics?(?:\s+video)?|video|audio|visuali[sz]er"
    r"|karaoke|ktv|instrumental|live|cover|remaster(?:ed)?|version"
    r"|pinyin|eng(?:lish)?\s+subs?|m/?v|hd|hq|4k|\d{3,4}p)(?![a-z0-9])",
    re.IGNORECASE,
)
_KARAOKE_RE = re.compile(_KARAOKE_KEYWORDS_ALT, re.IGNORECASE)
_COVER_RE = re.compile(r"翻唱|\bcover(?:ed)?\b", re.IGNORECASE)
_ARTIST_SPLIT_RE = re.compile(r"[/,&;、+]|\b(?:feat|ft|featuring|and|with|x)\b\.?", re.IGNORECASE)


@dataclass
class LyricsResult:
    """One website's lyrics for one recording of a song."""

    source: str
    id: str
    title: str
    artist: str
    album: str
    duration: float | None
    synced: str | None = None
    plain: str | None = None


@dataclass(frozen=True)
class Match:
    """How well a result fits the song."""

    # False when the name leaves it open whose version it is, and only the
    # length vouches for the result.
    artist_confirmed: bool
    timing: str
    length_difference: float | None


def _normalize(text: str) -> str:
    """Fold case, width, accents and traditional characters."""
    text = unicodedata.normalize("NFKC", text).replace("&", " and ")
    return to_simplified(remove_accents(text).lower())


def _squash(text: str) -> str:
    """Letters and digits only, as spacing and punctuation differ from site to site."""
    return "".join(c for c in _normalize(text) if c.isalnum())


def _by_script(text: str) -> set[str]:
    """The text whole, only its CJK part, and only the rest: "遇見 Meet" is known by each."""
    forms = {_squash(text), _squash(_NOT_CJK_RE.sub("", text)), _squash(_CJK_RUN_RE.sub("", text))}
    return forms - {""}


def _is_cjk(text: str) -> bool:
    return bool(_CJK_RUN_RE.search(text))


def _unlabel(text: str) -> str:
    """The text without brackets, credits and labels, or "" if that is all it was."""
    text = _CREDIT_RE.sub("", _BRACKETED_RE.sub(" ", text))
    text = " ".join(_NOISE_RE.sub(" ", text).split())
    return text if _squash(text) else ""


def _split_phrases(name: str) -> list[tuple[str, str]]:
    """(as written, without labels) for each phrase that is more than labels."""
    phrases = []
    for phrase in _SEPARATOR_RE.split(name):
        cleaned = _unlabel(phrase)
        if cleaned:
            phrases.append((phrase.strip(), cleaned))
    return phrases


def _likely_queries(phrases: list[str]) -> list[str]:
    """Artist and title as search terms, from phrases in the order they were written.

    Translations are left out where there is a choice, as LRCLIB only returns
    records that contain every word.
    """
    names = [" ".join(_NOT_CJK_RE.sub(" ", p).split()) or p for p in phrases]
    cjk = [name for name in names if _is_cjk(name)]
    return [
        " ".join(names[:2]),
        # "鄧紫棋 一首《泡沫》驚艷全場" has more than the artist in front of the title.
        f"{names[0].split()[0]} {names[1]}" if len(names) > 1 and _is_cjk(names[0]) else "",
        " ".join(cjk[:2]),
        " ".join(names[1:3]) if len(names) > 2 else "",
        # Alone, a name in Latin script is too common to find anything by.
        cjk[-1] if cjk else "",
    ]


class SongName:
    """A song's file name (without the YouTube ID), cut into phrases.

    The app's own clean-up, regex_tidy, says which phrases most likely are the
    artist and title. The rest are kept to compare results with, as what it
    drops can be the title of a Mandarin song or the artist of a karaoke one.
    """

    def __init__(self, name: str) -> None:
        name = unicodedata.normalize("NFKC", name)
        self.is_cover = bool(_COVER_RE.search(name))
        tidied = regex_tidy(_TITLE_BRACKETS_RE.sub(r" - \1 - ", name))
        # Sides rather than phrases, so that "Lady Gaga, Bradley Cooper" is one artist.
        self._sides = [side for side in map(_unlabel, _SIDE_RE.split(tidied)) if side]
        self._phrases = _split_phrases(name)
        known = {_squash(text) for phrase in self._phrases for text in phrase}
        self._phrases += [(side, side) for side in self._sides if _squash(side) not in known]

    def queries(self) -> list[str]:
        """Search terms to try in order, the likeliest artist and title first."""
        # A phrase with "karaoke" in it is mostly the publisher's name.
        phrases = [c for raw, c in self._phrases if not _KARAOKE_RE.search(raw)]
        tries = _likely_queries(phrases)
        if len(self._sides) > 1 or not phrases:
            tries = _likely_queries(self._sides) + tries
        # LRCLIB takes the two ways of writing Chinese for different words.
        both = [written for t in tries for written in (t, to_simplified(t))]
        return [q for q in dict.fromkeys(both) if q][:MAX_QUERIES]

    def match(self, result: LyricsResult, duration: float | None) -> Match | None:
        """How `result` fits this song, or None when it is, or may be, another song.

        A wrong song's lyrics are worse than none, so without the artist to go
        by, the length has to agree as well.
        """
        artists = _artist_names(result)
        title_at = self._find_title(result.title, artists)
        if title_at is None:
            return None
        confirmed = self._names_artist(artists, _by_script(result.title))
        if not confirmed and self._names_someone_else(result, title_at):
            return None

        timing, difference = UNKNOWN, None
        if duration and result.duration:
            difference = round(abs(result.duration - duration), 1)
            timing = FITS if difference <= TIMING_TOLERANCE_SECONDS else DIFFERS
        if not confirmed and timing != FITS:
            return None
        return Match(confirmed, timing, difference)

    def _find_title(self, title: str, artists: set[str]) -> int | None:
        """Index of the phrase that is this title, give or take the artist's name."""
        wanted = _title_forms(title, artists)
        for i, phrase in enumerate(self._phrases):
            for text in phrase:
                # A CJK title may share its phrase with the artist, spaced or not.
                words = {_squash(word) for word in text.split() if _is_cjk(word)}
                candidates = _by_script(text) | words
                if wanted & (candidates | _without_artist(candidates, artists)):
                    return i
        return None

    def _names_artist(self, artists: set[str], title: set[str]) -> bool:
        forms = [_by_script(text) for phrase in self._phrases for text in phrase]
        everything = set().union(*forms) if forms else set()
        for artist in artists - title:
            if artist in everything:
                return True
            if any(f != artist and _touches(f, artist) for f in everything):
                return True
        return False

    def _names_someone_else(self, result: LyricsResult, title_at: int) -> bool:
        """True when a phrase besides the title could have been this artist, and isn't.

        Only phrases in the same script count, as "Jay Chou" says nothing
        against 周杰倫. A cover names its singer rather than the artist, and a
        karaoke video its publisher.
        """
        if self.is_cover:
            return False
        others = [
            cleaned
            for i, (raw, cleaned) in enumerate(self._phrases)
            if i != title_at and not _KARAOKE_RE.search(raw)
            # Part of the title after all, like "(10 Minute Version)"
            and _squash(cleaned) not in _squash(result.title)
        ]
        if _is_cjk(result.artist):
            return any(_is_cjk(c) for c in others)
        return any(_CJK_RUN_RE.sub("", c).strip() for c in others)


def _artist_names(result: LyricsResult) -> set[str]:
    names: set[str] = _by_script(result.artist)
    for name in _ARTIST_SPLIT_RE.split(result.artist):
        names |= _by_script(name)
    # A single character is part of too many other names to identify anyone.
    return {n for n in names if len(n) >= 2}


def _title_forms(title: str, artists: set[str]) -> set[str]:
    """What a result's title may be written as in a file name.

    Without "(Live)" or " - Remastered", and by its CJK part alone where it has
    one: the English half of a title is a translation, and many songs share it.
    LRCLIB has many titles like "Adele - Hello", where the artist isn't the title.
    """
    forms: set[str] = set()
    title = _CREDIT_RE.sub("", title)
    parts = [p for p in title.split(" - ") if not _by_script(p) & artists] or [title]
    title = " - ".join(parts)
    for text in (title, _BRACKETED_RE.sub("", title), parts[0], _BRACKETED_RE.sub("", parts[0])):
        text = unicodedata.normalize("NFKC", text)
        cleaned = _NOISE_RE.sub(" ", text)
        for t in (text, cleaned):
            forms |= {_squash(t), _squash(_NOT_CJK_RE.sub("", t))}
    return forms - {""}


def _touches(phrase: str, artist: str) -> bool:
    """True when a phrase starts or ends with the artist's name."""
    if not _is_cjk(artist) and len(artist) < 4:
        return False
    return phrase.startswith(artist) or phrase.endswith(artist)


def _without_artist(phrases: set[str], artists: set[str]) -> set[str]:
    """What is left of each phrase that starts or ends with the artist's name."""
    left = set()
    for phrase in phrases:
        for artist in artists:
            if _touches(phrase, artist):
                left |= {phrase.removeprefix(artist), phrase.removesuffix(artist)}
    return left - {""}
