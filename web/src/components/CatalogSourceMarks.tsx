import { useCallback, useRef, useState, type MouseEvent } from 'react';
import type { AlbumOut, CatalogSource } from '../api/types';
import { FloatingPanel, placeFloatingPanel, type FloatingPos } from './FloatingPanel';
import { Icon } from './Icon';
import { ServiceBadge, ServiceIcon, serviceName } from './ServiceBadge';
import { cx } from './ui';

const nameOf = (service: string) => service === 'library' ? 'Медиатека' : serviceName(service);
const albumServices: Partial<Record<CatalogSource, string>> = {
  dz: 'deezer', sp: 'spotify', am: 'applemusic', ym: 'yandex', hm: 'hitmoz', mb: 'musicbrainz', nd: 'library',
};

export const catalogService = (source: CatalogSource) => albumServices[source];

export function AlbumSourceMarks({ album, className }: { album: AlbumOut; className?: string }) {
  const main = catalogService(album.source);
  const services = album.found_in?.length ? album.found_in : main ? [main] : [];
  return <CatalogSourceMarks services={services} label="Источники релиза" className={className} />;
}

function places(positions: number[]) {
  if (positions.length === 1) return `Место ${positions[0]}`;
  const contiguous = positions.every((n, i) => n === positions[0] + i);
  return `Места ${contiguous ? `${positions[0]}–${positions.at(-1)}` : positions.join(', ')}`;
}

export function CatalogSourceMarks({ services, ranked = false, label = ranked ? 'Источники рейтинга' : 'Источники результата', className }: {
  services: readonly string[];
  ranked?: boolean;
  label?: string;
  className?: string;
}) {
  const anchorRef = useRef<HTMLButtonElement>(null);
  const [at, setAt] = useState<FloatingPos | null>(null);
  const close = useCallback(() => setAt(null), []);

  const ordered = [...new Set(services)];
  if (!ordered.length) return null;
  const names = ordered.map(nameOf).join(', ');
  const open = at !== null;

  const togglePanel = (event: MouseEvent<HTMLButtonElement>) => {
    event.stopPropagation();
    if (open) {
      setAt(null);
      return;
    }
    const box = event.currentTarget.getBoundingClientRect();
    setAt(placeFloatingPanel(box, 224, ordered.length * 32 + 18));
  };

  return (
    <>
      <button
        ref={anchorRef}
        type="button"
        data-source-details
        data-row-actions
        aria-expanded={open}
        aria-label={`${label} · ${names}`}
        title={names}
        onClick={togglePanel}
        onPointerDown={(event) => event.stopPropagation()}
        className={cx('inline-flex min-h-5 shrink-0 items-center gap-1 rounded-sm px-0.5 align-middle hover:bg-fg/10', ranked && 'min-h-8 gap-1.5 px-1', className)}
      >
        {ordered.map((service) => service === 'library'
          ? <Icon key={service} name="library" size={14} className="text-muted" />
          : <ServiceIcon key={service} service={service} size={ranked ? 17 : 14} />)}
      </button>
      <FloatingPanel
        open={open}
        at={at}
        onClose={close}
        anchorRef={anchorRef}
        role="list"
        label={label}
        dataSourceDetails
        className="w-56 p-2"
      >
        {ordered.map((service) => (
          <span key={service} role="listitem" className="flex h-8 items-center justify-between gap-2 px-2">
            {service === 'library' ? (
              <span className="inline-flex items-center gap-1.5"><Icon name="library" size={14} />Медиатека</span>
            ) : <ServiceBadge service={service} />}
            {ranked && <span className="shrink-0 text-xs text-muted">{places(
              services.flatMap((item, i) => item === service ? [i + 1] : []),
            )}</span>}
          </span>
        ))}
      </FloatingPanel>
    </>
  );
}
