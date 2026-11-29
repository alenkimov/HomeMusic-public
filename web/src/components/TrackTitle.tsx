import type { ReactNode } from 'react';
import { useTidyMarks, type MarkSubject } from '../lib/tidyMarks';
import { useVersionLabel, type VersionIdentity } from '../lib/versionLabels';
import { TidyMarkButton } from './TidyMark';
import { splitVersion } from '../lib/versionTail';

/** A version told beside a name being edited: grey, as after a name in a list. */
export function VersionBadge({ label }: { label?: string | null }) {
  return label ? <span className="max-w-[50%] shrink-0 truncate text-[13px] text-dim" title={`Версия: ${label}`}>{label}</span> : null;
}

/** A track's name and its version grey after it, as Yandex shows it («A New Kind Of Love Demo»): the version its
 * name's tails say (`lib/versionTail.ts`), or the one the Hub was told (`label`, or the track's own word); and the
 * mark of «Наведение порядка» when it offers something for the name (`mark`: the library's track). The name
 * shortens, the version after it first. */
export function TrackTitle({ title, track, label, mark }: { title: ReactNode; track?: VersionIdentity | null; label?: string | null; mark?: number | null }) {
  const saved = useVersionLabel(track);
  const said = label === undefined ? saved : label;
  const marks = useTidyMarks(markOf(mark));
  const [name, version] = typeof title === 'string' ? splitVersion(title, said) : [title, null];
  // a version the Hub was told that the name does not end in (a version's label): grey after it all the same
  const grey = version ?? (said && typeof title === 'string' && !title.includes(said) ? said : null);
  if (!grey && !marks.length) return <>{name}</>;
  return (
    <span className="inline-flex min-w-0 max-w-full items-center gap-1.5 align-bottom">
      <span className="min-w-0 truncate" title={typeof title === 'string' ? title : undefined}>
        {name}
        {grey && <span className="text-dim"> {grey}</span>}
      </span>
      {marks.length > 0 && <TidyMarkButton proposals={marks} />}
    </span>
  );
}

const markOf = (id: number | null | undefined): MarkSubject | null => (id && id > 0 ? { track: id } : null);
