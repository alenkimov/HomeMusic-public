"""Unit tests for rich lyrics parsers (TTML, Spicy Lyrics, Spotify, Kugou KRC, Musixmatch RichSync,
LyricsPlus duets/bg, Genius HTML cleaning) and provider registry."""

from __future__ import annotations

from app.lyrics import parse, providers, sources_extra


def test_parse_ttml_duets_syllables_and_background():
    xml = """<?xml version="1.0" encoding="UTF-8"?>
    <tt xmlns="http://www.w3.org/ns/ttml" xmlns:ttm="http://www.w3.org/ns/ttml#metadata">
      <head><metadata>
        <ttm:agent type="person" xml:id="v1"/>
        <ttm:agent type="person" xml:id="v2"/>
        <ttm:agent type="group" xml:id="v1000"/>
      </metadata></head>
      <body>
        <div>
          <p begin="3.432" end="6.045" ttm:agent="v1">
            <span begin="3.432" end="4.100">good</span><span begin="4.100" end="5.000">bye</span>
            <span begin="5.000" end="6.045">now</span>
          </p>
          <p begin="10.000" end="14.000" ttm:agent="v2">
            <span begin="10.000" end="11.000">Tell</span> <span begin="11.000" end="12.000">me</span>
            <span ttm:role="x-bg"><span begin="12.500" end="13.200">(oh,</span> <span begin="13.200" end="14.500">oh)</span></span>
          </p>
        </div>
      </body>
    </tt>"""
    lines = parse.parse_ttml(xml)
    assert len(lines) == 2

    first = lines[0]
    assert first["t"] == 3432
    assert first["end"] == 6045
    assert first["text"] == "goodbye now"
    assert not first.get("opposite")
    assert first["words"] == [
        {"t": 3432, "end": 4100, "text": "good", "part": True},
        {"t": 4100, "end": 5000, "text": "bye"},
        {"t": 5000, "end": 6045, "text": "now"},
    ]

    second = lines[1]
    assert second["opposite"] is True
    assert second["text"] == "Tell me"
    assert second["end"] == 14500  # extended by background vocal
    assert second["bg"] == [
        {
            "t": 12500,
            "end": 14500,
            "text": "(oh, oh)",
            "words": [
                {"t": 12500, "end": 13200, "text": "(oh,"},
                {"t": 13200, "end": 14500, "text": "oh)"},
            ],
        }
    ]


def test_parse_ttml_solo_v2_not_forced_right():
    xml = """<tt xmlns="http://www.w3.org/ns/ttml" xmlns:ttm="http://www.w3.org/ns/ttml#metadata">
      <body ttm:agent="v2"><div><p begin="1.0" end="2.0">Solo line</p></div></body>
    </tt>"""
    lines = parse.parse_ttml(xml)
    assert len(lines) == 1
    assert not lines[0].get("opposite")


def test_parse_spicy_syllable_and_static():
    payload = {
        "Type": "Syllable",
        "Content": [
            {
                "OppositeAligned": False,
                "Lead": {
                    "StartTime": 1.0,
                    "EndTime": 3.0,
                    "Syllables": [
                        {"Text": "Hel", "StartTime": 1.0, "EndTime": 1.4, "IsPartOfWord": True},
                        {"Text": "lo", "StartTime": 1.4, "EndTime": 2.0, "IsPartOfWord": False},
                        {"Text": "world", "StartTime": 2.0, "EndTime": 3.0, "IsPartOfWord": False},
                    ],
                },
            },
            {
                "OppositeAligned": True,
                "Lead": {
                    "StartTime": 4.0,
                    "EndTime": 6.0,
                    "Syllables": [
                        {"Text": "Answer", "StartTime": 4.0, "EndTime": 5.5, "IsPartOfWord": False},
                    ],
                },
                "Background": [
                    {
                        "StartTime": 5.0,
                        "EndTime": 6.5,
                        "Syllables": [
                            {"Text": "(yeah)", "StartTime": 5.0, "EndTime": 6.5, "IsPartOfWord": False},
                        ],
                    }
                ],
            },
        ],
    }
    lines, plain = parse.parse_spicy(payload)
    assert plain is None
    assert lines is not None and len(lines) == 2
    assert lines[0]["text"] == "Hello world"
    assert lines[0]["words"] == [
        {"t": 1000, "end": 1400, "text": "Hel", "part": True},
        {"t": 1400, "end": 2000, "text": "lo"},
        {"t": 2000, "end": 3000, "text": "world"},
    ]
    assert not lines[0].get("opposite")
    assert lines[1]["opposite"] is True
    assert lines[1]["bg"] == [
        {"t": 5000, "end": 6500, "text": "(yeah)", "words": [{"t": 5000, "end": 6500, "text": "(yeah)"}]}
    ]

    lines2, plain2 = parse.parse_spicy({"Type": "Static", "Content": [{"Text": "Line 1"}, {"Text": "Line 2"}]})
    assert lines2 is None
    assert plain2 == "Line 1\nLine 2"


def test_parse_lyricsplus_duet_and_background():
    rows = [
        {
            "time": 1000,
            "duration": 2000,
            "text": "First line",
            "element": {"singer": "v1"},
            "syllabus": [
                {"time": 1000, "duration": 900, "text": "First "},
                {"time": 1900, "duration": 1100, "text": "line"},
            ],
        },
        {
            "time": 4000,
            "duration": 3000,
            "text": "Second (echo)",
            "element": {"singer": "v2"},
            "syllabus": [
                {"time": 4000, "duration": 1000, "text": "Second "},
                {"time": 5500, "duration": 1500, "text": "(echo)", "isBackground": True},
            ],
        },
    ]
    lines = parse.parse_lyricsplus(rows)
    assert len(lines) == 2
    assert not lines[0].get("opposite")
    assert lines[0]["words"][0]["end"] == 1900
    assert lines[1]["opposite"] is True
    assert lines[1]["text"] == "Second"
    assert lines[1]["bg"] == [{"t": 5500, "end": 7000, "text": "(echo)", "words": [{"t": 5500, "end": 7000, "text": "(echo)"}]}]


def test_parse_krc_and_richsync():
    krc = "\n".join([
        "[0,90]<0,30,0>Song - Artist",
        "[90,90]<0,40,0>Lyrics by：Someone",
        "[370,2624]<0,336,0>Is <336,285,0>this <621,355,0>real",
    ])
    krc_lines = parse.parse_krc(krc)
    assert len(krc_lines) == 1
    assert krc_lines[0]["text"] == "Is this real"
    assert krc_lines[0]["words"] == [
        {"t": 370, "end": 706, "text": "Is"},
        {"t": 706, "end": 991, "text": "this"},
        {"t": 991, "end": 1346, "text": "real"},
    ]

    mxm = parse.parse_musixmatch_richsync([
        {"ts": 1.0, "te": 3.0, "x": "One two", "l": [{"c": "One", "o": 0.0}, {"c": " ", "o": 0.5}, {"c": "two", "o": 0.6}]}
    ])
    assert len(mxm) == 1
    assert mxm[0]["text"] == "One two"
    assert mxm[0]["words"] == [
        {"t": 1000, "end": 1500, "text": "One"},
        {"t": 1600, "end": 3000, "text": "two"},
    ]


def test_genius_html_cleaning_and_provider_registry():
    html_doc = """
    <div data-lyrics-container="true">
      <div data-exclude-from-selection="true">ContributorsTranslations</div>
      [Куплет 1]<br/>Тёплое\u2005место<br/>Звёздная пыль
    </div>
    """
    assert sources_extra._clean_genius_html(html_doc) == "Тёплое место\nЗвёздная пыль"
    expected_sources = [
        "spicylyrics", "lrcred", "lyricsplus", "amll_ttml", "yandex",
        "lrclib", "kugou", "netease", "musixmatch", "genius",
    ]
    assert providers.ORDER == expected_sources
    assert list(providers.PROVIDERS) == expected_sources
    assert list(providers.TITLES) == expected_sources
    assert set(providers.LEGACY_TITLES) == {"karalyr", "fkcensor", "spotify", "qqmusic", "ovh"}


def test_clean_settings_drops_retired_sources_and_legacy_labels_remain_safe():
    from app.api.lyrics import _source_title
    from app.lyrics import lab_candidates, passport, service

    cleaned = service._clean({
        "sources": [
            {"id": "karalyr", "on": True},
            {"id": "yandex", "on": False},
            {"id": "spotify", "on": True},
            {"id": "fkcensor", "on": True},
            {"id": "qqmusic", "on": False},
            {"id": "ovh", "on": True},
            {"id": "genius", "on": False},
        ],
        "retry_days": 7,
        "on_add": True,
    })
    assert [x["id"] for x in cleaned["sources"]] == [
        "yandex", "genius", "spicylyrics", "lrcred", "lyricsplus", "amll_ttml", "lrclib", "kugou", "netease", "musixmatch",
    ]
    by_id = {x["id"]: x["on"] for x in cleaned["sources"]}
    assert by_id["yandex"] is False and by_id["genius"] is False and by_id["lrclib"] is True

    for src, title in providers.LEGACY_TITLES.items():
        assert _source_title(src) == title
        assert passport.source_title_of(src) == title
        assert lab_candidates.source_label(src) == title
    assert [r.id for r in passport._order_sources(["spotify", "yandex", "ovh"], "spotify")] == ["spotify", "yandex", "ovh"]


def test_load_lyricsfile_preserves_yaml_boolean_and_null_words():
    doc = """
lines:
  - start_ms: 149360
    end_ms: 152000
    text: A song that goes on and on
    words:
      - start_ms: 149360
        text: "A "
      - start_ms: 149525
        text: "song "
      - start_ms: 149834
        text: "that "
      - start_ms: 150275
        text: "goes "
      - start_ms: 150672
        text: "on "
      - start_ms: 150931
        text: "and "
      - start_ms: 151259
        text: on
  - start_ms: 153000
    end_ms: null
    text: Turn it off, say yes or no
    words:
      - start_ms: 153000
        text: "Turn it "
      - start_ms: 153400
        text: off
      - start_ms: 153800
        text: yes
      - start_ms: 154200
        text: no
  - start_ms: 155000
    text: No
    words:
      - start_ms: 155000
        end_ms: 155600
        text: No
"""
    lines = parse.load_lyricsfile(doc)
    assert len(lines) == 3
    assert [w["text"] for w in lines[0]["words"]] == ["A", "song", "that", "goes", "on", "and", "on"]
    assert lines[1].get("end") is None
    assert [w["text"] for w in lines[1]["words"]] == ["Turn it", "off", "yes", "no"]
    assert lines[2]["text"] == "No"
    assert lines[2]["words"] == [{"t": 155000, "end": 155600, "text": "No"}]
