/** A track's version as its name says it, shown grey after the name as Yandex does («A New Kind Of Love Demo»,
 * «裏表ラバーズ MIKUNOPOLIS in LOS ANGELES Live»): the tails that end the name — in brackets, between dashes
 * (« -Hello ver.-»), after a dash between spaces — with a word of a version in them; or the last one, when the
 * Hub was told it is the version (`said`: the AI's or a person's word, or the version's label). The same reading as
 * the Hub's (`hub/app/library/version_tail.py`): keep the two alike. */

const WORDS = new RegExp(
  String.raw`(?<![\p{L}\p{N}_])(?:live|ver\.?|version|versión|remix(?:ed)?|rmx|mix|edit|acoustic|acústico|demo|instrumentals?|` +
  String.raw`remaster(?:ed)?|sped[\s-]*up|speed[\s-]*up|slowed|reverb|nightcore|cover|unplugged|radio|extended|bootleg|` +
  String.raw`karaoke|a\s?cappella|acapella|session|dub|vip|flip|reprise|alternate|alt\.?|mono|stereo|remake|` +
  String.raw`hoodtrap|breakcore|jersey[\s-]*club|` +
  String.raw`ремикс|версия|акустика|лайв|кавер)(?![\p{L}\p{N}_])`,
  'iu',
);
const TAIL = /\s*(?:\(([^()]+)\)|\[([^[\]]+)\]|\s[-–—]([^-–—]+)[-–—]|\s[-–—]\s([^()[\]]+?))\s*$/u;

function tail(title: string): [string, string] | null {
  const m = TAIL.exec(title);
  if (!m || m.index === 0) return null;
  const said = (m[1] ?? m[2] ?? m[3] ?? m[4] ?? '').trim();
  return [title.slice(0, m.index).trimEnd(), said];
}

export function splitVersion(title: string, said?: string | null): [string, string | null] {
  let name = title.trim();
  const parts: string[] = [];
  for (let t = tail(name); t; t = tail(name)) {
    const [before, text] = t;
    if (WORDS.test(text) || (said && !parts.length && text === said)) {
      parts.unshift(text);
      name = before;
    } else break;
  }
  return parts.length && name ? [name, parts.join(', ')] : [title, null];
}
