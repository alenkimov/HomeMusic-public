"""What «Наведение порядка» finds by rule, without the AI: pure functions of names and texts."""

from __future__ import annotations

import re
from dataclasses import dataclass
from difflib import SequenceMatcher

from app.library.credits import split_artists
from app.matching.normalize import _clean, _prep, has_cyrillic, normalize_title, split_version, to_latin, version_kind

# ---------------------------------------------------------------- names


# the words of a video's or a site's note on a song's name: «(Official Music Video)», «[Lyrics]», «(Премьера клипа
# 2023)». A bracket is dropped only when it is nothing but these — «(Live Video)» says «Live», and is the name's
_JUNK_WORDS = {
    "official", "officiel", "oficial", "offical", "music", "musik", "lyric", "lyrics", "lyrical", "video", "videoclip",
    "clip", "audio", "visualizer", "visualiser", "visualization", "hd", "hq", "4k", "1080p", "720p", "mv", "m/v",
    "full", "song", "new", "with", "w/", "and", "&", "color", "coded",
    "клип", "клипа", "видео", "видеоклип", "аудио", "премьера", "премьеры", "текст", "текстом", "песни", "песня",
    "трека", "трек", "официальный", "официальное", "официальная", "новинка", "с", "и", "lyricvideo",
}
# a bracket that says one of these is a note even alone; the others need one of these beside them («(Full Song)»,
# «(New)» alone may be the name's)
_JUNK_CORE = {
    "video", "videoclip", "clip", "audio", "visualizer", "visualiser", "visualization", "lyric", "lyrics", "lyrical",
    "lyricvideo", "mv", "m/v", "клип", "клипа", "видео", "видеоклип", "аудио", "премьера", "премьеры", "текст",
    "текстом", "hd", "hq", "4k", "1080p", "720p", "official", "officiel", "oficial", "offical",
}
_YEAR = re.compile(r"^(?:19|20)\d\d$")
_GROUP = re.compile(r"\s*[\(\[\{【]([^\(\)\[\]\{\}【】]*)[\)\]\}】]")
_TAIL = re.compile(r"\s+(?:[-–—|/]|::)\s+([^-–—|/]+)$")
_NUMBER = re.compile(r"^(\d{1,2})\s*[.\-–]\s+(?=\S)")
_ARTIST_SEP = re.compile(r"\s+[-–—]\s+")
_GENERIC_STUBS = frozenset({
    "ep", "lp", "best of", "the best", "the best of", "greatest hits", "hits", "collection", "anthology",
    "singles", "complete", "live", "unplugged", "demo", "demos", "remixes", "acoustic", "instrumental",
    "soundtrack", "ost", "deluxe", "bonus", "bonus tracks", "rarities", "b sides", "bsides", "essential",
    "essentials", "platinum", "gold", "ultimate", "classics", "favorites", "favourites", "selected",
    "сборник", "лучшее", "лучшие песни", "лучшие хиты", "избранное", "хиты", "альбом", "сингл", "синглы", "концерт",
})
_GENERIC_VOL_RE = re.compile(r"^(?:vol(?:ume)?|part|pt|disc|cd|часть|диск)\s*\d+$", re.I)


def _is_generic_stub(text: str) -> bool:
    """True when stripping `"Artist - "` would leave only a generic release stub like `"EP"` or `"Best Of"`."""
    cleaned = _clean(_prep(text))
    return not cleaned or cleaned in _GENERIC_STUBS or bool(_GENERIC_VOL_RE.match(cleaned))


def _words(text: str) -> list[str]:
    return [w for w in re.split(r"[\s,.:;!_\-–—]+", text.casefold()) if w]


def is_note(text: str) -> bool:
    """A bracket (or what follows a dash) that is a video's or a site's note, not a part of the name."""
    words = _words(text)
    if not words or not any(w in _JUNK_CORE for w in words):
        return False
    return all(w in _JUNK_WORDS or _YEAR.match(w) for w in words)


def _key(text: str) -> str:
    return to_latin(_clean(_prep(text)))


@dataclass(frozen=True)
class Cleaned:
    title: str
    why: str


def clean_title(title: str | None, artist: str | None = None, track_no: int | None = None) -> Cleaned | None:
    """The name without what is not the name: the notes of a video («(Official Video)», «| Lyrics»), the artist in
    front of it («Jin - Kagerou Days» of Jin), the number of the track («03. Name» of the third). None: it is clean.
    What tells a version («(Live)», «(Remix)») and the guests are the name's own and stay."""
    raw = " ".join((title or "").split())
    name, why = raw, []
    cut = _GROUP.sub(lambda m: "" if is_note(m.group(1)) else m.group(0), name)
    if cut != name:
        name, why = " ".join(cut.split()), [*why, "приписка видео"]
    while (m := _TAIL.search(name)) and is_note(m.group(1)):
        name, why = name[: m.start()].rstrip(), [*why, "приписка видео"]
    if artist and (m_sep := _ARTIST_SEP.search(name)):
        head = name[: m_sep.start()].strip()
        rest = name[m_sep.end() :]
        if head and rest and not _is_generic_stub(rest):
            head_cf = head.casefold()
            head_key: str | None = None
            for who in dict.fromkeys([artist, *split_artists(artist)]):
                who_s = who.strip()
                if not who_s:
                    continue
                if head_cf == who_s.casefold():
                    name, why = rest, [*why, "имя исполнителя в названии"]
                    break
                if head_key is None:
                    head_key = _key(head)
                if head_key and head_key == _key(who_s):
                    name, why = rest, [*why, "имя исполнителя в названии"]
                    break
    if track_no and (m := _NUMBER.match(name)) and int(m.group(1)) == track_no:
        name, why = name[m.end():], [*why, "номер трека в названии"]
    # what a cut leaves dangling: a separator between spaces at an edge («Song -», «| Song»); a dash that is a
    # part of the name stays («-THE BEST OF 八王子P-»)
    name = re.sub(r"^\s*[-–—|]+\s+|(?:\s+[-–—|]+)+\s*$", "", name).strip()
    if not why or not name or name == raw:
        return None
    return Cleaned(name, ", ".join(dict.fromkeys(why)).capitalize())


def needs_cyrillic(name: str | None) -> bool:
    """A name the AI may be asked about: in Latin letters only, and with a word in it."""
    text = (name or "").strip()
    return bool(re.search(r"[A-Za-z]{2}", text)) and not has_cyrillic(text)


# ---------------------------------------------------------------- versions


def _pretty(version: str) -> str:
    """«sped up» → «Sped Up»; a Russian word keeps its case but the first letter."""
    if has_cyrillic(version):
        return version[:1].upper() + version[1:]
    return " ".join(w if w.isupper() else w[:1].upper() + w[1:] for w in version.split())


@dataclass(frozen=True)
class Version:
    base: str  # the song's name without what tells the version
    label: str  # what the version is, in a word («Sped Up»)


def version_of(title: str | None) -> Version | None:
    """What a name says of the recording: «Trampoline (Sped Up)» is the version «Sped Up» of «Trampoline». Only what
    changes the recording counts (a remix, live, slowed, a remaster…), not «Deluxe» or «Album Version». None: the
    name says nothing of a version."""
    try:
        base, version = split_version(title or "")
    except (ValueError, TypeError):
        return None
    if not version or not base or not _tells(version):
        return None
    return Version(base, _as_written(title or "", version)[:64])


def _tells(version: str) -> bool:
    return bool(version_kind(version) or re.search(r"remaster|ремастер", version, re.I))


def _as_written(title: str, version: str) -> str:
    """The words of the version as the name writes them («Slowed + Reverb»), not as they are compared."""
    parts = [m.group(1).strip() for m in _GROUP.finditer(title)]
    if (m := re.search(r"\s+[-–—]\s+([^-–—]+)$", title)) is not None:
        parts.append(m.group(1).strip())
    written = " ".join(p for p in parts if p and _tells(p)) or version.strip()
    return _pretty(written) if written == written.lower() else written


def song_key(title: str | None) -> str:
    """The name a song is told by, without the guests, what tells its version or edition, and the letters' case
    and alphabet: «Trampoline (Sped Up)», «Trampoline (Deluxe)» and «trampoline» have one."""
    return normalize_title(title).latin


# ---------------------------------------------------------------- lyrics


# a line that is surely not sung: an address, a site's own lines around a text
_STRONG = re.compile(
    r"https?://|www\.|\bt\.me/|\b(?:vk\.com|vk\.cc|youtu\.be|youtube\.com|instagram\.com|tiktok\.com|boosty\.to|patreon\.com|genius\.com)\b"
    r"|\b[\w-]{2,}\.(?:com|ru|net|org|me|io|su|рф|fm|to|cc)(?:/\S*)?(?=\s|$)"
    r"|^\s*\d+\s*contributors?\b|\bembed\s*$|^\s*you might also like\s*$|\bget tickets\b|^\s*see .{2,40} live\s*$"
    r"|lyrics (?:provided|powered|licensed) by|^\s*(?:paroles|текст песни|перевод песни|lyrics)\b.{0,80}$"
    r"|musixmatch|lyricfind|^\s*translations?\s*$",
    re.I,
)
# a line that may not be the song: a call to subscribe, a channel, an advert — but «подпиши мне» may be sung, so
# the AI says which
_WEAK = re.compile(
    r"подпис|subscribe|\bлайк|\blike and\b|репост|донат|donat|\bpatreon\b|\bboosty\b|instagram|инстаграм|\bvk\b|вконтакт"
    r"|telegram|телеграм|\byoutube\b|ютуб|tiktok|тикток|\bканал|\bchannel\b|спонсор|реклам|промокод|promo ?code|sponsor"
    r"|скача|download|бесплатн|free download|@\w{3,}",
    re.I,
)


# a line of credits: who wrote, sang, arranged it — «Vocals: nachi», «Arranged by: Shibayan», «作曲：…», «Слова: …»
_ROLE = (r"lyrics?|words|music|vocals?|vo|composed|composer|composition|arranged|arrangement|arranger|arr|written|writer"
         r"|writers|songwriters?|produced|producers?|production|mix(?:ed)?|mixing|mastered|mastering|recorded|recording"
         r"|engineer(?:ed)?|guitars?|bass|drums|piano|keyboards?|synth(?:esizer)?s?|strings|programming"
         r"|illust(?:ration)?|art(?:work)?|movie|video|mv|animation|original|tuning|lyricist|translat(?:ion|ed)"
         r"|作詞|作曲|編曲|歌|唄|ボーカル|イラスト|動画|調声|слова|музыка|вокал|аранжировка|сведение|мастеринг|продюсер|бит")
_CREDIT = re.compile(rf"^\s*(?:{_ROLE})(?:\s*(?:,|&|/|and|и)\s*(?:{_ROLE}))*(?:\s+by)?\s*[:：]\s*\S.{{0,60}}$", re.I)


@dataclass(frozen=True)
class Junk:
    index: int
    text: str
    sure: bool


def lyric_junk(lines: list[str]) -> list[Junk]:
    """The lines of a text that are an address or a site's own line, or the credits before or after the song
    (`sure`); or may be a call to subscribe or an advert (not `sure`: the AI is asked)."""
    out: list[Junk] = []
    credits = _credit_block(lines, range(len(lines))) | _credit_block(lines, range(len(lines) - 1, -1, -1))
    for i, line in enumerate(lines):
        text = line.strip()
        if not text:
            continue
        if i in credits or _STRONG.search(text):
            out.append(Junk(i, text, True))
        elif _WEAK.search(text):
            out.append(Junk(i, text, False))
    return out


def _credit_block(lines: list[str], order: range) -> set[int]:
    """The credit lines the text opens (or closes) with: those before its first (after its last) line of the song.
    A line like that amid the song may be sung, and is not taken."""
    out: set[int] = set()
    for i in order:
        text = lines[i].strip()
        if not text or _STRONG.search(text):
            continue
        if not _CREDIT.match(text):
            break
        val = re.split(r"[:：]", text, maxsplit=1)[1].strip()
        if len(val.split()) > 6 or val.endswith(("?", "!")):
            break
        out.add(i)
    return out


# ---------------------------------------------------------------- censored words in lyrics

# a word with letters hidden: «б***», «х*й», «***», «f**k»
_STARS = "*✱"
# a word bleeped out altogether: «[цензура]», «(censored)», «пи-и-и», «*beep*» — in brackets or stars: a bare «beep»
# is a word of the song («a beep from Kim», «beep me on a payday»)
_BLEEP = r"(?:цензура|censored|бип|beep|bleep)"
_MARKER = re.compile(rf"^(?:\[{_BLEEP}\]|\({_BLEEP}\)|\*+{_BLEEP}\*+|пи+(?:-и+)+)$", re.I)
_EDGE = "\"'«»„“”.,!?:;…()[]—–"


def _tokens(line: str) -> list[str]:
    return line.split()


def _core(token: str) -> tuple[str, str, str]:
    """A token as (what is before the word, the word, what is after): «"б***,» → ('"', 'б***', ',')."""
    inner = token.strip(_EDGE.replace("[", "").replace("]", "").replace("(", "").replace(")", ""))
    if inner and _MARKER.match(inner):  # «(beep),»: the bleep with its brackets, the comma after it
        start = token.index(inner)
        return token[:start], inner, token[start + len(inner):]
    start, end = 0, len(token)
    while start < end and token[start] in _EDGE:
        start += 1
    while end > start and token[end - 1] in _EDGE:
        end -= 1
    return token[:start], token[start:end], token[end:]


def is_marker(word: str) -> bool:
    """A bleep in a word's place: «[цензура]», «(beep)»."""
    return bool(_MARKER.match(word))


def is_mask(word: str) -> bool:
    """A word with hidden letters («б***ь», «f**k», «***»), or a bleep in its place. Not a star used otherwise: an
    action between stars («*sigh*»), a name («DECO*27»), a separator in Japanese («くって*ねて»)."""
    if _MARKER.match(word):
        return True
    if not any(c in _STARS for c in word) or re.fullmatch(rf"[{_STARS}]+[^\W\d_]+[{_STARS}]+", word):
        return False
    rest = re.sub(rf"[{_STARS}'’-]", "", word)
    if not rest:
        return len(word) >= 2
    return bool(re.fullmatch(r"[A-Za-zА-Яа-яЁё]+", rest))


def masks(line: str) -> list[str]:
    """The censored words of a line, in their order."""
    return [w for t in _tokens(line) if (w := _core(t)[1]) and is_mask(w)]


_VALID_UNMASK_WORD_RE = re.compile(
    r"^[^\W\d_]{2,}(?:['’-][^\W\d_]+)*['’]?$",
    re.UNICODE,
)


def fits(mask: str, word: str) -> str | None:
    """Whether a word can be what the mask hides: "strict" — the letters shown are in their places and every star
    is one letter; "loose" — a star run stands for any number of letters (or a bleep for any word); None — no."""
    if not word or any(c in _STARS for c in word) or not _VALID_UNMASK_WORD_RE.match(word):
        return None
    if _MARKER.match(mask):
        return "loose"
    if mask.count("*") == len(mask) or set(mask) <= set(_STARS):
        return "strict" if len(word) == len(mask) else "loose"

    def pattern(strict: bool) -> str:
        out, i = "", 0
        while i < len(mask):
            if mask[i] in _STARS:
                j = i
                while j < len(mask) and mask[j] in _STARS:
                    j += 1
                out += rf"[^\W\d_]{{{j - i}}}" if strict else r"[^\W\d_]+"
                i = j
            else:
                out += re.escape(mask[i].casefold())
                i += 1
        return out

    w = word.casefold()
    if re.fullmatch(pattern(True), w):
        return "strict"
    if re.fullmatch(pattern(False), w):
        return "loose"
    return None


def _same(a: str, b: str) -> bool:
    return _key(_core(a)[1]) == _key(_core(b)[1])


@dataclass(frozen=True)
class Unmasked:
    words: tuple[str, ...]  # what each mask of the line hides, in order
    strict: bool  # every word fits its mask letter for letter


def unmask(line: str, others: list[str]) -> Unmasked | None:
    """The words a censored line hides, read off the same line of another text: one with as many words, the same
    words where the line shows them, and where it hides one a word that fits the mask."""
    mine = _tokens(line)
    for other in others:
        theirs = _tokens(other)
        if len(theirs) != len(mine) or other.strip() == line.strip():
            continue
        words: list[str] = []
        strict = True
        for a, b in zip(mine, theirs, strict=True):
            m = _core(a)[1]
            if m and is_mask(m):
                fit = fits(m, _core(b)[1])
                if fit is None:
                    break
                strict = strict and fit == "strict"
                words.append(_core(b)[1])
            elif not _same(a, b):
                break
        else:
            if words:
                return Unmasked(tuple(words), strict)
    return None


_SECTION_HEADER = re.compile(r"^\[[^\]]+\]$")


def _line_align_key(line: str) -> str:
    return " ".join(_key(_core(t)[1]) or _core(t)[1].casefold() for t in _tokens(line))


def _content_lines(lines: list[str]) -> list[tuple[int, str, str]]:
    out: list[tuple[int, str, str]] = []
    for idx, line in enumerate(lines):
        stripped = line.strip()
        if not stripped or (_SECTION_HEADER.match(stripped) and not is_marker(stripped)):
            continue
        out.append((idx, line, _line_align_key(line)))
    return out


def unmask_aligned(lines: list[str], theirs: list[str], indices: set[int]) -> dict[int, Unmasked]:
    """Match masked lines in `lines` against `theirs` by sequence position, never stealing words from unrelated
    chorus lines or overriding positions where `theirs` already agrees with `lines[i]`."""
    if not indices:
        return {}
    mine = _content_lines(lines)
    other = _content_lines(theirs)
    if not mine or not other:
        return {}
    matched: dict[int, Unmasked] = {}
    sm = SequenceMatcher(None, [k for _, _, k in mine], [k for _, _, k in other], autojunk=False)
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag != "replace":
            continue
        if i2 - i1 == j2 - j1:
            for off in range(i2 - i1):
                orig_i, line, _ = mine[i1 + off]
                if orig_i in indices and (got := unmask(line, [other[j1 + off][1]])):
                    matched[orig_i] = got
        else:
            block = [other[q][1] for q in range(j1, j2)]
            for p in range(i1, i2):
                orig_i, line, _ = mine[p]
                if orig_i in indices and (got := unmask(line, block)):
                    matched[orig_i] = got
    return matched


def mask_replacements(line: str, words: list[str] | tuple[str, ...]) -> list[tuple[int, int, str]]:
    """Character spans `(start, end, replacement)` for every mask in `line` replaced by `words` in order;
    preserves surrounding punctuation and matches leading capitalization."""
    left = list(words)
    out: list[tuple[int, int, str]] = []
    for match in re.finditer(r"\S+", line):
        token = match.group(0)
        before, word, _ = _core(token)
        if word and is_mask(word) and left:
            new = left.pop(0)
            if word[:1] in "([" and is_marker(word):  # «(beep)» → «(what)»: the brackets were the line's
                new = word[0] + new + word[-1]
            elif word[:1].isupper() and new[:1].islower():
                new = new[:1].upper() + new[1:]
            start = match.start() + len(before)
            out.append((start, start + len(word), new))
    return out


def put_words(line: str, words: list[str] | tuple[str, ...]) -> str:
    """The line with its masks replaced by the words, in order; the punctuation around a mask stays, and a word
    starts with a capital where the mask did."""
    reps = mask_replacements(line, words)
    if not reps:
        return line
    out: list[str] = []
    cur = 0
    for start, end, new in reps:
        if start > cur:
            out.append(line[cur:start])
        out.append(new)
        cur = end
    if cur < len(line):
        out.append(line[cur:])
    return "".join(out)
