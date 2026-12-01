import { useId, useRef } from 'react';
import type { CatalogCorrection, ReleaseDate } from '../api/types';
import { Icon } from './Icon';
import { ServiceBadge } from './ServiceBadge';

const AUTHORS = { rule: 'Правило Хаба', ai: 'ИИ Хаба', user: 'Пользователь' } as const;

export function CatalogCorrectionMark({ corrections, original }: {
  corrections?: CatalogCorrection[];
  original?: ReleaseDate | null;
}) {
  const id = useId();
  const panel = useRef<HTMLSpanElement>(null);
  if (!corrections?.length) return null;
  return <span className="inline-flex shrink-0 align-middle">
    <button type="button" className="relative inline-flex size-5 shrink-0 items-center justify-center rounded-full text-ai hover:bg-ai/15 before:absolute before:-inset-2"
      aria-label="Исправление данных каталога" title="Исправление данных каталога" popoverTarget={id} data-row-actions
      onPointerDown={(event) => event.stopPropagation()}
      onClick={(event) => {
        event.stopPropagation();
        const anchor = event.currentTarget.getBoundingClientRect();
        const element = panel.current;
        if (!element) return;
        const width = Math.min(300, window.innerWidth - 16);
        element.style.left = `${Math.max(8, Math.min(anchor.left, window.innerWidth - width - 8))}px`;
        element.style.top = `${Math.min(anchor.bottom + 5, Math.max(8, window.innerHeight - 225))}px`;
      }}>
      <Icon name="sparkle" size={13} filled stroke={0} />
    </button>
    <span ref={panel} id={id} popover="auto" onClick={(event) => event.stopPropagation()}
      className="fixed inset-auto m-0 w-[300px] max-w-[calc(100vw-16px)] whitespace-normal rounded-xl border border-line bg-raised p-3 text-left text-sm font-normal text-fg shadow-xl">
      {corrections.map((correction) => <span key={`${correction.ref}:${correction.field}`} className="block space-y-1.5">
        <span className="block font-semibold">{correction.field === 'edition_date' ? 'Уточнена дата издания' : 'Уточнена версия трека'}</span>
        <span className="block text-muted">{correction.before} → <span className="text-fg">{correction.value}</span></span>
        {original && <span className="block text-muted">Первый выпуск · {original.year}</span>}
        <span className="block text-xs text-muted">{correction.reason}</span>
        <span className="flex flex-wrap items-center gap-2 text-xs">
          <span className="text-ai">{AUTHORS[correction.by]}</span>
          <a href={correction.url} target="_blank" rel="noreferrer" className="text-muted hover:underline">
            <ServiceBadge service={correction.source} label={correction.source === 'itunes' ? 'Apple / iTunes' : undefined} />
          </a>
        </span>
      </span>)}
    </span>
  </span>;
}
