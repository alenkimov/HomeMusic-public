import { useState } from 'react';
import type { AlternateNameOut } from '../api/types';
import { isCommittedEnter } from '../lib/keys';
import { Icon } from './Icon';
import { MainStar } from './MainStar';
import { Button, cx } from './ui';

const sources: Record<string, string> = { renamed: 'прежнее', file: 'из файла', manual: 'вручную', catalog: 'каталог' };

/** The names of an album or a track: the main one (★, the one everybody sees and the files carry) and the others it
 * is found by too — the catalogs', the earlier ones, the ones added by hand. A press on a star makes that name the
 * main one; added by hand or kept from before, a name can be taken away. */
export function OtherTitles({ subject, main, names, readOnly, busy, maxLength, onChoose, onAdd, onRemove }: {
  subject: 'трек' | 'альбом';
  main: string;
  names?: AlternateNameOut[];
  readOnly?: boolean;
  busy?: boolean;
  maxLength: number;
  onChoose: (name: string) => void;
  onAdd: (name: string) => Promise<boolean>;
  onRemove: (id: number) => void;
}) {
  const [name, setName] = useState('');
  const [adding, setAdding] = useState(false);
  const add = async () => {
    if (busy || adding || !name.trim()) return;
    setAdding(true);
    try {
      if (await onAdd(name.trim())) setName('');
    } finally {
      setAdding(false);
    }
  };
  const rows = [{ id: null as number | null, name: main, source: '', main: true }, ...(names ?? []).map((n) => ({ ...n, id: n.id ?? null, main: false }))];
  const off = busy || adding;
  return (
    <div>
      <p className="pb-1 text-[13px] text-muted">Названия — по каждому {subject} находится</p>
      <ul>
        {rows.map((n) => (
          <li key={`${n.id}:${n.name}`} className="flex min-h-11 items-center gap-1">
            <MainStar main={n.main} disabled={readOnly || off} onMake={() => onChoose(n.name)}
              label={n.main ? `Основное название: ${n.name}` : `Сделать основным: ${n.name}`}
              title={n.main ? 'Основное название: его видят все, оно записано в файлах' : 'Сделать основным'} />
            <span className={cx('min-w-0 flex-1 truncate text-[15px]', n.main ? 'font-bold' : 'font-medium')} title={n.name}>{n.name}</span>
            <span className={cx('shrink-0 text-[12px]', n.main ? 'text-warn' : 'text-dim')}>{n.main ? 'основное' : (sources[n.source] ?? n.source)}</span>
            {!readOnly && !n.main && n.id != null ? (
              <button type="button" disabled={off} className="flex h-9 w-9 shrink-0 items-center justify-center rounded-full text-dim hover:bg-fg/10 hover:text-fg"
                aria-label={`Убрать название: ${n.name}`} title="Убрать" onClick={() => onRemove(n.id as number)}>
                <Icon name="x" size={14} />
              </button>
            ) : <span className="w-9 shrink-0" />}
          </li>
        ))}
      </ul>
      {!readOnly && (
        <div className="flex gap-2 pt-1">
          <input className="input min-w-0 flex-1" placeholder="Ещё название" aria-label="Ещё название"
            value={name} onChange={(e) => setName(e.target.value)} maxLength={maxLength} autoComplete="off"
            onKeyDown={(e) => { if (isCommittedEnter(e)) { e.preventDefault(); void add(); } }} />
          <Button small busy={adding} disabled={busy || !name.trim()} onClick={() => void add()}>Добавить</Button>
        </div>
      )}
    </div>
  );
}
