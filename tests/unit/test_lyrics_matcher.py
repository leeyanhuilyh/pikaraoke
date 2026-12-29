"""Unit tests for lyrics_matcher module."""

import pytest

from pikaraoke.lib.chinese import to_simplified
from pikaraoke.lib.lyrics_matcher import DIFFERS, FITS, LyricsResult, SongName


def result(title: str, artist: str, duration: float | None = 200) -> LyricsResult:
    return LyricsResult("test", "1", title, artist, "", duration)


class TestToSimplified:
    def test_folds_traditional_and_leaves_the_rest(self):
        assert to_simplified("張惠妹 如果你也聽說 abc") == "张惠妹 如果你也听说 abc"

    def test_folds_variants(self):
        assert to_simplified("妳說甚麼") == "你说什么"


class TestQueries:
    @pytest.mark.parametrize(
        "name, first",
        [
            (
                "張惠妹A-Mei - 如果你也聽說 Have You Heard Lately (official官方完整版MV)",
                "張惠妹 如果你也聽說",
            ),
            ("周杰倫 Jay Chou【告白氣球 Love Confession】Official MV", "周杰倫 告白氣球"),
            ("周杰倫 Jay Chou【Mojito】Official MV", "周杰倫 Mojito"),
            ("A-Lin - 給我一個理由忘記", "A-Lin 給我一個理由忘記"),
            ("電視劇《想見你》片尾曲｜孫盛希 Shi Shi", "想見你 孫盛希"),
            # Real YouTube names, dressed up in every way there is
            (
                "周杰倫 Jay Chou (特別演出: 派偉俊)【告白氣球 Love Confession】Official MV",
                "周杰倫 告白氣球",
            ),
            ("周杰倫 Jay Chou【擱淺 Step Aside】-Official Music Video", "周杰倫 擱淺"),
            (
                "林俊傑 JJ Lin《江南 River South》（王者榮耀特別版｜Special Version）Official MV",
                "林俊傑 江南",
            ),
            (
                "G.E.M.【光年之外 LIGHT YEARS AWAY 】MV (電影《太空潛航者》中文主題曲) [HD] 鄧紫棋",
                "G.E.M. 光年之外",
            ),
            ("田馥甄 Hebe Tien [小幸運 A little happiness] Official Music Video", "田馥甄 小幸運"),
            (
                "【HD】周深 - 大魚 [歌詞字幕][動畫電影《大魚海棠》印象曲][完整高清音質] (Zhou Shen)",
                "周深 大魚",
            ),
            ("蕭敬騰 王妃-華納official HQ官方版MV", "蕭敬騰 王妃"),
            ("五月天   突然好想你    歌詞版", "五月天 突然好想你"),
            ("陳奕迅 陪你度過漫長歲月 【歌詞板/Lyric】", "陳奕迅 陪你度過漫長歲月"),
            ("陳奕迅 Eason Chan《十年(國) [OT : 明年今日]》[Official MV]", "陳奕迅 十年"),
            ("李榮浩 Li Ronghao ⧸ 李白【歌詞】", "李榮浩 李白"),
            ("劉若英  後來 KTV 高清修復版", "劉若英 後來"),
            (
                "Eric周興哲《你，好不好？ How Have You Been?》Official Music Video《遺憾拼圖》片尾曲",
                "周興哲 你 好不好",
            ),
            ("『MV』毛不易Mao Buyi - 消愁 官方高畫質 Official HD MV", "毛不易 消愁"),
            (
                "孫盛希 Shi Shi【Someday or One Day】電視劇「想見你상견니」片頭曲",
                "孫盛希 Someday or One Day",
            ),
            # English, through the app's own clean-up
            ("Adele - Hello (Official Music Video)", "Adele Hello"),
            ("Queen – Bohemian Rhapsody (Official Video Remastered)", "Queen Bohemian Rhapsody"),
            (
                "Someone Like You (In the Style of Adele) [Karaoke Version]",
                "Someone Like You Adele",
            ),
            ("Let It Go - Idina Menzel | Karaoke Version | KaraFun", "Let It Go Idina Menzel"),
            (
                "Lady Gaga, Bradley Cooper - Shallow (from A Star Is Born) (Official Music Video)",
                "Lady Gaga, Bradley Cooper Shallow",
            ),
            ("P!nk - Just Give Me A Reason ft. Nate Ruess", "P!nk Just Give Me A Reason"),
            ("Hotel California - Eagles (Lyrics)", "Hotel California Eagles"),
        ],
    )
    def test_artist_and_title_come_first(self, name, first):
        assert SongName(name).queries()[0] == first

    def test_words_around_the_artist_are_left_out_of_a_later_try(self):
        assert "邓紫棋 泡沫" in SongName("#邓紫棋   一首《泡沫》惊艳全场！").queries()

    def test_tries_simplified_too(self):
        assert "张惠妹 听海" in SongName("張惠妹 - 聽海").queries()

    def test_nothing_to_search_for(self):
        assert SongName("官方完整版MV").queries() == []


class TestMatch:
    @pytest.mark.parametrize(
        "name, title, artist",
        [
            # Traditional name, simplified result
            ("張惠妹A-Mei - 如果你也聽說 Have You Heard Lately", "如果你也听说", "张惠妹"),
            # The artist under a Latin name, spelled differently
            ("張惠妹A-Mei - 如果你也聽說 Have You Heard Lately", "如果你也聽說", "aMEI"),
            ("周杰倫 Jay Chou【告白氣球 Love Confession】Official MV", "告白气球", "周杰伦"),
            ("周杰倫 Jay Chou【告白氣球】", "告白氣球 (Love Confession)", "Jay Chou"),
            # No separator at all
            ("周杰倫告白氣球 官方MV", "告白气球", "周杰伦"),
            ("Adele Hello lyrics", "Hello", "Adele"),
            # Title first, and one of two artists
            ("千里之外 - 周杰倫 KTV伴奏", "千里之外", "周杰伦 / 费玉清"),
            ("鄧紫棋 G.E.M.【光年之外 LIGHT YEARS AWAY】MV", "光年之外", "G.E.M.邓紫棋"),
            ("Eric周興哲《你，好不好？ How Have You Been?》", "你，好不好？", "周興哲"),
            ("Stand By Me - Ben E. King", "Stand by Me - Remastered", "Ben E. King"),
            ("Sing King Karaoke - Let It Go (Idina Menzel)", "Let It Go", "Idina Menzel"),
            ("Someone Like You (In the Style of Adele) [Karaoke]", "Someone Like You", "Adele"),
            (
                "John Denver - Take Me Home, Country Roads",
                "Take Me Home, Country Roads",
                "John Denver",
            ),
            ("Lady Gaga, Bradley Cooper - Shallow", "Shallow", "Lady Gaga & Bradley Cooper"),
            ("The Beatles - Hey Jude", "Hey Jude", "Beatles"),
            ("Adele - Hello (Official Video)", "Adele - Hello (Official Music Video)", "Adele"),
            ("張宇 - 雨一直下", "雨一直下 - 張宇", "張宇"),
            ("Simon and Garfunkel - Cecilia", "Cecilia", "Simon & Garfunkel"),
            ("宇多田ヒカル - First Love", "First Love", "宇多田ヒカル"),
            ("아이유 IU - 좋은 날 Good Day MV", "좋은 날", "아이유"),
        ],
    )
    def test_same_song(self, name, title, artist):
        match = SongName(name).match(result(title, artist), 200)
        assert match and match.artist_confirmed and match.timing == FITS

    @pytest.mark.parametrize(
        "name, title, artist",
        [
            ("張惠妹 - 如果你也聽說", "听海", "张惠妹"),
            ("張惠妹 - 如果你也聽說", "如果你也听说", "周杰伦"),
            ("Adele - Hello", "Hello", "Lionel Richie"),
            ("IU (아이유) - Good Day (좋은 날)", "GANADARA (Feat. 아이유)", "박재범"),
            ("Mayday [ Here, After, Us ] Official Music Video", "Here", "¡MAYDAY!"),
            ("Let It Go (Idina Menzel)", "Let It Go", "Demi Lovato"),
            # The English half of a title is shared by unrelated songs
            ("周杰倫 Jay Chou【告白氣球 Love Confession】", "Love Confession", "Ruben"),
            # Nor is the artist in front of it the title
            ("倩女幽魂 - 张国荣", "张国荣 - 共您别离", "张国荣"),
            ("Adele - Hello", "Adele - Skyfall", "Adele"),
            # A title is not its own artist
            ("告白氣球 - 蔡依林", "告白气球", "告白气球"),
        ],
    )
    def test_other_song_even_at_the_same_length(self, name, title, artist):
        assert SongName(name).match(result(title, artist), 200) is None

    def test_a_qualifier_in_the_title_is_not_another_artist(self):
        name = "All Too Well (10 Minute Version) (Taylor's Version) (Lyric Video)"
        title = "All Too Well (10 Minute Version) (Taylor's Version)"
        match = SongName(name).match(result(title, "Taylor Swift"), 200)
        assert match and not match.artist_confirmed

    def test_another_recording_has_the_words_but_not_the_times(self):
        match = SongName("周杰倫 - 晴天 (演唱會 Live)").match(result("晴天", "周杰伦", 269), 310)
        assert match.artist_confirmed and match.timing == DIFFERS
        assert match.length_difference == 41

    @pytest.mark.parametrize(
        "name", ["後來", "René Liu - 後來", "陳小明 - 後來 (cover)", "後來 - KTV Channel Karaoke"]
    )
    def test_without_the_artist_the_length_has_to_agree(self, name):
        song = SongName(name)
        close = song.match(result("后来", "刘若英", 202), 200)
        assert close and not close.artist_confirmed
        assert song.match(result("后来", "刘若英", 210), 200) is None
        assert song.match(result("后来", "刘若英", None), 200) is None
