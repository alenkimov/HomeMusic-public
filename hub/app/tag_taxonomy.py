"""Canonical tag taxonomy and raw-tag normalisation («мясорубка тегов»).

External metadata sources (Spotify, Deezer, Apple Music, Yandex Music, Hitmoz, Last.fm, GPU embedder) emit hundreds
of overlapping, multilingual, composite, or corrupted tag strings. Raw evidence is preserved in `Track.genre_sources`,
while this module projects trusted service/GPU strings onto a small, curated canonical vocabulary split across three
Hub-managed groups:

- `genre`   («Жанр»)       — ~92 clean genres (Russian names + standard international names like K-Pop, J-Pop, R&B, Lo-Fi) and internet micro-genres
- `context` («Контекст»)   — 10 contexts (Саундтрек, Аниме, Игры, Детская, Акустика, Концерт, А капелла, Азиатская, Африканская, Ближневосточная)
- `mood`    («Настроение») — 8 moods (Спокойное, Энергичное, Грустное, Мрачное, Танцевальное, Романтичное, Агрессивное, Светлое)

Unknown raw tokens are never shown verbatim in the UI; callers record them in `tag_aliases` as `pending` so the nightly
AI pass can classify or ignore them once and cache the result forever.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

CanonicalGroup = Literal["genre", "context", "mood"]
TagTarget = tuple[CanonicalGroup, str]

CANONICAL_GENRES: tuple[str, ...] = (
    "Поп",
    "Рок",
    "Альтернатива",
    "Инди",
    "Электроника",
    "Хип-хоп",
    "Эмо-рэп",
    "Абстрактный хип-хоп",
    "Клауд-рэп",
    "Дрилл",
    "Гангста-рэп",
    "Бум-бэп",
    "Трэп",
    "Фонк",
    "R&B",
    "Соул",
    "Фанк",
    "Диско",
    "Хаус",
    "Техно",
    "Транс",
    "Драм-н-бэйс",
    "Дабстеп",
    "Брейкбит",
    "Синтпоп",
    "Синтвейв",
    "Эмбиент",
    "Даунтемпо",
    "Трип-хоп",
    "Lo-Fi",
    "Хардстайл",
    "Гиперпоп",
    "Чиптюн",
    "Метал",
    "Панк",
    "Пост-панк",
    "Хардкор",
    "Гранж",
    "Шугейз",
    "Эмо",
    "Рок-н-ролл",
    "Индастриал",
    "Джаз",
    "Блюз",
    "Фолк",
    "Кантри",
    "Классика",
    "Регги",
    "Ска",
    "Латино",
    "Афробит",
    "Шансон",
    "Авторская",
    "Эстрада",
    "Госпел",
    "Экспериментальная",
    "K-Pop",
    "J-Pop",
    "J-Rock",
    "Сити-поп",
    "Вокалоид",
    "Мейдкор",
    "Пост-рок",
    "Брейккор",
    "Витч-хаус",
    "Евробит",
    "Дрим-поп",
    "Дарксинт",
    "Вейпорвейв",
    "Совьетвейв",
    "Дарквейв",
    "Металкор",
    "IDM",
    "Нейрофанк",
    "Джангл",
    "Ликвид-фанк",
    "Гэридж",
    "Хэппи-хардкор",
    "J-Core",
    "Диджикор",
    "Сигилкор",
    "Архивкор",
    "Хардвейв",
    "Дрифт-фонк",
    "Мемфис-рэп",
    "Рейдж-рэп",
    "Мат-рок",
    "Мидвест-эмо",
    "Блэкгейз",
    "Кьют-рок",
    "EBM",
    "Нью-рейв",
)

MICRO_GENRES: frozenset[str] = frozenset({
    "Мейдкор", "Брейккор", "Витч-хаус", "Евробит", "Дарксинт", "Вейпорвейв",
    "Совьетвейв", "Дарквейв", "IDM", "Нейрофанк", "Джангл", "J-Core",
    "Диджикор", "Сигилкор", "Архивкор", "Хардвейв", "Дрифт-фонк",
    "Мат-рок", "Мидвест-эмо", "Блэкгейз",
})

CANONICAL_CONTEXTS: tuple[str, ...] = (
    "Саундтрек",
    "Аниме",
    "Игры",
    "Детская",
    "Акустика",
    "Концерт",
    "А капелла",
    "Азиатская",
    "Африканская",
    "Ближневосточная",
)

CANONICAL_MOODS: tuple[str, ...] = (
    "Спокойное",
    "Энергичное",
    "Грустное",
    "Мрачное",
    "Танцевальное",
    "Романтичное",
    "Агрессивное",
    "Светлое",
)

CANONICAL_BY_GROUP: dict[CanonicalGroup, tuple[str, ...]] = {
    "genre": CANONICAL_GENRES,
    "context": CANONICAL_CONTEXTS,
    "mood": CANONICAL_MOODS,
}

# Exact canonical lookup: (group, folded_name) -> (CanonicalGroup, canonical spelling)
_CANONICAL_INDEX: dict[tuple[str, str], TagTarget] = {
    (group, name.casefold()): (group, name)
    for group, names in CANONICAL_BY_GROUP.items()
    for name in names
}


def canonical_name(group: str, name: str) -> TagTarget | None:
    """Validate `(group, name)` against the curated taxonomy and return its exact canonical spelling."""
    return _CANONICAL_INDEX.get((group, " ".join(name.split()).casefold()))


# --------------------------------------------------------------------------- cleaning & splitting


_INVISIBLE = re.compile(r"[\ufeff\u200b\u200c\u200d\u2060\x00-\x1f\x7f]+")
_DOMAIN_OR_URL = re.compile(
    r"(?:https?://|www\.|\.(?:ru|me|cc|com|net|org|io|fm|su|рф|ua|by|kz|info|biz|tv|gg)\b)",
    re.IGNORECASE,
)
_SPLIT_RE = re.compile(r"[/;,|•]+")
_PURE_NUM = re.compile(r"^[\d\W_]+$")
_EDGE_JUNK = re.compile(r"^[\s\[\]\(\)\{\}\"'`«»·•\-–—_]+|[\s\[\]\(\)\{\}\"'`«»·•\-–—_]+$")

_DECADE_RE = re.compile(r"^(?:(?:19|20)\d0s?|\d0s)$", re.IGNORECASE)
_MB_FOLKSONOMY_NOISE: frozenset[str] = frozenset({
    "russian", "russia", "american", "usa", "british", "uk", "english", "french", "german",
    "italian", "spanish", "swedish", "canadian", "australian", "ukrainian", "belarusian", "polish",
    "male vocalists", "female vocalists", "vocalist", "vocalists", "singer", "band", "group",
    "solo", "duo", "alliteration", "queer", "lgbt", "lgbtq", "govno", "dicksucker", "ass",
    "racist", "shit", "crap", "trash", "garbage", "meme", "memes", "tiktok", "youtube",
    "soundcloud", "bandcamp", "roblox",
})


def repair_utf16_mojibake(value: str) -> str:
    """Repair ASCII strings mis-decoded as byte-swapped UTF-16 (`䰀漀挀愀氀ⴀ椀渀搀椀攀` -> `Local-indie`).

    Every byte-swapped ASCII char has low byte 0x00 and high byte in 0x20..0x7E. Real CJK characters
    (e.g. `動く城`) have non-zero low bytes and are left untouched.
    """
    swapped = 0
    chars: list[str] = []
    for ch in value:
        code = ord(ch)
        hi, lo = code >> 8, code & 0xFF
        if lo == 0 and 0x20 <= hi <= 0x7E:
            swapped += 1
            chars.append(chr(hi))
        elif code <= 0x7E and (ch.isspace() or ch in ",;/-_"):
            chars.append(ch)
        else:
            return value
    return "".join(chars) if swapped >= 2 else value


def normalize_raw(value: str) -> str:
    """Strip BOM/control chars, repair UTF-16LE/BE swapped ASCII, and collapse whitespace."""
    cleaned = _INVISIBLE.sub(" ", value)
    cleaned = repair_utf16_mojibake(cleaned)
    cleaned = " ".join(cleaned.split())
    return cleaned[:128]


def _key(value: str) -> str:
    return value.casefold().replace("ё", "е")


_IGNORE_EXACT: frozenset[str] = frozenset({
    "other", "unknown", "misc", "miscellaneous", "none", "n/a", "na", "null", "empty", "blank", "_blnk",
    "various", "various artists", "music", "audio", "mp3", "song", "songs", "track", "sound", "sounds",
    "general", "genre", "other genre", "international", "internat", "international pop", "modern",
    "favorites", "favourite", "favourites", "favorite", "loved", "awesome", "good", "nice", "best",
    "seen live", "under 2000 listeners", "spotify", "deezer", "yandex", "apple music", "hitmos", "itunes",
    "все жанры", "другое", "разное", "неизвестно", "без жанра", "музыка",
})

def is_junk(raw: str) -> bool:
    """True for obvious non-tag metadata noise (URLs, domains, numbers, generic placeholders)."""
    if not raw or len(raw) < 2:
        return True
    if raw.startswith("_") or _DOMAIN_OR_URL.search(raw) or _PURE_NUM.fullmatch(raw):
        return True
    stripped = _EDGE_JUNK.sub("", raw)
    if len(stripped) < 2:
        return True
    return _key(stripped) in _IGNORE_EXACT


# --------------------------------------------------------------------------- static alias dictionary


def _g(name: str) -> TagTarget:
    target = canonical_name("genre", name)
    if target is None:
        raise ValueError(f"unknown canonical genre: {name}")
    return target


def _c(name: str) -> TagTarget:
    target = canonical_name("context", name)
    if target is None:
        raise ValueError(f"unknown canonical context: {name}")
    return target


def _m(name: str) -> TagTarget:
    target = canonical_name("mood", name)
    if target is None:
        raise ValueError(f"unknown canonical mood: {name}")
    return target


def _build_static_map() -> dict[str, tuple[TagTarget, ...]]:
    raw_entries: dict[str, tuple[TagTarget, ...]] = {}

    def put(targets: tuple[TagTarget, ...], *aliases: str) -> None:
        for alias in aliases:
            raw_entries[_key(" ".join(alias.split()))] = targets

    # Register every canonical name itself first (so embedder/manual canonical names always round-trip).
    for group, names in CANONICAL_BY_GROUP.items():
        for name in names:
            raw_entries[_key(name)] = ((group, name),)

    # --- Pop & Vocal ---
    put((_g("Поп"),),
        "pop", "pop music", "ruspop", "russian pop", "dance-pop", "bubblegum pop", "teen pop", "europop",
        "euro pop", "art pop", "chamber pop", "baroque pop", "electropop-pop", "mainstream pop", "pop/international pop",
        "поп-музыка", "поп музыка", "русский поп", "зарубежный поп", "эстрадная музыка", "pop ballad", "ballad",
        "баллада", "adult contemporary", "schlager", "cantopop", "mandopop", "french pop", "uk pop", "latin pop",
        "swedish pop", "german pop", "italian pop", "spanish pop", "turkish pop", "arabic pop", "c-pop", "cpop")
    put((_g("Поп"), _m("Танцевальное")),
        "dance pop", "dance-pop", "club pop")
    put((_g("Поп"), _g("Диско"), _m("Танцевальное")),
        "disco pop")
    put((_g("Поп"), _g("Электроника")),
        "electropop", "electro pop", "electro-pop", "electronic pop", "future pop")
    put((_g("Поп"), _g("Рок")),
        "pop rock", "pop-rock", "pop/rock", "rock pop", "soft rock", "aor", "power pop", "поп-рок")
    put((_g("Поп"), _g("Альтернатива")),
        "alternative pop", "alt pop", "alt-pop", "альтернативный поп")
    put((_g("Поп"), _g("Инди")),
        "indie pop", "indie-pop", "инди-поп", "twee pop")
    put((_g("Поп"), _g("Фолк")),
        "folk pop", "folk-pop", "indie folk pop", "фолк-поп")
    put((_g("Поп"), _g("Хип-хоп")),
        "pop rap", "pop-rap", "поп-рэп")
    put((_g("Синтпоп"),),
        "synthpop", "synth-pop", "synth pop", "new wave", "newwave", "новая волна", "синт-поп")
    put((_g("Гиперпоп"),),
        "hyperpop", "hyperpopgenre", "гипер-поп")
    put((_g("Эстрада"),),
        "estrada", "rusestrada", "russian estrada", "советская эстрада", "русская эстрада")
    put((_g("K-Pop"),),
        "k-pop", "kpop", "korean pop", "к-поп", "кей-поп")
    put((_g("J-Pop"),),
        "j-pop", "jpop", "japanesepop", "japanese pop", "джей-поп", "японский поп", "shibuya-kei", "kayokyoku")
    put((_g("J-Rock"),),
        "j-rock", "jrock", "japanese rock", "visual kei", "джей-рок", "японский рок")
    put((_g("Сити-поп"),),
        "city pop", "city-pop", "citypop")
    put((_g("Вокалоид"),),
        "vocaloid", "utaite", "utau")

    # --- Rock, Alternative, Indie, Metal, Punk ---
    put((_g("Рок"),),
        "rock", "allrock", "rusrock", "russian rock", "classic rock", "modern rock", "hard rock", "hardrock",
        "roots rock", "southern rock", "heartland rock", "arena rock", "glam rock", "art rock", "surf rock",
        "stoner rock", "desert rock", "space rock", "noise rock", "psychedelic rock", "psych rock",
        "progressive rock", "prog rock", "prog-rock", "symphonic rock", "krautrock", "rock en español",
        "rock en espanol", "latin rock", "ukrrock", "ukrainian rock", "русский рок", "классический рок",
        "хард-рок", "хард рок", "прогрессивный рок", "психоделический рок", "софт-рок", "рок-музыка")
    put((_g("Рок"), _g("Электроника")),
        "electro rock", "electro roc", "electronic rock", "electro-rock", "synth rock", "электро-рок")
    put((_g("Рок"), _g("Блюз")),
        "blues rock", "blues-rock", "блюз-рок")
    put((_g("Рок"), _g("Фанк")),
        "funk rock", "funk-rock", "фанк-рок")
    put((_g("Рок"), _g("Фолк")),
        "folk rock", "folk-rock", "celtic rock", "фолк-рок")
    put((_g("Рок"), _g("Кантри")),
        "country rock", "country-rock", "americana", "alt-country", "кантри-рок")
    put((_g("Альтернатива"),),
        "alternative", "alt", "alternative rock", "alt rock", "alt-rock", "alternative music",
        "альтернативная музыка", "альтернативный рок", "alternativní hudba", "alternativni hudba",
        "britpop", "бритпоп", "post-britpop", "college rock",
        "russian alternative", "русская альтернатива", "русский альтернативный рок")
    put((_g("Инди"),),
        "indie", "local-indie", "local indie", "indie rock", "indie-rock", "garage rock", "garage",
        "lo-fi indie", "bedroom pop", "инди-рок", "инди рок", "гаражный рок", "indie music",
        "russian indie", "ru indie", "русское инди", "русский инди")
    put((_g("Инди"), _g("Фолк")),
        "indie folk", "indie-folk", "инди-фолк")
    put((_g("Пост-панк"),),
        "post-punk", "postpunk", "post punk", "gothic rock", "goth rock", "goth", "постпанк", "готик-рок",
        "готический рок", "russian post-punk", "russian post punk", "russian postpunk", "русский пост-панк",
        "русский постпанк")
    put((_g("Панк"),),
        "punk", "punk rock", "punk-rock", "pop punk", "pop-punk", "skate punk", "art-punk", "art punk",
        "garage punk", "folk punk", "anarcho-punk", "street punk", "панк-рок", "панк рок", "поп-панк",
        "russian punk", "ruspunk", "русский панк", "русский панк-рок")
    put((_g("Панк"), _m("Мрачное")),
        "horror punk", "russian horror punk", "хоррор-панк", "хоррор панк")
    put((_g("Хардкор"),),
        "hardcore", "hardcore punk", "post-hardcore", "posthardcore", "post hardcore", "screamo",
        "melodic hardcore", "beatdown", "хардкор-панк", "пост-хардкор", "скримо")
    put((_g("Метал"),),
        "metal", "металл", "heavy metal", "classicmetal", "classic metal", "alternative metal", "alternativemetal",
        "nu metal", "numetal", "nu-metal", "black metal",
        "death metal", "melodic death metal", "doom metal", "gothic metal", "gothicmetal", "power metal",
        "thrash metal", "progressive metal", "prog metal", "symphonic metal", "folk metal", "industrial metal",
        "sludge metal", "stoner metal", "groove metal", "speed metal", "glam metal", "viking metal",
        "djent", "хэви-метал", "ню-метал", "блэк-метал", "дэт-метал", "дум-метал")
    put((_g("Гранж"),),
        "grunge", "post-grunge", "пост-гранж")
    put((_g("Шугейз"),),
        "shoegaze", "nu-gaze", "russian shoegaze", "русский шугейз")
    put((_g("Эмо"), _m("Грустное")),
        "emo", "emo rock", "эмо-рок", "russian emo", "русское эмо", "русский эмо")
    put((_g("Эмо-рэп"), _m("Грустное")),
        "emo rap", "emo-rap", "russian emo rap", "эмо-рэп", "эмо рэп", "русский эмо-рэп", "sad rap")
    put((_g("Рок-н-ролл"),),
        "rock and roll", "rock & roll", "rock'n'roll", "rock n roll", "rnr", "rockabilly", "psychobilly",
        "рокабилли", "рокнролл")
    put((_g("Индастриал"),),
        "industrial", "industrial rock", "индастриал-рок")

    # --- Hip-Hop, Rap, R&B, Soul, Funk, Disco ---
    put((_g("Хип-хоп"),),
        "hip hop", "hip-hop", "hiphop", "rap", "rap/hip hop", "hip-hop & rap", "hip hop & rap", "hip-hop/rap",
        "rusrap", "russian rap", "foreignrap", "foreign rap", "alternative hip hop", "alt hip hop",
        "southern hip hop", "instrumental hip hop", "рэп", "русский рэп", "хип хоп", "хип-хоп и рэп")
    put((_g("Абстрактный хип-хоп"),),
        "abstract hip hop", "abstract hip-hop", "abstract rap", "experimental hip hop",
        "underground hip hop", "underground hip-hop", "underground rap",
        "russian underground", "ru underground", "russian underground rap",
        "conscious hip hop", "jazz rap", "абстрактный хип-хоп", "абстрактный рэп",
        "андеграунд рэп", "андеграунд хип-хоп")
    put((_g("Клауд-рэп"),),
        "cloud rap", "cloud-rap", "russian cloud rap", "клауд-рэп", "клауд рэп")
    put((_g("Дрилл"),),
        "drill", "uk drill", "ny drill", "russian drill", "grime", "дрилл", "грайм")
    put((_g("Гангста-рэп"),),
        "gangsta rap", "gangster rap", "g-rap", "street rap", "hardcore hip hop",
        "crunk", "dirty south", "гангста-рэп", "гангста рэп", "уличный рэп", "пацанский рэп")
    put((_g("Бум-бэп"),),
        "boom bap", "boom-bap", "old school hip hop", "old school rap",
        "east coast hip hop", "west coast hip hop", "golden age hip hop",
        "бум-бэп", "бум бэп", "олдскул рэп")
    put((_g("Трэп"),),
        "trap", "trap music", "latin trap", "trap latino", "melodic trap", "edm trap", "russian trap", "трэп-музыка")
    put((_g("Фонк"),),
        "phonk", "phonkgenre")
    put((_g("R&B"),),
        "r&b", "rnb", "r & b", "rhythm and blues", "contemporary r&b", "alternative r&b", "alt r&b", "рнб")
    put((_g("R&B"), _g("Соул")),
        "r&b & soul", "r&b/soul", "soul & r&b")
    put((_g("Соул"),),
        "soul", "neo soul", "neo-soul", "motown", "northern soul", "blue-eyed soul", "psychedelic soul", "нео-соул")
    put((_g("Фанк"),),
        "funk", "funk carioca", "baile funk", "p-funk", "g-funk", "boogie", "electro-funk", "nu-funk", "фанк-музыка")
    put((_g("Соул"), _g("Фанк")),
        "soul funk", "soul & funk", "soul/funk", "funk & soul")
    put((_g("Диско"),),
        "disco", "nu-disco", "nu disco", "italo disco", "italo-disco", "euro disco", "space disco", "ню-диско")

    # --- Electronic & Dance ---
    put((_g("Электроника"),),
        "electronic", "electro", "electronica", "electronics",
        "minimalism", "minimal", "microhouse", "bassgenre", "bass", "bass music", "future bass",
        "uk bass", "leftfield", "modular", "electrotango", "электронная музыка", "электро", "электронная")
    put((_m("Танцевальное"),),
        "dance", "club", "club music", "dance music", "танец", "танцевальная", "танцевальная музыка",
        "клубная", "клубная музыка", "taneční hudba", "tanecni hudba", "festival")
    put((_g("Электроника"), _m("Танцевальное")),
        "edm", "edmgenre", "dance & edm", "dance/edm", "eurodance", "electro/dance", "rave", "big room")
    put((_g("Хаус"),),
        "house", "electro house", "deep house", "tech house", "progressive house", "tropical house",
        "future house", "bass house", "slap house", "acid house", "french house", "chicago house",
        "soulful house", "melodic house", "afro house", "organic house",
        "дип-хаус", "электро-хаус", "тек-хаус")
    put((_g("Техно"),),
        "techno", "minimal techno", "detroit techno", "acid techno", "melodic techno", "hard techno",
        "industrial techno", "dub techno", "минимал-техно")
    put((_g("Транс"),),
        "trance", "psytrance", "psy-trance", "goa trance", "progressive trance", "uplifting trance",
        "vocal trance", "hard trance", "гоа-транс", "пси-транс")
    put((_g("Драм-н-бэйс"),),
        "drum and bass", "drum & bass", "drum'n'bass", "drum n bass", "dnb", "d&b", "jump up", "драм н бэйс")
    put((_g("Дабстеп"),),
        "dubstep", "brostep", "riddim", "melodic dubstep", "post-dubstep", "colour bass")
    put((_g("Брейкбит"),),
        "breakbeat", "breakbeatgenre", "breaks", "big beat", "биг-бит")
    put((_g("Синтвейв"),),
        "synthwave", "retrowave", "outrun", "ретровейв")
    put((_g("Эмбиент"),),
        "ambient", "ambientgenre", "dark ambient", "drone", "new age", "newage", "space ambient",
        "soundscape", "нью-эйдж", "дарк-эмбиент")
    put((_g("Даунтемпо"), _m("Спокойное")),
        "downtempo", "lounge", "chillout", "chill out", "chill-out", "chill beats", "easy listening",
        "chillwave", "chillhop", "лаунж", "чиллаут", "чиллвейв", "легкая музыка")
    put((_g("Электроника"), _m("Спокойное")),
        "chillstep", "ambient pop", "psybient", "psychill")
    put((_g("Трип-хоп"),),
        "trip hop", "trip-hop", "triphop", "triphopgenre")
    put((_g("Lo-Fi"),),
        "lo-fi", "lofi", "lo fi", "lofi hip hop", "lo-fi hip hop", "lofi beats", "lo-fi beats", "лоу-фай")
    put((_g("Хардстайл"),),
        "hardstyle", "hardcore techno", "rawstyle", "hands up", "jumpstyle", "хардкор-техно")
    put((_g("Чиптюн"),),
        "chiptune", "8-bit", "8bit", "bitpop", "nintendocore")

    # --- Jazz, Blues, Classical, Folk, Country, Reggae, World, etc. ---
    put((_g("Джаз"),),
        "jazz", "smooth jazz", "acid jazz", "jazz funk", "jazz-funk", "swing", "swing music", "big band",
        "bebop", "hard bop", "cool jazz", "free jazz", "modal jazz", "fusion", "jazz fusion", "tradjazz",
        "traditional jazz", "vocaljazz", "vocal jazz", "nu jazz", "nu-jazz", "gypsy jazz", "latin jazz",
        "cabaret", "dark cabaret", "кабаре", "свинг", "биг-бэнд", "джаз-фанк")
    put((_g("Джаз"), _g("Блюз")),
        "jazz blues", "jazz & blues", "jazz/blues", "джаз и блюз")
    put((_g("Блюз"),),
        "blues", "country blues", "delta blues", "chicago blues", "electric blues", "soul blues", "boogie-woogie")
    put((_g("Фолк"),),
        "folk", "eurofolk", "traditional folk", "neofolk", "neo-folk", "contemporary folk", "celtic",
        "irish folk", "nordic folk", "russian folk", "ethnic", "world", "world music", "caucasian",
        "кавказская музыка", "народная", "фолк-музыка", "этника")
    put((_g("Кантри"),),
        "country", "bluegrass", "honky tonk", "outlaw country", "modern country", "блюграсс")
    put((_g("Классика"),),
        "classical", "klassiek", "orchestral", "classical piano", "opera", "baroque", "romantic era",
        "modern classical", "neoclassical", "neo-classical", "contemporary classical", "chamber music",
        "symphony", "choral", "gregorian chant", "piano", "instrumental classical", "классическая музыка",
        "неоклассика", "опера", "оркестровая")
    put((_g("Регги"),),
        "reggae", "dub", "roots reggae", "dancehall", "dance hall", "ragga", "reggae fusion", "lovers rock",
        "даб", "дэнсхолл")
    put((_g("Ска"),),
        "ska", "ska punk", "ska-punk", "2 tone", "rocksteady", "ска-панк")
    put((_g("Регги"), _g("Ска")),
        "reggae/ska", "ska/reggae")
    put((_g("Латино"),),
        "latin", "latin music", "latijnse muziek", "latinfolk", "latin folk", "reggaeton", "bossa nova",
        "bossanova", "samba", "cumbia", "tango", "bolero", "bachata", "salsa", "merengue", "flamenco",
        "mariachi", "tejano", "banda", "norteño", "norteno", "sierreño", "sierreno", "corridos", "mpb",
        "brazilian", "brazilian music", "бразильская музыка", "реггетон", "босса-нова", "самба", "танго",
        "бачата", "фламенко", "кумбия", "латиноамериканская")
    put((_g("Афробит"),),
        "afrobeats", "afrobeat", "amapiano", "afropop", "afro-pop", "афробитс")
    put((_g("Шансон"),),
        "chanson", "shanson", "russian chanson", "french chanson", "русский шансон")
    put((_g("Авторская"),),
        "singer-songwriter", "singer & songwriter", "singer/songwriter", "bards", "rusbards", "foreignbard",
        "bard", "авторская песня", "барды", "бард-рок")
    put((_g("Госпел"),),
        "gospel", "christian", "ccm", "worship", "devotional", "christian rock", "christian pop",
        "христианская музыка", "духовная музыка")
    put((_g("Экспериментальная"),),
        "experimental", "avant-garde", "avant garde", "noise", "harsh noise", "musique concrete",
        "art music", "экспериментальная музыка", "авангард", "нойз")
    put((_c("Азиатская"),),
        "asian", "asian music", "азиатская музыка", "aziatische muziek", "asijská hudba", "asijska hudba",
        "japanese", "korean", "chinese", "j-indie", "k-indie", "k-rap", "k-r&b", "t-pop", "v-pop")
    put((_c("Африканская"),),
        "african", "african music", "африканская музыка", "africká hudba", "africka hudba", "afrikaanse muziek")
    put((_c("Ближневосточная"),),
        "middle eastern", "arabic", "arabic music", "arabische muziek", "арабская музыка", "восточная музыка")

    # --- Contexts ---
    put((_c("Саундтрек"),),
        "soundtrack", "ost", "film scores", "film score", "score", "movie soundtrack", "cinema", "films",
        "film", "tvseries", "tv series", "tv soundtrack", "animated", "animation", "musicals", "musical",
        "broadway", "stage & screen", "disney", "саундтреки", "киномузыка", "мюзикл", "сериалы")
    put((_c("Аниме"),),
        "anime", "anisong", "anime ost", "anime soundtrack", "anime opening", "anime ending", "аниме-музыка")
    put((_c("Игры"),),
        "game", "games", "video game", "video games", "video game music", "vgm", "gaming", "game ost",
        "game soundtrack", "videohry", "игровая музыка")
    put((_c("Саундтрек"), _c("Игры")),
        "films/games", "фильмы/игры", "filmy/videohry", "film/games", "movies/games")
    put((_c("Детская"),),
        "children's music", "childrens music", "children", "forchildren", "kids", "kids music",
        "детская музыка", "для детей", "детские песни")
    put((_c("Детская"), _m("Спокойное")),
        "lullaby", "lullabies", "колыбельная", "колыбельные")
    put((_c("Акустика"),),
        "acoustic", "unplugged", "acoustic guitar", "акустическая")
    put((_c("Концерт"),),
        "live", "concert", "live recording", "концертная запись", "лайв")
    put((_c("А капелла"),),
        "a cappella", "acappella", "a capella", "acapella", "акапелла")

    # --- Moods (from Last.fm, file tags, etc.) ---
    put((_m("Спокойное"),),
        "chill", "calm", "relax", "relaxing", "relaxed", "peaceful", "mellow", "soothing", "soft", "gentle",
        "sleep", "sleeping", "study", "studying", "focus", "meditation", "zen", "quiet", "laid back",
        "laid-back", "спокойная", "расслабляющая", "чилл", "релакс")
    put((_m("Энергичное"),),
        "energetic", "energy", "upbeat", "workout", "gym", "running", "hype", "pump", "pumped", "driving",
        "fast", "high energy", "adrenaline", "motivation", "motivational", "epic", "powerful", "intense",
        "энергичная", "бодрая", "драйв", "эпичная", "для тренировок")
    put((_m("Грустное"),),
        "sad", "melancholy", "melancholic", "bittersweet", "heartbreak", "lonely", "loneliness", "depressing",
        "depressive", "emotional", "tearjerker", "nostalgic", "nostalgia", "wistful", "somber", "blue",
        "грустная", "меланхоличная", "меланхолия", "печальная", "ностальгия")
    put((_m("Мрачное"),),
        "dark", "atmospheric", "eerie", "haunting", "brooding", "moody", "ominous", "spooky", "creepy",
        "sinister", "gloomy", "noir", "mystery", "mysterious", "мрачная", "атмосферная", "темная")
    put((_m("Танцевальное"),),
        "danceable", "groovy", "groove", "party", "bouncy", "clubbing", "funky", "catchy",
        "вечеринка", "грув")
    put((_m("Романтичное"),),
        "romantic", "romance", "dreamy", "sensual", "sexy", "love", "love song", "intimate", "tender",
        "warm", "sweet", "passionate", "романтика", "романтичная", "лиричная", "нежная")
    put((_m("Агрессивное"),),
        "aggressive", "angry", "rage", "heavy", "brutal", "raw", "fierce", "violent", "hard", "mosh",
        "агрессивная", "тяжелая", "злая")
    put((_m("Светлое"),),
        "happy", "cheerful", "uplifting", "sunny", "joyful", "summer", "feel good", "feel-good", "bright",
        "fun", "playful", "positive", "optimistic", "kawaii", "cute", "веселая", "позитивная", "летняя",
        "солнечная", "радостная")

    # Multi-genre/context shortcuts often emitted verbatim by Last.fm/Spotify
    put((_g("Рок"), _c("Аниме")), "anime rock")
    put((_g("Поп"), _c("Аниме")), "anime pop")
    put((_g("Рок"), _c("Акустика")), "acoustic rock")
    put((_g("Поп"), _c("Акустика")), "acoustic pop")
    put((_g("Фолк"), _c("Акустика")), "acoustic folk")

    # --- Subgenres & Internet Micro-Genres (dual-mapped to specific tag + parent macro-genre/mood) ---
    put((_g("Мейдкор"), _g("Пост-рок"), _g("Пост-панк")), "maidcore", "maid-core", "maid core", "мэйдкор", "мейдкор")
    put((_g("Пост-рок"),), "post-rock", "postrock", "post rock", "пост-рок", "построк")
    put((_g("Пост-рок"), _g("Метал")), "post-metal", "postmetal", "post metal", "пост-метал")
    put((_g("Брейккор"), _g("Брейкбит")), "breakcore", "mashcore", "raggacore", "lolicore", "брейккор", "мэшкор")
    put((_g("Витч-хаус"), _g("Электроника"), _m("Мрачное")), "witch house", "witch-house", "witchhouse", "витч-хаус", "вич-хаус")
    put((_g("Евробит"), _g("Электроника"), _m("Энергичное")), "eurobeat", "super eurobeat", "евробит")
    put((_g("Дрим-поп"), _g("Инди"), _m("Романтичное")), "dream pop", "dreampop", "dream-pop", "дрим-поп")
    put((_g("Дарксинт"), _g("Синтвейв")), "darksynth", "cyberpunk", "horror synth", "дарксинт")
    put((_g("Вейпорвейв"), _g("Синтвейв")), "vaporwave", "future funk", "mallsoft", "slushwave", "вейпорвейв", "фьюче-фанк")
    put((_g("Совьетвейв"), _g("Синтвейв")), "sovietwave", "soviet wave", "совьетвейв", "советвейв")
    put((_g("Дарквейв"), _g("Пост-панк"), _g("Синтпоп")),
        "darkwave", "dark wave", "coldwave", "cold wave", "minimal wave", "ethereal wave", "дарквейв", "колдвейв")
    put((_g("Металкор"), _g("Метал"), _g("Хардкор")),
        "metalcore", "metalcoregenre", "deathcore", "mathcore", "electronicore", "металкор", "дэткор")
    put((_g("IDM"), _g("Электроника")),
        "idm", "idmgenre", "glitch", "glitch hop", "glitch pop", "wonky", "braindance", "complextro")
    put((_g("Нейрофанк"), _g("Драм-н-бэйс")), "neurofunk", "neurohop", "techstep", "нейрофанк")
    put((_g("Джангл"), _g("Драм-н-бэйс")),
        "jungle", "melodic jungle", "ragga jungle", "atmospheric jungle", "footwork", "footwork jungle", "juke", "джангл", "футворк")
    put((_g("Ликвид-фанк"), _g("Драм-н-бэйс")), "liquid funk", "liquid dnb", "liquid drum and bass", "ликвид-фанк")
    put((_g("Гэридж"), _g("Хаус")), "uk garage", "ukgaragegenre", "2-step", "speed garage", "bassline", "гэридж")
    put((_g("Гэридж"), _g("Дабстеп"), _g("Электроника")), "future garage", "фьюче-гэридж")
    put((_g("Хэппи-хардкор"), _g("Хардстайл")),
        "happy hardcore", "uk hardcore", "gabber", "speedcore", "frenchcore", "uptempo", "makina", "хэппи-хардкор", "габбер", "спидкор")
    put((_g("J-Core"), _g("Электроника"), _c("Азиатская")),
        "j-core", "jcore", "denpa", "doujin", "doujin music", "touhou", "джей-кор")
    put((_g("Диджикор"), _g("Гиперпоп")), "digicore", "glitchcore", "dariacore", "hyperflip", "диджикор", "глитчкор")
    put((_g("Сигилкор"), _g("Гиперпоп"), _g("Трэп")),
        "sigilkore", "sigilcore", "hexd", "krushclub", "odecore", "сигилкор", "крашклаб")
    put((_g("Архивкор"), _g("Диджикор"), _g("Гиперпоп")), "archivecore", "angelcore", "архивкор", "ангелкор")
    put((_g("Хардвейв"), _g("Электроника"), _g("Транс")), "hardwave", "wave", "wave phonk", "хардвейв")
    put((_g("Дрифт-фонк"), _g("Фонк")), "drift phonk", "brazilian phonk", "house phonk", "cowbell phonk", "дрифт-фонк")
    put((_g("Мемфис-рэп"), _g("Хип-хоп"), _g("Фонк")), "memphis rap", "memphis hip hop", "мемфис-рэп")
    put((_g("Мемфис-рэп"), _g("Гангста-рэп")), "horrorcore", "хорроркор")
    put((_g("Рейдж-рэп"), _g("Трэп"), _g("Хип-хоп")),
        "rage rap", "rage trap", "plugg", "pluggnb", "jerk", "jerk rap", "scam rap", "detroit trap", "hoodtrap", "рейдж-рэп", "плагг")
    put((_g("Мат-рок"), _g("Рок"), _g("Инди")), "math rock", "math-rock", "мат-рок")
    put((_g("Мидвест-эмо"), _g("Эмо"), _m("Грустное")), "midwest emo", "мидвест-эмо")
    put((_g("Блэкгейз"), _g("Шугейз"), _g("Метал")), "blackgaze", "post-black metal", "doomgaze", "блэкгейз")
    put((_g("Кьют-рок"), _g("Поп"), _g("Рок")), "cute rock", "кьют-рок")
    put((_g("EBM"), _g("Индастриал"), _g("Электроника")),
        "ebm", "electronic body music", "aggrotech", "dark electro", "electro-industrial", "digital hardcore", "new beat")
    put((_g("Нью-рейв"), _g("Электроника"), _m("Танцевальное")),
        "new rave", "french touch", "french electro", "bloghouse", "electroclash", "нью-рейв", "электроклэш")

    return raw_entries


STATIC_MAP: dict[str, tuple[TagTarget, ...]] = _build_static_map()


@dataclass(frozen=True)
class Resolution:
    """Result of passing a raw tag string through the taxonomy."""

    targets: tuple[TagTarget, ...]
    unknowns: tuple[tuple[str, str], ...]  # (normalized_key, sample)


def _resolve_piece(piece: str, db_aliases: dict[str, tuple[TagTarget, ...]] | None) -> tuple[tuple[TagTarget, ...] | None, str]:
    cleaned = _EDGE_JUNK.sub("", piece).strip()
    if is_junk(cleaned):
        return (), ""
    key = _key(cleaned)
    if key in STATIC_MAP:
        return STATIC_MAP[key], key
    if db_aliases is not None and key in db_aliases:
        return db_aliases[key], key
    return None, key


def resolve(raw: str, db_aliases: dict[str, tuple[TagTarget, ...]] | None = None) -> Resolution:
    """Map one raw tag string to canonical `(group, name)` targets and any unresolved tokens.

    First checks the entire normalized string (preserving compound labels like `Rap/Hip Hop` or `Films/Games`).
    If unresolved and composite (`/` `;` `,` `|`), splits into pieces and resolves each piece independently.
    """
    normalized = normalize_raw(raw)
    if is_junk(normalized):
        return Resolution(targets=(), unknowns=())

    whole, whole_key = _resolve_piece(normalized, db_aliases)
    if whole is not None:
        return Resolution(targets=whole, unknowns=())

    parts = [p.strip() for p in _SPLIT_RE.split(normalized) if p.strip()]
    if len(parts) <= 1:
        sample = _EDGE_JUNK.sub("", normalized).strip()[:128]
        return Resolution(targets=(), unknowns=((whole_key, sample),) if whole_key else ())

    found: list[TagTarget] = []
    seen_targets: set[TagTarget] = set()
    unknowns: list[tuple[str, str]] = []
    seen_unknowns: set[str] = set()
    for part in parts:
        res, key = _resolve_piece(part, db_aliases)
        if res is None:
            if key and key not in seen_unknowns:
                seen_unknowns.add(key)
                unknowns.append((key, _EDGE_JUNK.sub("", part).strip()[:128]))
        else:
            for target in res:
                if target not in seen_targets:
                    seen_targets.add(target)
                    found.append(target)
    return Resolution(targets=tuple(found), unknowns=tuple(unknowns))


def resolve_static(raw: str) -> tuple[TagTarget, ...]:
    """Resolve using only the built-in curated dictionary (no DB aliases)."""
    return resolve(raw, None).targets


def is_known_tag(raw: str) -> bool:
    """True when `raw` maps to at least one canonical genre, context, or mood via static rules."""
    return bool(resolve_static(raw))


def is_trusted_mb_tag(raw: str, *, is_genre: bool, count: int) -> bool:
    """Quality gate for MusicBrainz / ListenBrainz folksonomy and genre tags."""
    if count < 0:
        return False
    cleaned = _EDGE_JUNK.sub("", normalize_raw(raw)).strip()
    if is_junk(cleaned):
        return False
    if _DECADE_RE.fullmatch(cleaned) or _key(cleaned) in _MB_FOLKSONOMY_NOISE:
        return False
    if is_known_tag(cleaned):
        return is_genre or count >= 1
    return is_genre or count >= 2


def is_canonical(group: str, name: str) -> bool:
    """True when `(group, name)` is a valid canonical tag in the curated taxonomy."""
    return canonical_name(group, name) is not None


def prompt_vocabulary() -> str:
    """Compact human-readable summary of the canonical vocabulary for the nightly AI prompt."""
    return (
        f"genre: {', '.join(CANONICAL_GENRES)}\n"
        f"context: {', '.join(CANONICAL_CONTEXTS)}\n"
        f"mood: {', '.join(CANONICAL_MOODS)}"
    )
