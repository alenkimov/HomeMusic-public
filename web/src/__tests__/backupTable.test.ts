import { describe, expect, it } from 'vitest';
import type { BackupOut } from '../api/types';
import { backupHealthBadge, fmtBackupStamp, fmtNbspSize } from '../components/BackupDialogs';
import {
  filterVisibleColumns,
  nextSortState,
  sortTableRows,
  type DataColumn,
} from '../components/DataTable';
import { hasBrand } from '../components/BrandIcon';
import { serviceName } from '../components/ServiceBadge';

interface SampleRow {
  id: string;
  name: string;
  size: number;
  hash: string;
}

const sampleCols: DataColumn<SampleRow>[] = [
  { id: 'name', header: 'Копия', cannotHide: true, sortValue: (r) => r.name, render: (r) => r.name },
  { id: 'size', header: 'Размер', hideBelowPx: 600, sortValue: (r) => r.size, render: (r) => r.size },
  { id: 'hash', header: 'SHA-256', defaultHidden: true, sortValue: (r) => r.hash, render: (r) => r.hash },
];

function makeBackup(overrides: Partial<BackupOut> = {}): BackupOut {
  return {
    configured: true,
    credentials_source: 'ui',
    masked_client_id: '123456…cdef.apps.googleusercontent.com',
    connected: true,
    email: 'admin@example.com',
    running: false,
    last_ok: '2026-12-24T04:00:00',
    last_try: '2026-12-24T04:00:00',
    error: null,
    stale: false,
    last_verified_at: '2026-12-24T04:01:00',
    verify_ok: true,
    verify_error: null,
    verified_id: '2026-12-24',
    copies: [
      {
        id: '2026-12-24',
        day: '2026-12-24',
        created_at: '2026-12-24T04:00:00',
        kind: 'scheduled',
        size: 14_800_000,
        locations: ['local', 'drive'],
        sha256: 'a'.repeat(64),
        verified_at: '2026-12-24T04:01:00',
        verify_ok: true,
        verify_error: null,
        tables: { tracks: 420, albums: 38 },
        files_count: 3,
      },
    ],
    files_count: 3,
    files_size: 25_000_000,
    drive_used: 1_500_000_000,
    drive_limit: 15_000_000_000,
    config_writable: false,
    pending: null,
    ...overrides,
  };
}

describe('Backup UI & DataTable standard (BK-08, DS-16, TL-13)', () => {
  it('registers official Google Drive brand icon and Russian name (DS-16)', () => {
    expect(hasBrand('googledrive')).toBe(true);
    expect(serviceName('googledrive')).toBe('Google Диск');
    expect(serviceName('Google Drive')).toBe('Google Диск');
  });

  it('cycles header sort asc -> desc -> none and sorts numbers & Russian text (TL-11)', () => {
    const s1 = nextSortState(null, 'size');
    expect(s1).toEqual({ colId: 'size', dir: 'asc' });
    const s2 = nextSortState(s1, 'size');
    expect(s2).toEqual({ colId: 'size', dir: 'desc' });
    expect(nextSortState(s2, 'size')).toBeNull();

    const rows: SampleRow[] = [
      { id: '2', name: 'Копия 10', size: 500, hash: 'b' },
      { id: '1', name: 'Копия 2', size: 1200, hash: 'a' },
    ];
    expect(sortTableRows(rows, sampleCols, { colId: 'size', dir: 'desc' }).map((r) => r.id)).toEqual(['1', '2']);
    expect(sortTableRows(rows, sampleCols, { colId: 'name', dir: 'asc' }).map((r) => r.id)).toEqual(['1', '2']);
  });

  it('keeps visible columns 1:1 with container width and defaultHidden state (TL-13)', () => {
    const defaultHidden = new Set(['hash']);
    expect(filterVisibleColumns(sampleCols, defaultHidden, 900).map((c) => c.id)).toEqual(['name', 'size']);
    expect(filterVisibleColumns(sampleCols, defaultHidden, 480).map((c) => c.id)).toEqual(['name']);
    expect(filterVisibleColumns(sampleCols, new Set(['name']), 900).map((c) => c.id)).toEqual([
      'name',
      'size',
      'hash',
    ]);
  });

  it('formats sizes and timestamps with non-breaking spaces and computes honest health badges', () => {
    expect(fmtNbspSize(15 * 1024 * 1024)).toContain('\u00A0');
    const stamp = fmtBackupStamp('2026-12-24T04:05:00');
    expect(stamp).toContain('2026');
    expect(stamp).not.toContain(' ');

    expect(backupHealthBadge(makeBackup())).toEqual({ label: 'Проверено · OK', tone: 'accent' });
    expect(backupHealthBadge(makeBackup({ verify_ok: false }))).toEqual({ label: 'Ошибка проверки', tone: 'danger' });
    expect(backupHealthBadge(makeBackup({ stale: true }))).toEqual({
      label: 'Устарело >\u00A048ч',
      tone: 'danger',
    });
  });
});
