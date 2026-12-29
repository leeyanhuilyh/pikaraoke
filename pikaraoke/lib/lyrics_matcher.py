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
from pikaraoke.lib.metadata_parser import _CJK, remove_accents

# How far a lyrics result's length may be from the song's for its line times to
# fit. LRCLIB itself uses 2s; the third is for the rounding on either side.
TIMING_TOLERANCE_SECONDS = 3

MAX_QUERIES = 4

# How a result's length compares to the song's, as saved with the lyrics.
FITS = "fits"
DIFFERS = "differs"
UNKNOWN = "unknown"

_CJK_RUN_RE = re.compile(rf"[{_CJK}]+")
_NOT_CJK_RE = re.compile(rf"[^{_CJK}]+")
_BRACKETED_RE = re.compile(r"[(\[【《「『〈<][^)\]】》」』〉>]*[)\]】》」』〉>]")

# Everything that ends one phrase and starts the next: brackets of any kind,
# bars, slashes, a spaced dash, a dash touching a CJK character, and credits.
_SEPARATOR_RE = re.compile(
    r"[()\[\]{}【】《》「」『』〈〉<>|/\\:;~,_\u29f8\u2502\u2013\u2014]"
    rf"|\s-+\s|(?<=[{_CJK}])\s*-+\s*|\s*-+\s*(?=[{_CJK}])"
    r"|(?<![a-z])(?:feat|ft|featuring)(?![a-z])\.?",
    re.IGNORECASE,
)

# Labels that say something about the video rather than name the song.
_NOISE_RE = re.compile(
    r"(?:官方|完整|歌[詞词]|正式|原|[現现][場场]|[純纯]享|[動动][態态]|劇情|剧情|高清|伴奏|KTV|live|mv)*版"
    r"|官方|完整|高清|高[畫画][質质]|高音[質质]|[無无][損损]"
    r"|[動动][態态]歌[詞词]|歌[詞词]|(?:中文|[繁簡简][體体]?)?字幕|拼音"
    r"|電視劇|电视剧|[電电]影|(?:主[題题]|片[頭头尾]|插)曲"
    r"|伴奏|[導导]唱|卡拉OK|[純纯]音[樂乐]|[無无]人[聲声]|消音|翻唱|[現现][場场]"
    # Not \b, which sees no word boundary in "官方MV"
    r"|(?<![a-z0-9])(?:official|music\s+video|lyrics?(?:\s+video)?|video|audio|visuali[sz]er"
    r"|karaoke|ktv|instrumental|live|cover|remaster(?:ed)?|version"
    r"|pinyin|eng(?:lish)?\s+subs?|m/?v|hd|hq|4k|\d{3,4}p)(?![a-z0-9])",
    re.IGNORECASE,
)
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
    # Other names the source has for the artist, compared but not saved.
    artist_aliases: tuple[str, ...] = ()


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
    return to_simplified(remove_accents(unicodedata.normalize("NFKC", text)).lower())


def _squash(text: str) -> str:
    """Letters and digits only, as spacing and punctuation differ from site to site."""
    return "".join(c for c in _normalize(text) if c.isalnum())


def _by_script(text: str) -> set[str]:
    """The text whole, only its CJK part, and only the rest: "遇見 Meet" is known by each."""
    forms = {_squash(text), _squash(_NOT_CJK_RE.sub("", text)), _squash(_CJK_RUN_RE.sub("", text))}
    return forms - {""}


def _is_cjk(text: str) -> bool:
    return bool(_CJK_RUN_RE.search(text))


class SongName:
    """A song's file name (without the YouTube ID), cut into phrases."""

    def __init__(self, name: str) -> None:
        name = unicodedata.normalize("NFKC", name)
        self.is_cover = bool(_COVER_RE.search(name))
        # (as written, without labels) for each phrase that is more than labels
        self._phrases: list[tuple[str, str]] = []
        for phrase in _SEPARATOR_RE.split(name):
            cleaned = " ".join(_NOISE_RE.sub(" ", phrase).split())
            if _squash(cleaned):
                self._phrases.append((phrase.strip(), cleaned))

    def queries(self) -> list[str]:
        """Search terms to try in order, the likeliest artist and title first.

        Translations are left out of the first ones: LRCLIB only returns
        records that contain every word.
        """
        cjk = [_NOT_CJK_RE.sub(" ", c).strip() for _, c in self._phrases if _is_cjk(c)]
        latin = [c for _, c in self._phrases if not _is_cjk(c)]
        if len(cjk) >= 2:
            tries = [" ".join(cjk[:2]), " ".join(cjk[1:3])]
        elif cjk and latin:
            tries = [f"{cjk[0]} {latin[0]}", cjk[0], latin[0]]
        else:
            tries = [" ".join(cjk or latin[:2])]
        tries += [to_simplified(t) for t in tries]
        return [t for t in dict.fromkeys(tries) if t][:MAX_QUERIES]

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
        if not confirmed and self._names_someone_else(result.artist, title_at):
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
        wanted = _title_forms(title)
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

    def _names_someone_else(self, artist: str, title_at: int) -> bool:
        """True when a phrase besides the title could have been this artist, and isn't.

        Only phrases in the same script count, as "Jay Chou" says nothing
        against 周杰倫. A cover names the singer rather than the artist.
        """
        if self.is_cover:
            return False
        others = [c for i, (_, c) in enumerate(self._phrases) if i != title_at]
        if _is_cjk(artist):
            return any(_is_cjk(c) for c in others)
        return any(_CJK_RUN_RE.sub("", c).strip() for c in others)


def _artist_names(result: LyricsResult) -> set[str]:
    names: set[str] = _by_script(result.artist)
    for credit in (result.artist, *result.artist_aliases):
        for name in _ARTIST_SPLIT_RE.split(credit):
            names |= _by_script(name)
    # A single character is part of too many other names to identify anyone.
    return {n for n in names if len(n) >= 2}


def _title_forms(title: str) -> set[str]:
    """What a result's title may be written as in a file name.

    Without "(Live)" or " - Remastered", and by its CJK part alone where it has
    one: the English half of a title is a translation, and many songs share it.
    """
    forms: set[str] = set()
    for text in (title, _BRACKETED_RE.sub("", title), title.split(" - ")[0]):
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
