"""The words censorship hides in lyrics: what a mask («f**k», «с*ка», «mother****er») can stand for.

A site censors a fixed set of words — swearing, slurs, drugs — so what fits a mask letter for letter among them is
what it hides. Where one word alone fits, it is that word (`only_fit`): no other source and no AI is needed. Where
several do («пиз**»: пизда, пизде, пизду; «s**t»: shit, slut), the line decides, and the AI reads it (`fits_of` are
its choices). A word a source puts in a bare «****» is believed when it is one of them (`known`): a bare mask says
nothing of the word, but it says the word was censored.
"""

from __future__ import annotations

import re
from functools import lru_cache

from app.tidy import rules

_EN = """
fuck fucks fucked fucker fuckers fuckin fucking fuckboy fuckboys fucka fuckas
motherfucker motherfuckers motherfuckin motherfucking mothafucka mothafuckas mothafuckin muthafucka muthafuckas
muhfucka muhfuckas muhfucker muhfuckers muhfuckin
shit shits shitty shittin shitting bullshit
bitch bitches bitchin bitchy
damn goddamn dammit
dick dicks pussy pussies ass asses asshole assholes cock cocks cunt cunts
nigga niggas nigger niggers
whore whores hoe hoes slut sluts bastard bastards fag fags faggot faggots
pissed
cocaine coke drugs molly xanax xans percs percocet percocets codeine
"""

_RU = """
бля блять блядь бляди блядей блядина блядство
сука суки суке суку сукой сучка сучки сучку сучара сучий
хуй хуя хую хуем хуи хуёв хуев хуйня хуйню хуйни хуёво хуево хуёвый хуевый нахуй нахуя похуй нихуя
охуеть охуел охуела охуели охуенно охуенный ахуеть
пизда пизды пизде пизду пиздой пиздец пиздеца пиздецом пиздато пиздёж пиздеж распиздяй спиздил пиздить
ебать ебал ебала ебали ебло ебан ебаный ебаная ебаное ебаные ебанный ебучий ебу ебёт ебет ебут ебись
заебал заебала заебла заебали заебись выебал выебала выебали наебал наебала отъебись уебок уёбок уебан
долбоеб долбоёб долбаеб
мудак мудаки мудака мудила пидор пидоры пидора пидорас пидорасы гандон гондон
шлюха шлюхи шлюху шлюх шлюхой шлюхам
жопа жопы жопу жопой говно говна дерьмо дерьма дерьме
нигга нигги ниггер
секс секса сексом
"""

WORDS: frozenset[str] = frozenset((_EN + _RU).split())


_FOLDED = frozenset(w.replace("ё", "е") for w in WORDS)

# Morphological stemmer fallback for Russian/English profanity inflections not enumerated verbatim above.
_STEM_RE = re.compile(
    r"^(?:"
    r"fuck\w*|moth[ea]rfuck\w*|shit\w*|bullshit\w*|bitch\w*|nigg\w*|asshol\w*|cunt\w*|slut\w*|whor\w*"
    r"|пизд\w*|хуй\w*|хуе\w*|наху\w*|поху\w*|ниху\w*|охуе\w*|ахуе\w*"
    r"|еба\w*|ебл\w*|ебу\w*|еби\w*|заеб\w*|выеб\w*|наеб\w*|отъеб\w*|уеб\w*|долбоеб\w*|долбаеб\w*"
    r"|бляд\w*|блят\w*|сучк\w*|сучар\w*|муда\w*|мудил\w*|пидор\w*|гандон\w*|гондон\w*|шлюх\w*"
    r")$"
)


def known(word: str) -> bool:
    """One of the words censorship hides («nigga's» and Russian/English inflections too)."""
    w = re.sub(r"['’]s$", "", word.casefold()).replace("ё", "е")
    return w in _FOLDED or bool(_STEM_RE.match(w))


def all_words() -> frozenset[str]:
    """Normalized set of watched profanity words (RU + EN) for vocal audio censor-cut detection."""
    return _FOLDED


@lru_cache(maxsize=4096)
def fits_of(mask: str) -> tuple[str, ...]:
    """The censored words that fit the mask letter for letter; a word written with «ё» and with «е» is one."""
    got: dict[str, str] = {}
    for w in sorted(WORDS):
        if rules.fits(mask, w) == "strict":
            key = w.replace("ё", "е")
            got[key] = w if "ё" in w else got.get(key, w)
    return tuple(sorted(got.values()))


def only_fit(mask: str) -> str | None:
    """The one censored word the mask can be, where it shows letters and no other fits."""
    if not any(c.isalpha() for c in mask) or rules.is_marker(mask):
        return None
    got = fits_of(mask)
    return got[0] if len(got) == 1 else None
