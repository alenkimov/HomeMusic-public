import { useCallback, useEffect, useId, useMemo } from 'react';
import { createPortal } from 'react-dom';
import { api } from '../api/client';
import type { HubReleaseOut } from '../api/types';
import { dismissAndroidUpdate, skipAndroidUpdate, useAndroidUpdateState } from '../lib/androidUpdate';
import { useBackDismiss } from '../lib/backDismiss';
import { getNativeAndroid, type HomeMusicAndroidBridge } from '../lib/nativeAndroid';
import { useHubQuery } from '../lib/query';
import { qk } from '../lib/queryKeys';
import { useVersion } from '../lib/version';
import { Icon } from './Icon';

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

function pickReleases(releases: HubReleaseOut[], currentName: string, latestName: string | null): HubReleaseOut[] {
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

function fmtVersion(name: string | null | undefined, code: number): string {
  const cleanName = name?.trim();
  if (cleanName && code > 0) return `${cleanName} (${code})`;
  if (cleanName) return cleanName;
  return code > 0 ? String(code) : '—';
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
          return <code key={i} className="rounded bg-bg/80 px-1 py-0.5 font-mono text-[12px] text-fg">{part.slice(1, -1)}</code>;
        }
        return <span key={i}>{part}</span>;
      })}
    </>
  );
}

/** Bottom sheet shown on launch in the native Android APK when a newer APK is published on the Hub. */
export function AndroidUpdateSheet() {
  const nativeApp = getNativeAndroid();
  if (!nativeApp) return null;
  return <AndroidUpdateSheetInner nativeApp={nativeApp} />;
}

function AndroidUpdateSheetInner({ nativeApp }: { nativeApp: HomeMusicAndroidBridge }) {
  const { manualOpen, dismissedCode, skippedCode } = useAndroidUpdateState();
  const latest = useHubQuery({
    queryKey: qk.system.androidLatest(),
    queryFn: (s) => api.androidLatest(s),
    keep: 'menu:android',
  }).data;
  const { data: versionData } = useVersion();

  const currentCode = nativeApp.getVersionCode();
  const currentName = nativeApp.getVersionName();
  const latestCode = latest?.version_code ?? 0;
  const hasUpdate = Boolean(latest?.available && latestCode > currentCode);
  const autoOpen = hasUpdate && dismissedCode !== latestCode && skippedCode !== latestCode;
  const open = hasUpdate && (manualOpen || autoOpen);

  const later = useCallback(() => {
    if (latestCode > 0) dismissAndroidUpdate(latestCode);
  }, [latestCode]);

  const skip = useCallback(() => {
    if (latestCode > 0) skipAndroidUpdate(latestCode);
  }, [latestCode]);

  const install = useCallback(() => {
    if (!latest) return;
    nativeApp.installUpdate(latest.download_url ?? '/api/android/apk');
    if (latestCode > 0) dismissAndroidUpdate(latestCode);
  }, [nativeApp, latest, latestCode]);

  const headingId = useId();
  useBackDismiss(open, later);

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') later();
    };
    window.addEventListener('keydown', onKey);
    const prev = document.body.style.overflow;
    document.body.style.overflow = 'hidden';
    return () => {
      window.removeEventListener('keydown', onKey);
      document.body.style.overflow = prev;
    };
  }, [open, later]);

  const picked = useMemo(
    () => pickReleases(versionData?.releases ?? [], currentName, latest?.version_name ?? null),
    [versionData?.releases, currentName, latest?.version_name],
  );

  if (!open || !latest) return null;

  const currentLabel = fmtVersion(currentName, currentCode);
  const latestLabel = fmtVersion(latest.version_name, latestCode);
  const sizeLabel = latest.size_bytes
    ? `${(latest.size_bytes / (1024 * 1024)).toFixed(1).replace('.', ',')} МБ`
    : null;

  return createPortal(
    <div
      className="fixed inset-0 z-50 flex items-end justify-center sm:items-center sm:p-4"
      role="dialog"
      aria-modal="true"
      aria-labelledby={headingId}
    >
      <button type="button" aria-label="Закрыть" className="absolute inset-0 bg-black/70" onClick={later} />
      <div className="anim-up pb-safe relative flex max-h-[86dvh] w-full max-w-md flex-col rounded-t-3xl bg-surface shadow-2xl sm:rounded-3xl">
        <div aria-hidden="true" className="mx-auto mt-3 h-1 w-10 shrink-0 rounded-full bg-fg/25" />
        <h2 id={headingId} className="px-5 pb-4 pt-3.5 text-center text-[22px] font-bold tracking-tight">
          Найдено обновление
        </h2>

        <div className="mx-4 flex min-h-0 flex-1 flex-col overflow-hidden rounded-2xl border border-line/60 bg-bg/55">
          <div className="flex items-center gap-2.5 border-b border-line/60 px-4 py-3">
            <Icon name="changelog" size={18} className="shrink-0 text-fg/80" />
            <span className="min-w-0 flex-1 truncate font-mono text-[13px] font-medium text-fg">
              {currentLabel} → {latestLabel}
            </span>
            {sizeLabel && <span className="shrink-0 text-xs text-dim">{sizeLabel}</span>}
          </div>

          <div className="min-h-0 flex-1 overflow-y-auto overscroll-contain px-4 py-3.5">
            {picked.length > 0 ? (
              <div className="space-y-4">
                {picked.map((rel) => (
                  <div key={rel.version} className="space-y-2.5">
                    {picked.length > 1 && (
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
            ) : (
              <p className="text-sm text-muted">Доступна новая сборка приложения HomeMusic для Android.</p>
            )}
          </div>
        </div>

        <div className="px-5 pb-4 pt-4">
          <div className="flex items-center justify-between gap-3">
            <button
              type="button"
              onClick={later}
              className="min-h-11 rounded-full px-3 text-[15px] font-semibold text-accent hover:bg-fg/5 active:bg-fg/10"
            >
              Позже
            </button>
            <button
              type="button"
              onClick={install}
              className="min-h-11 rounded-full bg-accent px-6 text-[15px] font-semibold text-on-accent hover:brightness-110 active:scale-[0.98]"
            >
              Обновить
            </button>
          </div>
          <div className="mt-1.5 flex justify-center">
            <button
              type="button"
              onClick={skip}
              className="min-h-9 rounded-full px-3 text-xs font-medium text-muted hover:text-fg"
            >
              Пропустить эту версию
            </button>
          </div>
        </div>
      </div>
    </div>,
    document.body,
  );
}
