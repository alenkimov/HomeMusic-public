import { useCallback, useMemo } from 'react';
import { api } from '../api/client';
import { dismissAndroidUpdate, skipAndroidUpdate, useAndroidUpdateState } from '../lib/androidUpdate';
import { getNativeAndroid, type HomeMusicAndroidBridge } from '../lib/nativeAndroid';
import { useHubQuery } from '../lib/query';
import { qk } from '../lib/queryKeys';
import { useVersion } from '../lib/version';
import { isNewerVersion } from '../lib/versionTuple';
import { NativeUpdateModal } from './NativeUpdateModal';
import { fmtVersion, formatMegabytes, pickReleases } from './ReleaseNotesList';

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
  const picked = useMemo(
    () => pickReleases(versionData?.releases ?? [], currentName, latest?.version_name ?? null),
    [versionData?.releases, currentName, latest?.version_name],
  );
  const hasUpdate = Boolean(latest?.available && isNewerVersion(currentName, currentCode, latest.version_name, latestCode));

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

  if (!open || !latest) return null;

  return (
    <NativeUpdateModal
      open
      title="Найдено обновление"
      currentLabel={fmtVersion(currentName, currentCode)}
      latestLabel={fmtVersion(latest.version_name, latestCode)}
      sizeLabel={formatMegabytes(latest.size_bytes)}
      releases={picked}
      fallback="Доступна новая сборка приложения HomeMusic для Android."
      onClose={later}
    >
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
    </NativeUpdateModal>
  );
}
