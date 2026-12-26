import { useCallback, useRef, useState } from 'react';
import type { CatalogCorrection, ReleaseDate } from '../api/types';
import { FloatingPanel, placeFloatingPanel, type FloatingPos } from './FloatingPanel';
import { Icon } from './Icon';
import { ServiceBadge } from './ServiceBadge';

const AUTHORS = { rule: 'Правило Хаба', ai: 'ИИ Хаба', user: 'Пользователь' } as const;

export function CatalogCorrectionMark({ corrections, original }: {
  corrections?: CatalogCorrection[];
  original?: ReleaseDate | null;
}) {
  const anchorRef = useRef<HTMLButtonElement>(null);
  const [at, setAt] = useState<FloatingPos | null>(null);
  const close = useCallback(() => setAt(null), []);
  if (!corrections?.length) return null;
  const open = at !== null;

  return (
    <span className="inline-flex shrink-0 align-middle">
      <button
        ref={anchorRef}
        type="button"
        className="relative inline-flex size-5 shrink-0 items-center justify-center rounded-full text-ai hover:bg-ai/15 before:absolute before:-inset-2"
        aria-label="Исправление данных каталога"
        aria-expanded={open}
        title="Исправление данных каталога"
        data-row-actions
        onPointerDown={(event) => event.stopPropagation()}
        onClick={(event) => {
          event.stopPropagation();
          if (open) {
            setAt(null);
            return;
          }
          setAt(placeFloatingPanel(event.currentTarget.getBoundingClientRect(), 300, 180));
        }}
      >
        <Icon name="sparkle" size={13} filled stroke={0} />
      </button>
      <FloatingPanel
        open={open}
        at={at}
        onClose={close}
        anchorRef={anchorRef}
        role="region"
        label="Исправление данных каталога"
        className="w-[300px] whitespace-normal p-3"
      >
        {corrections.map((correction) => (
          <span key={`${correction.ref}:${correction.field}`} className="block space-y-1.5">
            <span className="block font-semibold">
              {correction.field === 'edition_date' ? 'Уточнена дата издания' : 'Уточнена версия трека'}
            </span>
            <span className="block text-muted">
              {correction.before} → <span className="text-fg">{correction.value}</span>
            </span>
            {original && <span className="block text-muted">Первый выпуск · {original.year}</span>}
            <span className="block text-xs text-muted">{correction.reason}</span>
            <span className="flex flex-wrap items-center gap-2 text-xs">
              <span className="text-ai">{AUTHORS[correction.by]}</span>
              <a href={correction.url} target="_blank" rel="noreferrer" className="text-muted hover:underline">
                <ServiceBadge service={correction.source} label={correction.source === 'itunes' ? 'Apple / iTunes' : undefined} />
              </a>
            </span>
          </span>
        ))}
      </FloatingPanel>
    </span>
  );
}
