import { useEffect, useSyncExternalStore } from 'react';
import {
  DEFAULT_APP_ICON,
  PLECTRUM_OUTER,
  SPIRIT_OUTER,
  getAppIconSpec,
  getBeatIconEnabled,
  getEffectiveIconState,
  setBeatIconEnabled,
  subscribeFaviconSource,
  useAppIcon,
  useBeatIconEnabled,
  type AppIconId,
} from './appIcon';
import { readAudioBeatBands } from './audioGraph';
import { useListen } from './listenState';
import { isNativeWindows, postWindowsCommand } from './nativeWindows';

export { getBeatIconEnabled, setBeatIconEnabled, useBeatIconEnabled };

export interface BeatLevels {
  bass: number;
  mid: number;
  active: boolean;
}

const IDLE_LEVELS: BeatLevels = { bass: 0, mid: 0, active: false };
const clamp01 = (v: number): number => (Number.isFinite(v) ? Math.max(0, Math.min(1, v)) : 0);
const fmt = (v: number): string => v.toFixed(1);

function crystalCapsulePath(cx: number, cy: number, diagOffset: number, radius: number): string {
  const rs = fmt(radius);
  if (diagOffset <= 0.05) {
    return (
      `M ${fmt(cx - radius)} ${fmt(cy)} ` +
      `A ${rs} ${rs} 0 1 1 ${fmt(cx + radius)} ${fmt(cy)} ` +
      `A ${rs} ${rs} 0 1 1 ${fmt(cx - radius)} ${fmt(cy)} Z`
    );
  }
  const k = radius * Math.SQRT1_2;
  const p1x = cx + diagOffset;
  const p1y = cy - diagOffset;
  const p2x = cx - diagOffset;
  const p2y = cy + diagOffset;
  return (
    `M ${fmt(p1x - k)} ${fmt(p1y - k)} ` +
    `A ${rs} ${rs} 0 0 1 ${fmt(p1x + k)} ${fmt(p1y + k)} ` +
    `L ${fmt(p2x + k)} ${fmt(p2y + k)} ` +
    `A ${rs} ${rs} 0 0 1 ${fmt(p2x - k)} ${fmt(p2y - k)} Z`
  );
}

export function buildAnimatedBuiltinPath(id: AppIconId, bass: number, mid: number): string {
  const b = clamp01(bass);
  const m = clamp01(mid);
  if (b <= 0.005 && m <= 0.005) {
    return getAppIconSpec(id).path;
  }

  switch (id) {
    case 'plectrum': {
      const halfL = 18 + b * 42;
      const halfR = 8 + m * 28;
      const topL = fmt(128 - halfL);
      const botL = fmt(128 + halfL);
      const topR = fmt(128 - halfR);
      const botR = fmt(128 + halfR);
      return (
        `${PLECTRUM_OUTER} ` +
        `M 74 ${topL} A 14 14 0 0 1 102 ${topL} L 102 ${botL} A 14 14 0 0 1 74 ${botL} Z ` +
        `M 126 ${topR} A 14 14 0 0 1 154 ${topR} L 154 ${botR} A 14 14 0 0 1 126 ${botR} Z`
      );
    }
    case 'spirit': {
      const r1 = 22 + b * 6;
      const r2 = 22 + m * 6;
      const r1s = fmt(r1);
      const r2s = fmt(r2);
      return (
        `${SPIRIT_OUTER} ` +
        `M ${fmt(86 - r1)} 144 A ${r1s} ${r1s} 0 1 1 ${fmt(86 + r1)} 144 A ${r1s} ${r1s} 0 1 1 ${fmt(86 - r1)} 144 Z ` +
        `M ${fmt(170 - r2)} 144 A ${r2s} ${r2s} 0 1 1 ${fmt(170 + r2)} 144 A ${r2s} ${r2s} 0 1 1 ${fmt(170 - r2)} 144 Z`
      );
    }
    case 'crystal': {
      const t = clamp01(Math.max(b, m) * 1.15);
      const r = 19 + t * 2;
      const cx1 = 66 + t * 18.16;
      const cy1 = 128 - t * 43.84;
      const cx3 = 190 - t * 18.16;
      const cy3 = 128 + t * 43.84;
      return (
        `${crystalCapsulePath(cx1, cy1, m * 31.11, r)} ` +
        `${crystalCapsulePath(128, 128, b * 62.22, r)} ` +
        `${crystalCapsulePath(cx3, cy3, m * 31.11, r)}`
      );
    }
  }
}

interface BeatEntry {
  wantActive: boolean;
  canDecay: boolean;
}

const activeEntries = new Set<BeatEntry>();
const beatListeners = new Set<() => void>();
let rafId: number | null = null;
let smoothBass = 0;
let smoothMid = 0;
let currentSnapshot: BeatLevels = IDLE_LEVELS;

function subscribeBeatLevels(cb: () => void): () => void {
  beatListeners.add(cb);
  return () => beatListeners.delete(cb);
}

function getBeatLevelsSnapshot(): BeatLevels {
  return currentSnapshot;
}

function publishSnapshot(next: BeatLevels): void {
  if (
    next.bass === currentSnapshot.bass &&
    next.mid === currentSnapshot.mid &&
    next.active === currentSnapshot.active
  ) {
    return;
  }
  currentSnapshot = next;
  for (const cb of beatListeners) cb();
}

function stopBeatLoop(reset: boolean): void {
  if (rafId !== null && typeof cancelAnimationFrame === 'function') {
    cancelAnimationFrame(rafId);
  }
  rafId = null;
  if (reset) {
    smoothBass = 0;
    smoothMid = 0;
    publishSnapshot(IDLE_LEVELS);
  }
}

function stepBeatLoop(): void {
  rafId = null;
  let anyWantActive = false;
  let anyCanDecay = false;
  for (const entry of activeEntries) {
    if (entry.wantActive) anyWantActive = true;
    if (entry.canDecay) anyCanDecay = true;
  }

  if (!anyWantActive && (!anyCanDecay || (smoothBass <= 0.005 && smoothMid <= 0.005))) {
    stopBeatLoop(true);
    return;
  }

  const bands = anyWantActive ? readAudioBeatBands() : null;
  const targetBass = bands ? bands.bass : 0;
  const targetMid = bands ? bands.mid : 0;

  smoothBass += (targetBass - smoothBass) * (targetBass > smoothBass ? 0.55 : 0.16);
  smoothMid += (targetMid - smoothMid) * (targetMid > smoothMid ? 0.55 : 0.16);

  if (!anyWantActive && smoothBass <= 0.005 && smoothMid <= 0.005) {
    stopBeatLoop(true);
    return;
  }

  publishSnapshot({
    bass: Math.round(smoothBass * 1000) / 1000,
    mid: Math.round(smoothMid * 1000) / 1000,
    active: anyWantActive,
  });

  if (typeof requestAnimationFrame === 'function') {
    rafId = requestAnimationFrame(stepBeatLoop);
  }
}

function syncBeatRunner(): void {
  let anyWantActive = false;
  let anyCanDecay = false;
  for (const entry of activeEntries) {
    if (entry.wantActive) anyWantActive = true;
    if (entry.canDecay) anyCanDecay = true;
  }

  if (anyWantActive || (anyCanDecay && (smoothBass > 0.005 || smoothMid > 0.005))) {
    if (rafId === null && typeof requestAnimationFrame === 'function') {
      rafId = requestAnimationFrame(stepBeatLoop);
    }
  } else {
    stopBeatLoop(true);
  }
}

function readDocumentVisible(): boolean {
  if (typeof document === 'undefined') return true;
  return document.visibilityState === 'visible';
}

function subscribeVisibility(cb: () => void): () => void {
  if (typeof document === 'undefined' || typeof document.addEventListener !== 'function') {
    return () => {};
  }
  document.addEventListener('visibilitychange', cb);
  return () => document.removeEventListener('visibilitychange', cb);
}

export function useBeatLevels(active = true): BeatLevels {
  const enabled = useBeatIconEnabled();
  const playing = useListen(
    (s) => !!s.pending || (!!s.track && (s.phase === 'playing' || s.phase === 'resolving' || s.phase === 'loading')),
  );
  const visible = useSyncExternalStore(subscribeVisibility, readDocumentVisible, () => true);
  const canDecay = active && enabled && visible;
  const wantActive = canDecay && playing;
  const levels = useSyncExternalStore(subscribeBeatLevels, getBeatLevelsSnapshot, () => IDLE_LEVELS);

  useEffect(() => {
    if (!canDecay) return;
    const entry: BeatEntry = { wantActive, canDecay };
    activeEntries.add(entry);
    syncBeatRunner();
    return () => {
      activeEntries.delete(entry);
      syncBeatRunner();
    };
  }, [canDecay, wantActive]);

  return canDecay ? levels : IDLE_LEVELS;
}

export function useWindowsBeatSync(accentHex: string, uid?: number): void {
  const localIconId = useAppIcon();
  const beatEnabled = useBeatIconEnabled();
  const isPlaying = useListen(
    (s) => !!s.pending || (!!s.track && (s.phase === 'playing' || s.phase === 'resolving' || s.phase === 'loading')),
  );
  useSyncExternalStore(
    subscribeFaviconSource,
    () => {
      const st = getEffectiveIconState(uid, localIconId);
      return st.custom ? `custom:${st.custom.id}` : st.builtin;
    },
    () => DEFAULT_APP_ICON,
  );
  const { builtin, custom } = getEffectiveIconState(uid, localIconId);

  useEffect(() => {
    if (!isNativeWindows() || typeof window === 'undefined') return;
    if (!beatEnabled || !isPlaying) return;

    const iconKey = custom ? `custom:${custom.id}` : builtin;
    let sBass = 0;
    let sMid = 0;
    let lastSentBass = -1;
    let lastSentMid = -1;

    const tick = () => {
      const bands = readAudioBeatBands();
      const tBass = bands ? bands.bass : 0;
      const tMid = bands ? bands.mid : 0;
      sBass += (tBass - sBass) * (tBass > sBass ? 0.65 : 0.25);
      sMid += (tMid - sMid) * (tMid > sMid ? 0.65 : 0.25);
      const qBass = Math.round(sBass * 100) / 100;
      const qMid = Math.round(sMid * 100) / 100;
      if (Math.abs(qBass - lastSentBass) >= 0.02 || Math.abs(qMid - lastSentMid) >= 0.02) {
        lastSentBass = qBass;
        lastSentMid = qMid;
        postWindowsCommand('setBeatLevels', {
          bass: qBass,
          mid: qMid,
          active: true,
          icon: iconKey,
          accent: accentHex,
        });
      }
    };

    tick();
    const timer = globalThis.setInterval(tick, 70);
    return () => {
      globalThis.clearInterval(timer);
      postWindowsCommand('setBeatLevels', {
        bass: 0,
        mid: 0,
        active: false,
        icon: iconKey,
        accent: accentHex,
      });
    };
  }, [accentHex, beatEnabled, builtin, custom, isPlaying]);
}
