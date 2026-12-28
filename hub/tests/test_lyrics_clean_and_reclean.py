"""Unit tests for lyrics credit/name-list/banner cleaning, vocal-edge scrubbing, and tidy unification."""

from __future__ import annotations

import pytest

from app.lyrics import clean, judge, reclean
from app.lyrics.timing_eval import WhisperWord
from app.tidy import rules


@pytest.mark.parametrize(
    "credit_line",
    [
        "AmalaZandileDlamini/DavidSprecher/ChristopherSmithJr./JonasGwangwa/WilliamFadhili",
        "JordanBenjamin/KevinHissink/TaylorBird",
        "AmyWadge/MaxWolfgang/SamRobinson",
        "Marshall Mathers/Andre R. Young/Mike Elizondo/Tom Coster",
        "Ed Sheeran/Steve Mac/Johnny McDaid/Kandi Burruss/Kevin Briggs/Tameka Cottle",
        'Max Martin/Oscar Holter/Abel "The Weeknd" Tesfaye/Ahmad Balshe/Jason "DaHeala" Quenneville',
        "P!NK/Nate Ruess/Jeff Bhasker",
        "Азиз Алпысбаев/Бахтияр Куспеков/Азамат Маркленов/Илья Гумённый/Алдияр Жапарханов",
        "Jonny Stewart/Sam Pope/Luke Taylor/Aaron Sloan/Bobby Waters",
        "Lyrics by：Camron Thomaz/Lukas Forchhammer/JP Makhlouf/Alex Makhlouf/Samuel Frisch/Henry Walter",
        "Lyricist：Sean Douglas/Patrick Gemayel/David Macklovitch/Karim Kharbouch/Stephanie Victoria Allen",
        "Lyricst：Nicholas Gale/Maxwell George Schneider/Aaron Hibell/Pablo Bowman/Tom Straete Lagergren",
        "作 词 : $uicideboy$",
        "作 曲 : $uicideboy$",
        "编 曲 : Budd Dwyer",
        "制 作 人 : Scott",
        "Compositor: Andy Clutterbuck / James Hatcher",
        "Autor: Ivan Petrov",
        "ARTIST: Lowswimmer",
        "Artist：joe cocker",
        "Title: Leave Me Alone",
        "Album: Some Album",
        "by:DJ DELACROIX/OXXED/!NFNX",
        "Автор текста и музыки – Юрий Шевчук Вокал Юрий Шевчук, Алёна Романова",
        "Слова и музыка — Виктор Цой",
        "Written by John Doe",
        "Produced by Metro Boomin",
        "Prod. by Pierre Bourne",
        "Lyrics by Max Martin",
    ],
)
def test_leading_and_trailing_credits_are_stripped(credit_line: str) -> None:
    lines = [
        credit_line,
        "First real sung line of the track",
        "Second real sung line of the track",
        "Third real sung line of the track",
        "Fourth real sung line of the track",
    ]
    res = clean.clean_lyrics_payload(None, "\n".join(lines))
    assert res.lines_text == lines[1:]
    assert res.stripped_ads == [credit_line]
    assert clean.find_junk_indices(lines) == [0]

    tail_lines = [*lines[1:], credit_line]
    tail_res = clean.clean_lyrics_payload(None, "\n".join(tail_lines))
    assert tail_res.lines_text == lines[1:]
    assert tail_res.stripped_ads == [credit_line]
    assert clean.find_junk_indices(tail_lines) == [4]


@pytest.mark.parametrize(
    "banner_line",
    [
        "StillLovingYou(Remastered2015)-Scorpions",
        "CraveYou(AdventureClubRemix)-FlightFacilities/Giselle",
        'INeedSomeSleep(From"Shrek2"Soundtrack)-Eels',
        "WhiteCube（+VoiceVersion-中田ヤスタカ（中田康貴/苺りなはむ",
        "MyTrigger（触发器（OlinBatistaRemix-MiikeSnow",
        "Mind Tricks  -Bassnectar /G.Jones /Lafa Taylor",
        "Scary Garry (Jidanofu Remix|Explicit) - Jidanofu/Kaito Shoma/Kingpin Skinny P**p/DJ Paul",
        'The Hanging Tree (From "The Hunger Games: Mockingjay" Soundtrack) - James Newton Howard',
        "Rumour Mill (造谣者) (Jesse Rose Remix) - Rudimental (根基乐团)/Anne-Marie (阿内·玛丽)/Will Heard",
        "Scars (SBTRKT Remix) - Basement Jaxx (地下室混音小子)/Kelis (凯丽思)/Meleka & Chipmunk",
    ],
)
def test_standalone_line_zero_banners_are_stripped_without_metadata(banner_line: str) -> None:
    lines = [
        banner_line,
        "First real sung verse line",
        "Second real sung verse line",
        "Third real sung verse line",
    ]
    res = clean.clean_lyrics_payload(None, "\n".join(lines))
    assert res.lines_text == lines[1:]
    assert res.stripped_ads == [banner_line]


def test_metadata_assisted_banner_and_backwards_compatibility() -> None:
    lines = [
        "Leave Me Alone - NF",
        "I don't wanna talk right now",
        "Quiet in the room tonight",
        "Leave me in the dark",
    ]
    without_meta = clean.clean_lyrics_payload(None, "\n".join(lines))
    assert without_meta.lines_text == lines

    with_meta = clean.clean_lyrics_payload(
        None,
        "\n".join(lines),
        track_title="Leave Me Alone",
        track_artist="NF",
    )
    assert with_meta.lines_text == lines[1:]
    assert with_meta.stripped_ads == ["Leave Me Alone - NF"]

    # Repeated line 0 (part of chorus) must never be treated as a banner
    repeated = [
        "Leave Me Alone - NF",
        "Quiet in the room tonight",
        "Leave Me Alone - NF",
    ]
    rep_res = clean.clean_lyrics_payload(
        None,
        "\n".join(repeated),
        track_title="Leave Me Alone",
        track_artist="NF",
    )
    assert rep_res.lines_text == repeated


@pytest.mark.parametrize(
    "header",
    [
        "Chorus:",
        "Припев:",
        "Куплет 1:",
        "Strophe I:",
        "Verse 2:",
        "[Intro: Eminem]",
        "(Chorus)",
    ],
)
def test_section_headers_are_stripped(header: str) -> None:
    lines = [
        header,
        "First real sung line",
        "Second real sung line",
        "Third real sung line",
    ]
    res = clean.clean_lyrics_payload(None, "\n".join(lines))
    assert res.lines_text == lines[1:]
    assert res.stripped_ads == []


def test_bare_word_without_colon_or_brackets_is_not_section_header() -> None:
    lines = [
        "Chorus",
        "First real sung line",
        "Second real sung line",
        "Third real sung line",
    ]
    res = clean.clean_lyrics_payload(None, "\n".join(lines))
    assert res.lines_text == lines


@pytest.mark.parametrize(
    "sung_line",
    [
        "6:45 in the mornin'",
        "11:11, 11:11",
        "It's 5:3666",
        "A las 3:00 se va para el beauty",
        'Она говорит: "Дай мне своё сердце, я сохраню',
        'Осипший голос пел: "Love you"',
        "Боюсь сказать водителю: останови на следующей",
        "Детство: как страшно и весело",
        "Всё имеет конец:",
        "Но мама, прошу лишь одного: похороните меня за плинтусом",
        "Музыка-сука, почему меня так прёт?",
        "Моя музыка всегда со мной",
        "Пусть музыка играет",
        "Слова, слова",
        "Written in these walls are the stories that I can't explain",
        "Artists in the ground found an infusionary",
        "漢気見せる《主夫/主婦》 仁義を守る《主夫/主婦》",
        "YeaH, yeaH, yeaH",
        "La / La / La",
        "Yeah / Yeah / Yeah",
        "eat/sleep/rave/repeat",
        "work/play/live",
        "12/05/2020",
        "MoneyPosse",
        "TeamSESH DeadBoys",
        "Uh, DooMee on the beat, DooMee hustle hard",
    ],
)
def test_false_positive_guardrails_are_never_stripped(sung_line: str) -> None:
    lines = [
        sung_line,
        "We keep singing through the night",
        "Hold on until the morning light",
        "Everything feels right",
    ]
    res = clean.clean_lyrics_payload(None, "\n".join(lines))
    assert res.lines_text == lines
    assert res.stripped_ads == []
    assert clean.find_junk_indices(lines) == []
    assert [j for j in rules.lyric_junk(lines) if j.sure] == []


def test_tidy_rules_unifies_with_clean_find_junk_indices() -> None:
    lines = [
        "AmalaZandileDlamini/DavidSprecher/ChristopherSmithJr./JonasGwangwa/WilliamFadhili",
        "First sung line",
        "Second sung line",
        "Third sung line",
        "Подпишись на наш канал",
        "Fourth sung line",
        "Fifth sung line",
        "Sixth sung line",
        "Written by John Doe",
    ]
    junk = rules.lyric_junk(lines)
    assert [(j.index, j.sure) for j in junk] == [(0, True), (4, False), (8, True)]


def test_peer_consensus_scrubs_single_provider_edge_metadata() -> None:
    body = [
        "We are running through the city",
        "Lights are shining in the dark",
        "Never gonna slow it down",
        "Hands up till the morning comes",
    ]
    lp_cleaned = clean.CleanedLyrics(
        lines_json=[{"t": i * 2000, "text": ln} for i, ln in enumerate(["El Wetto：", *body])],
        plain="\n".join(["El Wetto：", *body]),
        lines_text=["El Wetto：", *body],
        stripped_ads=[],
    )
    lrc_cleaned = clean.CleanedLyrics(lines_json=None, plain="\n".join(body), lines_text=list(body), stripped_ads=[])
    gen_cleaned = clean.CleanedLyrics(lines_json=None, plain="\n".join(body), lines_text=list(body), stripped_ads=[])

    scrubbed = judge.scrub_peer_consensus_edges(
        [
            (1, "lyricsplus", lp_cleaned, []),
            (2, "lrclib", lrc_cleaned, []),
            (3, "genius", gen_cleaned, []),
        ]
    )
    _vid, _src, out_lp, out_ads = scrubbed[0]
    assert out_lp.lines_text == body
    assert out_lp.lines_json is not None and len(out_lp.lines_json) == len(body)
    assert out_ads == ["El Wetto："]


def test_whisper_vocal_onset_scrubs_unsung_prevocal_metadata() -> None:
    whisper_words = [
        WhisperWord(start_ms=5000 + i * 350, end_ms=5300 + i * 350, norm=w)
        for i, w in enumerate(["running", "through", "city", "lights", "shining", "dark", "never", "slow"])
    ]
    cleaned_meta = clean.CleanedLyrics(
        lines_json=[
            {"t": 200, "end": 1800, "text": "El Wetto："},
            {"t": 5000, "end": 7000, "text": "Running through the city"},
            {"t": 7200, "end": 9500, "text": "Lights are shining dark"},
        ],
        plain="El Wetto：\nRunning through the city\nLights are shining dark",
        lines_text=["El Wetto：", "Running through the city", "Lights are shining dark"],
        stripped_ads=[],
    )
    out_cl, dropped = judge.scrub_unsung_prevocal_edge(cleaned_meta, whisper_words)
    assert dropped == "El Wetto："
    assert out_cl.lines_text == ["Running through the city", "Lights are shining dark"]
    assert out_cl.lines_json is not None and len(out_cl.lines_json) == 2

    # If the pre-vocal line overlaps with sung Whisper words in the first 25%, it must stay intact
    cleaned_sung = clean.CleanedLyrics(
        lines_json=[
            {"t": 200, "end": 1800, "text": "Running through:"},
            {"t": 5000, "end": 7000, "text": "Running through the city"},
            {"t": 7200, "end": 9500, "text": "Lights are shining dark"},
        ],
        plain="Running through:\nRunning through the city\nLights are shining dark",
        lines_text=["Running through:", "Running through the city", "Lights are shining dark"],
        stripped_ads=[],
    )
    kept_cl, kept_drop = judge.scrub_unsung_prevocal_edge(cleaned_sung, whisper_words)
    assert kept_drop is None
    assert kept_cl.lines_text == cleaned_sung.lines_text


def test_reclean_lines_need_clean_helper() -> None:
    assert reclean.lines_need_clean(
        ["AmalaZandileDlamini/DavidSprecher/ChristopherSmithJr.", "Line 1", "Line 2"],
        "Won't Bite",
        "Doja Cat",
    )
    assert reclean.lines_need_clean(["Chorus:", "Line 1", "Line 2"], "Song", "Artist")
    assert not reclean.lines_need_clean(["Line 1", "Line 2", "Line 3"], "Song", "Artist")
