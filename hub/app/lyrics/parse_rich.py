"""Rich lyrics format parsers: TTML (Apple Music / lrc.red), Spicy Lyrics JSON, Spotify color-lyrics,
Kugou KRC, and Musixmatch RichSync.

All parsers return the unified Hub line shape:
    {
        "t": int,                  # start time in ms
        "text": str,               # lead vocal text
        "end"?: int,               # end time in ms
        "words"?: [{"t": int, "text": str, "end"?: int, "part"?: bool}],
        "opposite"?: bool,         # True for duet partner (right-aligned)
        "bg"?: [{"t": int, "text": str, "end"?: int, "words"?: [...]}],
    }
"""

from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET

Line = dict[str, object]
Word = dict[str, object]

_KRC_LINE_RE = re.compile(r"^\[(\d+),(\d+)\](.*)$")
_KRC_WORD_RE = re.compile(r"<(\d+),(\d+),\d+>([^<]*)")
_TTML_TIME_RE = re.compile(r"^(?:(\d+):)?(?:(\d+):)?(\d+(?:\.\d+)?)(s|ms)?$")
_MULTI_SPACE_RE = re.compile(r"\s+")
# Common credit lines at the very start of Asian karaoke sources (Kugou, QQ Music, NetEase)
_KARA_CREDIT_RE = re.compile(
    r"^\s*(作词|作詞|作曲|编曲|編曲|制作人|混音|母带|词|曲|"
    r"lyrics? by|composed by|arranged by|produced by|written by)\s*[:：]",
    re.I,
)


def _strip_ns(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _attr(elem: ET.Element, local: str) -> str | None:
    if local in elem.attrib:
        return elem.attrib[local]
    suffix = f"}}{local}"
    for k, v in elem.attrib.items():
        if k.endswith(suffix):
            return v
    return None


def parse_ttml_time(raw: str | None) -> int | None:
    """Parse TTML timestamp (`3.432`, `1:57.836`, `00:01:57.836`, `4200ms`) into milliseconds."""
    if not raw:
        return None
    s = raw.strip()
    m = _TTML_TIME_RE.match(s)
    if not m:
        return None
    g1, g2, g3, unit = m.groups()
    if unit == "ms":
        return round(float(g3))
    sec = float(g3)
    if g1 is not None and g2 is not None:
        total = int(g1) * 3600 + int(g2) * 60 + sec
    elif g1 is not None:
        total = int(g1) * 60 + sec
    else:
        total = sec
    return round(total * 1000)


def _group_agents(root: ET.Element) -> set[str]:
    groups: set[str] = set()
    for el in root.iter():
        if _strip_ns(el.tag) != "agent":
            continue
        if (_attr(el, "type") or "").strip().lower() != "group":
            continue
        aid = (_attr(el, "id") or "").strip().lower()
        if aid:
            groups.add(aid)
    return groups


def _is_opposite_agent(agent_id: str | None, group_agents: set[str] | None = None) -> bool:
    if not agent_id:
        return False
    a = agent_id.strip().lower()
    if (group_agents and a in group_agents) or a in ("v1000", "group", "all", "both"):
        return False
    if a in ("v2", "v2000", "v4", "v6"):
        return True
    if a.startswith("v") and a[1:].isdigit():
        num = int(a[1:])
        if num >= 1000:
            return False
        return num >= 2 and num % 2 == 0
    return False


def _normalize_opposite(lines: list[Line]) -> list[Line]:
    """If every line was tagged opposite (e.g. a solo track mistakenly marked `v2`), keep them all left-aligned."""
    if lines and all(ln.get("opposite") for ln in lines):
        for ln in lines:
            ln.pop("opposite", None)
    return lines


def _finalize_words(raw_words: list[tuple[int, int | None, str, bool]]) -> tuple[list[Word], str]:
    """Convert `(t, end, text, has_space_after)` tuples into clean `Word` dicts and joined line text."""
    words: list[Word] = []
    parts: list[str] = []
    for idx, (t, end, txt, space_after) in enumerate(raw_words):
        clean = txt.strip()
        if not clean:
            continue
        is_last = idx == len(raw_words) - 1
        part = (not space_after) and (not is_last)
        w: Word = {"t": t, "text": clean}
        if end is not None and end > t:
            w["end"] = end
        if part:
            w["part"] = True
        words.append(w)
        parts.append(clean + ("" if part or is_last else " "))
    text = _MULTI_SPACE_RE.sub(" ", "".join(parts)).strip()
    return words, text


def _build_bg_entry(
    bg_raw: list[tuple[int, int | None, str, bool]],
    *,
    explicit_end: int | None = None,
) -> Line | None:
    if not bg_raw:
        return None
    bg_words, bg_text = _finalize_words(bg_raw)
    if not bg_text:
        return None
    start = bg_words[0]["t"]
    bg_entry: Line = {"t": start, "text": bg_text}
    bg_ends = [e for w in bg_words if isinstance(e := w.get("end"), int)]
    if explicit_end is not None and isinstance(start, int) and explicit_end > start:
        bg_ends.append(explicit_end)
    if bg_ends:
        bg_entry["end"] = max(bg_ends)
    if len(bg_words) > 1 or any(w.get("end") for w in bg_words):
        bg_entry["words"] = bg_words
    return bg_entry


def _is_punct_only(text: str) -> bool:
    return bool(text) and not any(ch.isalnum() for ch in text)


def _text_without_roles(elem: ET.Element, skip_roles: set[str]) -> str:
    parts: list[str] = []
    if elem.text:
        parts.append(elem.text)
    for sub in elem:
        sub_role = (_attr(sub, "role") or "").strip().lower()
        if _strip_ns(sub.tag) != "span" or sub_role not in skip_roles:
            parts.append(_text_without_roles(sub, skip_roles))
        if sub.tail:
            parts.append(sub.tail)
    return "".join(parts)


def _extract_mixed_spans(
    elem: ET.Element,
    *,
    parent_begin: int | None,
    parent_end: int | None,
    skip_roles: set[str],
) -> list[tuple[int, int | None, str, bool]]:
    """Extract timed `<span>` children while preserving word-bearing direct text (`elem.text`, `child.tail`)
    and attaching punctuation-only tails to the preceding timed word."""
    items: list[tuple[str, int | None, int | None, str, bool]] = []
    # ("span", begin, end, text, has_space_after) | ("text", None, None, text, has_space_after)
    if elem.text and elem.text.strip():
        items.append(("text", None, None, elem.text, elem.text.endswith((" ", "\t"))))

    has_timed_span = False
    for child in elem:
        if _strip_ns(child.tag) == "span":
            role = (_attr(child, "role") or "").strip().lower()
            if role not in skip_roles:
                st = parse_ttml_time(_attr(child, "begin"))
                en = parse_ttml_time(_attr(child, "end"))
                txt = _text_without_roles(child, skip_roles)
                if st is not None and txt.strip():
                    has_timed_span = True
                    has_space = (
                        bool(child.tail and child.tail[0].isspace())
                        or txt.endswith((" ", "\t"))
                    )
                    items.append(("span", st, en, txt, has_space))
                elif txt.strip():
                    items.append(("text", None, None, txt, txt.endswith((" ", "\t"))))
        if child.tail and child.tail.strip():
            items.append(("text", None, None, child.tail, child.tail.endswith((" ", "\t"))))

    if not has_timed_span:
        return []

    raw: list[tuple[int, int | None, str, bool]] = []
    leading_punct = ""
    for idx, (kind, st, en, txt, space_after) in enumerate(items):
        if kind == "span" and st is not None:
            merged_txt = f"{leading_punct}{txt.lstrip()}" if leading_punct else txt
            leading_punct = ""
            raw.append((st, en, merged_txt, space_after))
            continue
        stripped = txt.strip()
        if not stripped:
            continue
        if _is_punct_only(stripped):
            if raw:
                pt, pe, ptxt, _ = raw[-1]
                raw[-1] = (pt, pe, f"{ptxt.rstrip()}{stripped}", space_after)
            else:
                leading_punct = f"{leading_punct}{stripped}"
            continue
        prev_t = next((r[1] if r[1] is not None else r[0] for r in reversed(raw)), None)
        next_t = next((it[1] for it in items[idx + 1 :] if it[0] == "span" and it[1] is not None), None)
        est_start = prev_t if prev_t is not None else parent_begin
        if est_start is None:
            est_start = max(0, next_t - 350) if next_t is not None else 0
        est_end = next_t if (next_t is not None and next_t > est_start) else (
            parent_end if (parent_end is not None and parent_end > est_start) else None
        )
        raw.append((est_start, est_end, stripped, space_after))
    return raw


def _extract_ttml_spans(
    parent: ET.Element,
    *,
    parent_begin: int | None = None,
    parent_end: int | None = None,
) -> tuple[list[tuple[int, int | None, str, bool]], list[Line]]:
    """Extract timed lead spans (plus mixed direct text) and nested `<span ttm:role='x-bg'>` groups from `<p>`."""
    bg_groups: list[Line] = []
    lead_raw = _extract_mixed_spans(
        parent,
        parent_begin=parent_begin,
        parent_end=parent_end,
        skip_roles={"x-bg", "x-translation", "x-roman"},
    )
    for child in parent:
        if _strip_ns(child.tag) != "span":
            continue
        role = (_attr(child, "role") or "").strip().lower()
        if role != "x-bg":
            continue
        bg_begin = parse_ttml_time(_attr(child, "begin"))
        bg_end = parse_ttml_time(_attr(child, "end"))
        bg_raw = _extract_mixed_spans(
            child,
            parent_begin=bg_begin if bg_begin is not None else parent_begin,
            parent_end=bg_end if bg_end is not None else parent_end,
            skip_roles={"x-translation", "x-roman"},
        )
        if (bg_entry := _build_bg_entry(bg_raw, explicit_end=bg_end)) is not None:
            bg_groups.append(bg_entry)
        else:
            txt = _MULTI_SPACE_RE.sub(" ", "".join(child.itertext())).strip()
            if bg_begin is not None and txt:
                bg_entry_plain: Line = {"t": bg_begin, "text": txt}
                if bg_end is not None and bg_end > bg_begin:
                    bg_entry_plain["end"] = bg_end
                bg_groups.append(bg_entry_plain)

    return lead_raw, bg_groups


def parse_ttml(xml_text: str) -> list[Line]:
    """Parse Apple Music / lrc.red / Spicy Lyrics TTML into unified Hub lines with duets, syllables, and bg vocals."""
    if not (xml_text or "").strip():
        return []
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return []

    body = next((el for el in root.iter() if _strip_ns(el.tag) == "body"), None)
    if body is None:
        return []
    group_agents = _group_agents(root)
    body_agent = _attr(body, "agent")

    out: list[Line] = []
    divs = [el for el in body if _strip_ns(el.tag) == "div"]
    containers = divs if divs else [body]

    for container in containers:
        div_agent = _attr(container, "agent") or body_agent
        for p in container:
            if _strip_ns(p.tag) != "p":
                continue
            p_begin = parse_ttml_time(_attr(p, "begin"))
            p_end = parse_ttml_time(_attr(p, "end"))
            p_agent = _attr(p, "agent") or div_agent
            opposite = _is_opposite_agent(p_agent, group_agents)

            lead_raw, bg_groups = _extract_ttml_spans(p, parent_begin=p_begin, parent_end=p_end)
            if lead_raw:
                words, text = _finalize_words(lead_raw)
                t = p_begin if p_begin is not None else (words[0]["t"] if isinstance(words[0]["t"], int) else None)
                end_candidates = [e for e in (p_end, *(w.get("end") for w in words)) if isinstance(e, int)]
                end = max(end_candidates) if end_candidates else None
            else:
                # Line-synced TTML without word spans: collect only non-bg text
                chunks: list[str] = []
                if p.text:
                    chunks.append(p.text)
                for ch in p:
                    role = (_attr(ch, "role") or "").strip().lower()
                    if role not in ("x-bg", "x-translation", "x-roman"):
                        chunks.append("".join(ch.itertext()))
                    if ch.tail:
                        chunks.append(ch.tail)
                text = _MULTI_SPACE_RE.sub(" ", "".join(chunks)).strip()
                words = []
                t = p_begin
                end = p_end

            if t is None or not text:
                continue
            line: Line = {"t": t, "text": text}
            if end is not None and end > t:
                line["end"] = end
            if words and (len(words) > 1 or any(w.get("end") for w in words)):
                line["words"] = words
            if opposite:
                line["opposite"] = True
            if bg_groups:
                # Extend line end if background vocal runs past lead line
                bg_ends = [e if isinstance(e := g.get("end"), int) else g["t"] for g in bg_groups if isinstance(g["t"], int)]
                bg_max = max(bg_ends) if bg_ends else 0
                cur_end = line.get("end")
                if not isinstance(cur_end, int) or bg_max > cur_end:
                    line["end"] = bg_max
                line["bg"] = bg_groups
            out.append(line)

    out.sort(key=lambda x: x["t"] if isinstance(x["t"], int) else 0)
    return _normalize_opposite(out)


def _sec_or_ms(val: object) -> int | None:
    """Spicy Lyrics uses seconds (float) in its native format; normalize cleanly to ms."""
    if not isinstance(val, (int, float)):
        return None
    # Spicy Lyrics Syllable/Line StartTime is always in seconds (e.g., 12.345); values > 10_000 are already ms.
    return round(val) if val > 10_000 else round(val * 1000)


def _spicy_syllables(items: object) -> tuple[list[Word], str]:
    raw: list[tuple[int, int | None, str, bool]] = []
    if not isinstance(items, list):
        return [], ""
    for s in items:
        if not isinstance(s, dict):
            continue
        txt = str(s.get("Text") or s.get("text") or "")
        if not txt.strip():
            continue
        st = _sec_or_ms(s.get("StartTime") if "StartTime" in s else s.get("startTime"))
        en = _sec_or_ms(s.get("EndTime") if "EndTime" in s else s.get("endTime"))
        if st is None:
            continue
        is_part = bool(s.get("IsPartOfWord") if "IsPartOfWord" in s else s.get("isPartOfWord", False))
        raw.append((st, en, txt, not is_part))
    return _finalize_words(raw)


def parse_spicy(payload: object) -> tuple[list[Line] | None, str | None]:
    """Parse Spicy Lyrics API response (`Syllable`, `Line`, or `Static`) into `(lines, plain)`."""
    if not isinstance(payload, dict):
        return None, None
    kind = str(payload.get("Type") or payload.get("type") or "").strip().lower()
    content = payload.get("Content") or payload.get("content") or payload.get("Lines") or payload.get("lines")

    if kind == "static":
        if isinstance(content, list):
            plain_lines = [str(item.get("Text") or item.get("text") or "").strip()
                           for item in content if isinstance(item, dict)]
            plain = "\n".join(ln for ln in plain_lines if ln).strip()
            return None, plain or None
        if isinstance(content, str):
            return None, content.strip() or None
        return None, None

    if not isinstance(content, list):
        return None, None

    out: list[Line] = []
    for item in content:
        if not isinstance(item, dict):
            continue
        opposite = bool(item.get("OppositeAligned") or item.get("oppositeAligned"))

        if kind == "syllable" or "Lead" in item or "lead" in item:
            lead = item.get("Lead") or item.get("lead")
            if not isinstance(lead, dict):
                continue
            words, text = _spicy_syllables(lead.get("Syllables") or lead.get("syllables"))
            if not text:
                continue
            t = _sec_or_ms(lead.get("StartTime") if "StartTime" in lead else lead.get("startTime"))
            if t is None and words and isinstance(words[0]["t"], int):
                t = words[0]["t"]
            if t is None:
                continue
            end = _sec_or_ms(lead.get("EndTime") if "EndTime" in lead else lead.get("endTime"))
            line: Line = {"t": t, "text": text}
            if end is not None and end > t:
                line["end"] = end
            if words:
                line["words"] = words
            if opposite:
                line["opposite"] = True

            bgs_out: list[Line] = []
            raw_bgs = item.get("Background") or item.get("background")
            for bg in raw_bgs if isinstance(raw_bgs, list) else []:
                if not isinstance(bg, dict):
                    continue
                bg_words, bg_text = _spicy_syllables(bg.get("Syllables") or bg.get("syllables"))
                if not bg_text:
                    continue
                bt = _sec_or_ms(bg.get("StartTime") if "StartTime" in bg else bg.get("startTime"))
                if bt is None and bg_words and isinstance(bg_words[0]["t"], int):
                    bt = bg_words[0]["t"]
                if bt is None:
                    continue
                be = _sec_or_ms(bg.get("EndTime") if "EndTime" in bg else bg.get("endTime"))
                bg_entry: Line = {"t": bt, "text": bg_text}
                if be is not None and be > bt:
                    bg_entry["end"] = be
                if bg_words:
                    bg_entry["words"] = bg_words
                bgs_out.append(bg_entry)
            if bgs_out:
                line["bg"] = bgs_out
                bg_ends = [e if isinstance(e := g.get("end"), int) else g["t"] for g in bgs_out if isinstance(g["t"], int)]
                bg_max = max(bg_ends) if bg_ends else 0
                cur_end = line.get("end")
                if not isinstance(cur_end, int) or bg_max > cur_end:
                    line["end"] = bg_max
            out.append(line)
        else:
            text = str(item.get("Text") or item.get("text") or "").strip()
            t = _sec_or_ms(item.get("StartTime") if "StartTime" in item else item.get("startTime"))
            end = _sec_or_ms(item.get("EndTime") if "EndTime" in item else item.get("endTime"))
            if t is None or not text:
                continue
            plain_line: Line = {"t": t, "text": text}
            if end is not None and end > t:
                plain_line["end"] = end
            if opposite:
                plain_line["opposite"] = True
            out.append(plain_line)

    out.sort(key=lambda x: x["t"] if isinstance(x["t"], int) else 0)
    return _normalize_opposite(out) or None, None


def parse_krc(text: str) -> list[Line]:
    """Parse decoded Kugou KRC (`[line_start,line_dur]<word_off,word_dur,0>word…`) into word-synced lines."""
    out: list[Line] = []
    for raw in (text or "").splitlines():
        m = _KRC_LINE_RE.match(raw.strip())
        if not m:
            continue
        start, dur, body = int(m[1]), int(m[2]), m[3]
        raw_words: list[tuple[int, int | None, str, bool]] = []
        for off_s, wdur_s, chunk in _KRC_WORD_RE.findall(body):
            if not chunk:
                continue
            wt = start + int(off_s)
            wdur = int(wdur_s)
            if not chunk.strip():
                # Pure whitespace token marks space after the previous token
                if raw_words:
                    pt, pe, ptxt, _ = raw_words[-1]
                    raw_words[-1] = (pt, pe, ptxt, True)
                continue
            has_space = chunk.endswith((" ", "\t"))
            raw_words.append((wt, wt + wdur if wdur > 0 else None, chunk, has_space))
        if not raw_words:
            continue
        words, line_text = _finalize_words(raw_words)
        if not line_text:
            continue
        line: Line = {"t": start, "text": line_text}
        if dur > 0:
            line["end"] = start + dur
        if len(words) > 1 or any(w.get("end") for w in words):
            line["words"] = words
        out.append(line)

    # Drop Kugou metadata header lines (e.g. "[0,90]Title - Artist", "[90,90]Lyrics by：...")
    i = 0
    while i < len(out) and i < 12:
        ln = out[i]
        txt = str(ln.get("text") or "")
        t_raw = ln.get("t")
        e_raw = ln.get("end")
        t_val = t_raw if isinstance(t_raw, int) else 0
        e_val = e_raw if isinstance(e_raw, int) else 0
        if _KARA_CREDIT_RE.match(txt) or (t_val <= 350 and (e_val - t_val) <= 150 and " - " in txt):
            i += 1
        else:
            break
    return out[i:]


def parse_musixmatch_richsync(raw: str | list[object]) -> list[Line]:
    """Parse Musixmatch `richsync_body` JSON (`[{ts, te, x, l: [{c, o}]}]`) into word-synced lines."""
    data: object = raw
    if isinstance(raw, str):
        try:
            data = json.loads(raw)
        except ValueError:
            return []
    if not isinstance(data, list):
        return []

    out: list[Line] = []
    for item in data:
        if not isinstance(item, dict) or not isinstance(item.get("ts"), (int, float)):
            continue
        start = round(float(item["ts"]) * 1000)
        te = item.get("te")
        end = round(float(te) * 1000) if isinstance(te, (int, float)) else None
        raw_words: list[tuple[int, int | None, str, bool]] = []
        raw_tokens = item.get("l")
        tokens = raw_tokens if isinstance(raw_tokens, list) else []
        for idx, tok in enumerate(tokens):
            if not isinstance(tok, dict):
                continue
            ch = str(tok.get("c") or "")
            if not ch.strip():
                if raw_words:
                    pt, pe, ptxt, _ = raw_words[-1]
                    raw_words[-1] = (pt, pe, ptxt, True)
                continue
            off_raw = tok.get("o")
            off = float(off_raw) if isinstance(off_raw, (int, float)) else 0.0
            wt = start + round(off * 1000)
            # Next token offset gives word end
            next_t = None
            for nxt in tokens[idx + 1:]:
                if isinstance(nxt, dict) and isinstance(nxt.get("o"), (int, float)):
                    cand = start + round(float(nxt["o"]) * 1000)
                    if cand > wt:
                        next_t = cand
                        break
            if next_t is None and end is not None and end > wt:
                next_t = end
            raw_words.append((wt, next_t, ch, ch.endswith(" ")))

        words, text = _finalize_words(raw_words) if raw_words else ([], str(item.get("x") or "").strip())
        if not text:
            continue
        line: Line = {"t": start, "text": text}
        if end is not None and end > start:
            line["end"] = end
        if len(words) > 1 or any(w.get("end") for w in words):
            line["words"] = words
        out.append(line)

    out.sort(key=lambda x: x["t"] if isinstance(x["t"], int) else 0)
    return out
