import { useSyncExternalStore } from 'react';
import type { ReportReason } from '../api/types';

export interface ReportTarget {
  track_id: number;
  title: string;
  artist?: string;
  defaultReason?: ReportReason;
}

let current: ReportTarget | null = null;
const listeners = new Set<() => void>();

function emit() {
  for (const fn of listeners) fn();
}

export function openReportTrack(target: ReportTarget): void {
  current = target;
  emit();
}

export function closeReportTrack(): void {
  if (!current) return;
  current = null;
  emit();
}

export function useReportTrack(): ReportTarget | null {
  return useSyncExternalStore(
    (cb) => {
      listeners.add(cb);
      return () => listeners.delete(cb);
    },
    () => current,
  );
}
