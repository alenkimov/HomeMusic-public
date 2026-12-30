import { iosNativeVersionCode, iosNativeVersionName, type HomeMusicIosBridge } from './nativeIos';
import { createUpdateDismissStore, type UpdateDismissState } from './updateDismissStore';

const DEFAULT_IPA_PATH = '/api/ios/HomeMusic.ipa';

function parseVersionTuple(name: string): [number, number, number] | null {
  const match = name.trim().match(/^(\d{4})\.(\d{1,2})\.(\d+)/);
  if (!match) return null;
  return [Number(match[1]), Number(match[2]), Number(match[3])];
}

export function isIosUpdateAvailable(
  bridge: HomeMusicIosBridge | null | undefined,
  latest: { available?: boolean; version_name?: string | null; version_code?: number | null } | null | undefined,
): boolean {
  if (!bridge || !latest?.available) return false;
  const curTuple = parseVersionTuple(iosNativeVersionName(bridge));
  const latTuple = parseVersionTuple(latest.version_name ?? '');
  if (curTuple && latTuple) {
    if (latTuple[0] !== curTuple[0]) return latTuple[0] > curTuple[0];
    if (latTuple[1] !== curTuple[1]) return latTuple[1] > curTuple[1];
    return latTuple[2] > curTuple[2];
  }
  return (latest.version_code ?? 0) > iosNativeVersionCode(bridge);
}

/** Resolve the direct `.ipa` download URL against the configured server or current origin. */
export function resolveIosIpaUrl(downloadUrl: string | null | undefined, serverUrl?: string | null): string {
  const target = downloadUrl?.trim() || DEFAULT_IPA_PATH;
  if (/^https?:\/\//i.test(target)) return target;
  const rawBase = serverUrl?.trim() || (typeof window !== 'undefined' ? window.location.origin : '');
  if (!rawBase) return target;
  const normalizedBase = /^https?:\/\//i.test(rawBase) ? rawBase : `https://${rawBase}`;
  try {
    return new URL(target, normalizedBase).href;
  } catch {
    return target;
  }
}

const store = createUpdateDismissStore('hm-ios-update-skipped');

export const openIosUpdate = store.open;
export const closeIosUpdate = store.close;
export const dismissIosUpdate = store.dismiss;
export const skipIosUpdate = store.skip;
export const getIosUpdateState = store.getState;
export const resetIosUpdateForTests = store.resetForTests;

export function useIosUpdateState(): UpdateDismissState {
  return store.useState();
}
