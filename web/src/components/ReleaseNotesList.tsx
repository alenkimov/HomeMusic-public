import type { HubReleaseOut } from '../api/types';

function baseVersion(v: string | null | undefined): string | null {
  if (!v) return null;
  const match = v.trim().match(/^(\d{4}\.\d{1,2}\.\d+)/);
  return match ? match[1] : null;
}

function compareVersions(a: string, b: string): number {
  const pa = a.split('.').map(Number);
  const pb = b.split('.').map(Number);
  for (let i = 0; i < Math.max(pa.length, pb.length); i++) {
    const diff = (pa[i] ?? 0) - (pb[i] ?? 0);
    if (diff !== 0) return diff;
  }
  return 0;
}

export function pickReleases(
  releases: HubReleaseOut[],
  currentName: string,
  latestName: string | null,
): HubReleaseOut[] {
  if (!releases.length) return [];
  const curBase = baseVersion(currentName);
  const latBase = baseVersion(latestName);
  if (curBase) {
    const between = releases.filter((r) => {
      const rb = baseVersion(r.version);
      if (!rb) return false;
      if (compareVersions(rb, curBase) <= 0) return false;
      if (latBase && compareVersions(rb, latBase) > 0) return false;
      return true;
    });
    if (between.length) return between;
  }
  if (latBase) {
    const exact = releases.find((r) => baseVersion(r.version) === latBase);
    if (exact) return [exact];
  }
  return releases.slice(0, 1);
}

export function fmtVersion(name: string | null | undefined, code: number): string {
  const cleanName = name?.trim();
  if (cleanName && code > 0) return `${cleanName} (${code})`;
  if (cleanName) return cleanName;
  return code > 0 ? String(code) : '—';
}

export function formatMegabytes(bytes: number | null | undefined): string | null {
  if (!bytes || bytes <= 0) return null;
  return `${(bytes / (1024 * 1024)).toFixed(1).replace('.', ',')} МБ`;
}

function InlineMarkdown({ text }: { text: string }) {
  const parts = text.split(/(\*\*[^*]+\*\*|`[^`]+`)/g);
  return (
    <>
      {parts.map((part, i) => {
        if (part.startsWith('**') && part.endsWith('**') && part.length > 4) {
          return <strong key={i} className="font-semibold text-fg">{part.slice(2, -2)}</strong>;
        }
        if (part.startsWith('`') && part.endsWith('`') && part.length > 2) {
          return (
            <code key={i} className="rounded bg-bg/80 px-1 py-0.5 font-mono text-[12px] text-fg">
              {part.slice(1, -1)}
            </code>
          );
        }
        return <span key={i}>{part}</span>;
      })}
    </>
  );
}

export function ReleaseNotesList({
  releases,
  fallback,
}: {
  releases: HubReleaseOut[];
  fallback: string;
}) {
  if (releases.length === 0) {
    return <p className="text-sm text-muted">{fallback}</p>;
  }
  return (
    <div className="select-text space-y-4">
      {releases.map((rel) => (
        <div key={rel.version} className="space-y-2.5">
          {releases.length > 1 && (
            <div className="font-mono text-xs font-semibold text-accent">{rel.version}</div>
          )}
          {rel.intro && <p className="text-[13px] leading-relaxed text-muted">{rel.intro}</p>}
          {rel.sections.map((sec) => (
            <div key={sec.title || 'items'}>
              {sec.title && (
                <h3 className="pb-1.5 text-[11px] font-semibold uppercase tracking-wider text-muted">
                  {sec.title}
                </h3>
              )}
              <ul className="space-y-1.5 text-[13.5px] leading-snug text-fg/90">
                {sec.items.map((item) => (
                  <li key={item} className="flex gap-2">
                    <span aria-hidden="true" className="shrink-0 text-muted">•</span>
                    <span className="min-w-0 flex-1"><InlineMarkdown text={item} /></span>
                  </li>
                ))}
              </ul>
            </div>
          ))}
        </div>
      ))}
    </div>
  );
}
