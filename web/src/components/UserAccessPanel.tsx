import { useState } from 'react';
import { api } from '../api/client';
import type { AdminUserDetailOut, UserRole } from '../api/types';
import { effectiveRole, ROLE_FULL_LABELS } from '../lib/permissions';
import { useHubQuery } from '../lib/query';
import { forgetSnapshots, queryClient } from '../lib/queryClient';
import { qk } from '../lib/queryKeys';
import { useSession } from '../lib/session';
import { attempt } from '../lib/ui';
import { QuotaMetersList } from './QuotaMeters';
import { Button, ErrorState, Segmented, Sheet, SkeletonRows, cx } from './ui';

function syncUserCaches(userId: number, updated: AdminUserDetailOut) {
  queryClient.setQueryData(qk.system.adminUser(userId), updated);
  forgetSnapshots(['social:users', 'social:map']);
  void queryClient.invalidateQueries({ queryKey: qk.social.users() });
  void queryClient.invalidateQueries({ queryKey: qk.social.profile(userId) });
  void queryClient.invalidateQueries({ queryKey: qk.social.profile('me') });
  void queryClient.invalidateQueries({ queryKey: qk.system.adminUsers() });
}

/**
 * Reusable Role + Telegram-style Moderator Permission Switches + Immich Quota editor
 * (inspired by `seerr` `PermissionEdit`, `element-web` member inspector, and `immich` quotas).
 */
export function UserAccessEditor({
  u,
  onUpdated,
  compact,
}: {
  u: AdminUserDetailOut;
  onUpdated?: (next: AdminUserDetailOut) => void;
  compact?: boolean;
}) {
  const { me, refresh: refreshSession } = useSession();
  const isSelf = u.id === me.id;
  const [role, setRole] = useState<UserRole>(effectiveRole(u));
  const [perms, setPerms] = useState<string[]>(() => [...(u.permissions ?? [])]);
  const [editQuotas, setEditQuotas] = useState(false);
  const [qTracks, setQTracks] = useState(() => (u.quotas?.overrides.quota_tracks != null ? String(u.quotas.overrides.quota_tracks) : ''));
  const [qDlGb, setQDlGb] = useState(() => (u.quotas?.overrides.quota_download_gb != null ? String(u.quotas.overrides.quota_download_gb) : ''));
  const [qUpGb, setQUpGb] = useState(() => (u.quotas?.overrides.quota_upload_gb != null ? String(u.quotas.overrides.quota_upload_gb) : ''));
  const [qUpFiles, setQUpFiles] = useState(() => (u.quotas?.overrides.quota_upload_files != null ? String(u.quotas.overrides.quota_upload_files) : ''));
  const [saving, setSaving] = useState(false);

  const specs = u.available_permissions ?? [];

  const handleRoleChange = (nextRole: UserRole) => {
    setRole(nextRole);
    if (nextRole === 'moderator' && perms.length === 0 && specs.length > 0) {
      setPerms(specs.filter((sp) => sp.default_for_moderator).map((sp) => sp.key));
    }
  };

  const togglePerm = (key: string) => {
    setPerms((prev) => (prev.includes(key) ? prev.filter((k) => k !== key) : [...prev, key]));
  };

  const parseQuota = (raw: string): number | null => {
    const trimmed = raw.trim();
    if (!trimmed) return null;
    const n = Number(trimmed);
    return Number.isFinite(n) && n >= 0 ? Math.floor(n) : null;
  };

  const saveAccess = async () => {
    if (u.id == null) return;
    setSaving(true);
    const updated = await attempt(
      () =>
        api.adminSetUserAccess(u.id!, {
          role,
          permissions: role === 'moderator' ? perms : null,
          quotas: editQuotas
            ? {
                quota_tracks: parseQuota(qTracks),
                quota_download_gb: parseQuota(qDlGb),
                quota_upload_gb: parseQuota(qUpGb),
                quota_upload_files: parseQuota(qUpFiles),
              }
            : null,
        }),
      'Права и квоты сохранены',
    );
    setSaving(false);
    if (updated) {
      setRole(effectiveRole(updated));
      setPerms([...(updated.permissions ?? [])]);
      syncUserCaches(u.id, updated);
      if (isSelf) void refreshSession();
      onUpdated?.(updated);
    }
  };

  const q = u.quotas;

  return (
    <div className={cx('space-y-4', !compact && 'rounded-2xl border border-line/60 bg-surface/80 p-4 sm:p-5')}>
      {/* Role selector */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <div className="text-sm font-semibold">Роль в сервисе</div>
          <div className="text-xs text-muted">
            {isSelf
              ? `${ROLE_FULL_LABELS[effectiveRole(u)]} (это вы — снять роль с себя нельзя)`
              : role === 'admin'
                ? 'Полный доступ ко всем настройкам и управлению сервером'
                : role === 'moderator'
                  ? 'Гибкий набор прав, выбранный ниже'
                  : 'Обычный слушатель со стандартными лимитами'}
          </div>
        </div>
        {!isSelf && (
          <Segmented<UserRole>
            label="Роль пользователя"
            value={role}
            onChange={handleRoleChange}
            options={[
              { value: 'user', label: 'Участник' },
              { value: 'moderator', label: 'Модератор' },
              { value: 'admin', label: 'Админ' },
            ]}
          />
        )}
      </div>

      {/* Telegram-style granular moderator switches */}
      {role === 'moderator' && !isSelf && specs.length > 0 && (
        <div className="border-t border-line/50 pt-3.5">
          <div className="mb-1.5 flex items-center justify-between">
            <span className="text-xs font-semibold uppercase tracking-wider text-accent">
              Права модератора
            </span>
            <span className="text-xs tabular-nums text-muted">
              {perms.length} из {specs.length}
            </span>
          </div>
          <ul className="divide-y divide-line/40">
            {specs.map((sp) => {
              const on = perms.includes(sp.key);
              return (
                <li key={sp.key}>
                  <button
                    type="button"
                    role="switch"
                    aria-checked={on}
                    onClick={() => togglePerm(sp.key)}
                    className="flex w-full items-center gap-3 py-2.5 text-left transition hover:opacity-90"
                  >
                    <span className="min-w-0 flex-1">
                      <span className="block text-sm font-medium">{sp.title}</span>
                      <span className="block text-xs text-muted">{sp.description}</span>
                    </span>
                    <span className={cx('relative h-6 w-10 shrink-0 rounded-full transition-colors', on ? 'bg-accent' : 'bg-fg/20')}>
                      <span className={cx('absolute top-0.5 h-5 w-5 rounded-full bg-bg transition-[left]', on ? 'left-[18px]' : 'left-0.5')} />
                    </span>
                  </button>
                </li>
              );
            })}
          </ul>
        </div>
      )}

      {/* Immich-style Quota bars & optional overrides */}
      {q && (
        <div className="space-y-3 border-t border-line/50 pt-3.5">
          <div className="flex items-center justify-between gap-2">
            <span className="text-xs font-semibold uppercase tracking-wider text-muted">
              Квоты и хранилище
            </span>
            <button
              type="button"
              onClick={() => setEditQuotas((v) => !v)}
              className="text-xs font-semibold text-accent hover:underline"
            >
              {editQuotas ? 'Скрыть лимиты' : 'Изменить лимиты'}
            </button>
          </div>
          <QuotaMetersList q={q} compact />
          {editQuotas && (
            <div className="grid grid-cols-2 gap-2.5 pt-1 text-xs">
              <label className="space-y-1">
                <span className="block text-muted">Треков (0 = безлимит)</span>
                <input
                  type="number"
                  min={0}
                  className="input h-9 text-sm"
                  placeholder="по умолчанию"
                  value={qTracks}
                  onChange={(e) => setQTracks(e.target.value)}
                />
              </label>
              <label className="space-y-1">
                <span className="block text-muted">Скачиваний (ГБ)</span>
                <input
                  type="number"
                  min={0}
                  className="input h-9 text-sm"
                  placeholder="по умолчанию"
                  value={qDlGb}
                  onChange={(e) => setQDlGb(e.target.value)}
                />
              </label>
              <label className="space-y-1">
                <span className="block text-muted">Свои загрузки (ГБ)</span>
                <input
                  type="number"
                  min={0}
                  className="input h-9 text-sm"
                  placeholder="по умолчанию"
                  value={qUpGb}
                  onChange={(e) => setQUpGb(e.target.value)}
                />
              </label>
              <label className="space-y-1">
                <span className="block text-muted">Свои загрузки (файлов)</span>
                <input
                  type="number"
                  min={0}
                  className="input h-9 text-sm"
                  placeholder="по умолчанию"
                  value={qUpFiles}
                  onChange={(e) => setQUpFiles(e.target.value)}
                />
              </label>
            </div>
          )}
        </div>
      )}

      {(!isSelf || editQuotas) && (
        <div className="flex justify-end pt-1">
          <Button variant="primary" small busy={saving} onClick={() => void saveAccess()}>
            Сохранить изменения
          </Button>
        </div>
      )}
    </div>
  );
}

/**
 * Instant 1-click admin drawer/sheet for editing any user's role, Telegram permissions, and quotas
 * directly from `/users` or `/user/:id` without losing context.
 */
export function UserAccessSheet({
  userId,
  username,
  onClose,
  onUpdated,
}: {
  userId: number | null;
  username?: string;
  onClose: () => void;
  onUpdated?: (next: AdminUserDetailOut) => void;
}) {
  const res = useHubQuery({
    queryKey: userId != null ? qk.system.adminUser(userId) : ['system', 'admin-user', 'none'],
    queryFn: (s) => api.adminUser(userId!, s),
    enabled: userId != null,
  });

  return (
    <Sheet
      open={userId != null}
      onClose={onClose}
      wide
      title={username ? `Права и квоты — ${username}` : 'Права и квоты'}
    >
      {res.loading && !res.data ? (
        <SkeletonRows n={4} />
      ) : res.error || !res.data ? (
        <ErrorState text={res.error ?? 'Не удалось загрузить пользователя'} onRetry={() => res.reload()} />
      ) : (
        <UserAccessEditor
          key={res.data.id ?? 'none'}
          u={res.data}
          compact
          onUpdated={(next) => {
            res.setData(next);
            onUpdated?.(next);
            onClose();
          }}
        />
      )}
    </Sheet>
  );
}
