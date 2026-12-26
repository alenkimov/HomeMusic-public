import { useSyncExternalStore } from 'react';
import { startupFacts } from './startup';

/** Local storage limit, owner binding, and deletion audit log («чёрный ящик») for offline audio (`lib/offline.ts`).
 *
 * Every deletion or storage-cap event is recorded with its exact cause so iOS WebKit evictions (`ios_evicted`) are
 * clearly distinguished from app-initiated cleanups (`sweep`, `user_drop`, `account_logout`, `account_switch`). */

export const OFFLINE_LIMITS_GB = [0, 2, 5, 10, 20, 50] as const;

const LIMIT_KEY = 'hm-offline-limit-gb';
const OWNER_KEY = 'hm-offline-owner-v1';
const AUDIT_KEY = 'hm-offline-audit-v1';
const MAX_AUDIT = 30;

export type OfflineAuditReason =
  | 'ios_evicted'
  | 'sweep'
  | 'user_drop'
  | 'account_logout'
  | 'account_switch'
  | 'quota_full'
  | 'limit_reached';

export interface OfflineAuditEvent {
  at: number;
  reason: OfflineAuditReason;
  count: number;
  detail?: string;
}

const AUDIT_LABELS: Record<OfflineAuditReason, string> = {
  ios_evicted: 'Браузер / iOS удалил файлы',
  sweep: 'Убрано при обновлении списка',
  user_drop: 'Удалено вручную',
  account_logout: 'Очищено при выходе из аккаунта',
  account_switch: 'Очищено при смене аккаунта',
  quota_full: 'Браузер упёрся в квоту памяти',
  limit_reached: 'Достигнут заданный лимит памяти',
};

export const auditReasonLabel = (reason: OfflineAuditReason): string => AUDIT_LABELS[reason];

let version = 0;
let cachedAudit: OfflineAuditEvent[] | null = null;
const subs = new Set<() => void>();
const limitChangeSubs = new Set<(gb: number) => void>();

const emit = () => {
  version++;
  subs.forEach((f) => f());
};

const subscribe = (cb: () => void) => {
  subs.add(cb);
  return () => void subs.delete(cb);
};

/** Configured cap for pinned offline lists in GB (`0` = no app-imposed cap, use browser quota). */
export function offlineLimitGb(): number {
  try {
    const raw = localStorage.getItem(LIMIT_KEY);
    if (raw !== null) {
      const v = Number(raw);
      if (Number.isFinite(v) && v >= 0) return v;
    }
  } catch { /* storage unavailable */ }
  return 0;
}

/** Configured cap in bytes, or `null` when unlimited. */
export function offlineLimitBytes(): number | null {
  const gb = offlineLimitGb();
  return gb > 0 ? gb * 2 ** 30 : null;
}

export function setOfflineLimitGb(gb: number) {
  const clean = Number.isFinite(gb) && gb >= 0 ? gb : 0;
  try {
    localStorage.setItem(LIMIT_KEY, String(clean));
  } catch { /* storage unavailable */ }
  emit();
  limitChangeSubs.forEach((f) => f(clean));
}

export function onOfflineLimitChanged(cb: (gb: number) => void): () => void {
  limitChangeSubs.add(cb);
  return () => void limitChangeSubs.delete(cb);
}

export function useOfflineLimitGb(): number {
  useSyncExternalStore(subscribe, () => version, () => 0);
  return offlineLimitGb();
}

// --- owner binding (prevents wiping offline cache on transient 401 session expiry) ---------------------------

export function getOfflineOwner(): number | null {
  try {
    const raw = localStorage.getItem(OWNER_KEY);
    if (raw == null) return null;
    const id = Number(raw);
    return Number.isInteger(id) && id > 0 ? id : null;
  } catch {
    return null;
  }
}

export function setOfflineOwner(accountId: number | null) {
  try {
    if (accountId != null && Number.isInteger(accountId) && accountId > 0) {
      localStorage.setItem(OWNER_KEY, String(accountId));
    } else {
      localStorage.removeItem(OWNER_KEY);
    }
  } catch { /* storage unavailable */ }
}

// --- deletion & eviction audit log ---------------------------------------------------------------------------

function readAudit(): OfflineAuditEvent[] {
  if (cachedAudit) return cachedAudit;
  try {
    const raw = localStorage.getItem(AUDIT_KEY);
    const parsed = raw ? (JSON.parse(raw) as unknown) : [];
    if (Array.isArray(parsed)) {
      cachedAudit = parsed.filter(
        (e): e is OfflineAuditEvent =>
          typeof e === 'object' && e !== null
          && typeof (e as OfflineAuditEvent).at === 'number'
          && typeof (e as OfflineAuditEvent).reason === 'string'
          && typeof (e as OfflineAuditEvent).count === 'number',
      ).slice(0, MAX_AUDIT);
      return cachedAudit;
    }
  } catch { /* storage unavailable or corrupted */ }
  cachedAudit = [];
  return cachedAudit;
}

export function getOfflineAudit(): OfflineAuditEvent[] {
  return readAudit();
}

export function recordOfflineEvent(reason: OfflineAuditReason, count: number, detail?: string) {
  const event: OfflineAuditEvent = { at: Date.now(), reason, count, ...(detail ? { detail } : {}) };
  const next = [event, ...readAudit()].slice(0, MAX_AUDIT);
  cachedAudit = next;
  try {
    localStorage.setItem(AUDIT_KEY, JSON.stringify(next));
  } catch { /* storage unavailable */ }
  emit();
  if (reason === 'ios_evicted' || reason === 'quota_full' || reason === 'account_switch' || (reason === 'sweep' && count >= 5)) {
    startupFacts({
      offline_audit: `${reason}:${count}${detail ? `:${detail}` : ''}`.slice(0, 120),
    });
  }
}

export function clearOfflineAudit() {
  cachedAudit = [];
  try {
    localStorage.removeItem(AUDIT_KEY);
  } catch { /* storage unavailable */ }
  emit();
}

export function useOfflineAudit(): OfflineAuditEvent[] {
  useSyncExternalStore(subscribe, () => version, () => 0);
  return readAudit();
}
