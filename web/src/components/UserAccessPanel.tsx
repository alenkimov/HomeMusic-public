import { useState } from 'react';
import { api } from '../api/client';
import type { AdminUserDetailOut, UserRole } from '../api/types';
import { effectiveRole, ROLE_FULL_LABELS } from '../lib/permissions';
import { useHubQuery } from '../lib/query';
import { forgetSnapshots, queryClient } from '../lib/queryClient';
import { qk } from '../lib/queryKeys';
import { useSession } from '../lib/session';
import { attempt, confirmDialog, toast } from '../lib/ui';
import { QuotaMetersList } from './QuotaMeters';
import { Button, ChoicePills, ErrorState, Notice, Sheet, SwitchVisual, cx } from './ui';
import { SettingsCardsSkeleton } from './Skeletons';

export type ParsedQuota = { ok: true; value: number | null } | { ok: false };

/** Parse an integer quota input (`quota_tracks`, `quota_upload_files`). Empty string clears override (`null`). */
export function parseIntQuota(raw: string, max: number): ParsedQuota {
  return parseRangeIntQuota(raw, 0, max);
}

/** Parse a bounded integer quota input (e.g. `quota_tg_share_tracks` in `5..100`). Empty string clears override (`null`). */
export function parseRangeIntQuota(raw: string, min: number, max: number): ParsedQuota {
  const trimmed = raw.trim();
  if (!trimmed) return { ok: true, value: null };
  if (!/^\d+$/.test(trimmed)) return { ok: false };
  const n = Number(trimmed);
  if (!Number.isSafeInteger(n) || n < min || n > max) return { ok: false };
  return { ok: true, value: n };
}

/** Parse a float GB quota input (`quota_download_gb`, `quota_upload_gb`). Preserves decimals like `0.5` or `1.5`. */
export function parseFloatQuota(raw: string, max: number): ParsedQuota {
  const trimmed = raw.trim().replace(',', '.');
  if (!trimmed) return { ok: true, value: null };
  if (!/^\d+(\.\d+)?$/.test(trimmed)) return { ok: false };
  const n = Number(trimmed);
  if (!Number.isFinite(n) || n < 0 || n > max) return { ok: false };
  return { ok: true, value: Math.round(n * 100) / 100 };
}

function syncUserCaches(userId: number, updated: AdminUserDetailOut) {
  queryClient.setQueryData(qk.system.adminUser(userId), updated);
  forgetSnapshots(['social:users', 'social:map']);
  void queryClient.invalidateQueries({ queryKey: qk.social.users() });
  void queryClient.invalidateQueries({ queryKey: qk.social.profile(userId) });
  void queryClient.invalidateQueries({ queryKey: qk.social.profile('me') });
  void queryClient.invalidateQueries({ queryKey: qk.system.adminUsers() });
}

interface QuotaDraft {
  tracks: string;
  dlGb: string;
  upGb: string;
  upFiles: string;
  tgTracks: string;
}

type QuotasPayload = {
  quota_tracks: number | null;
  quota_download_gb: number | null;
  quota_upload_gb: number | null;
  quota_upload_files: number | null;
  quota_tg_share_tracks: number | null;
};

function draftFromOverrides(ov: NonNullable<AdminUserDetailOut['quotas']>['overrides'] | undefined): QuotaDraft {
  return {
    tracks: ov?.quota_tracks != null ? String(ov.quota_tracks) : '',
    dlGb: ov?.quota_download_gb != null ? String(ov.quota_download_gb) : '',
    upGb: ov?.quota_upload_gb != null ? String(ov.quota_upload_gb) : '',
    upFiles: ov?.quota_upload_files != null ? String(ov.quota_upload_files) : '',
    tgTracks: ov?.quota_tg_share_tracks != null ? String(ov.quota_tg_share_tracks) : '',
  };
}

function draftsEqual(a: QuotaDraft, b: QuotaDraft): boolean {
  return (
    a.tracks === b.tracks &&
    a.dlGb === b.dlGb &&
    a.upGb === b.upGb &&
    a.upFiles === b.upFiles &&
    a.tgTracks === b.tgTracks
  );
}

function parseQuotaDraft(draft: QuotaDraft): QuotasPayload | null {
  const tracks = parseIntQuota(draft.tracks, 500_000);
  const dlGb = parseFloatQuota(draft.dlGb, 5000);
  const upGb = parseFloatQuota(draft.upGb, 1000);
  const upFiles = parseIntQuota(draft.upFiles, 100_000);
  const tgTracks = parseRangeIntQuota(draft.tgTracks, 5, 100);
  if (!tracks.ok || !dlGb.ok || !upGb.ok || !upFiles.ok || !tgTracks.ok) {
    return null;
  }
  return {
    quota_tracks: tracks.value,
    quota_download_gb: dlGb.value,
    quota_upload_gb: upGb.value,
    quota_upload_files: upFiles.value,
    quota_tg_share_tracks: tgTracks.value,
  };
}

const QUOTA_PRESETS: ReadonlyArray<{ label: string; values: QuotaDraft }> = [
  {
    label: 'По умолчанию для роли',
    values: { tracks: '', dlGb: '', upGb: '', upFiles: '', tgTracks: '' },
  },
  {
    label: 'Без лимитов',
    values: { tracks: '0', dlGb: '0', upGb: '0', upFiles: '0', tgTracks: '100' },
  },
  {
    label: 'Гость',
    values: { tracks: '500', dlGb: '5', upGb: '1', upFiles: '100', tgTracks: '10' },
  },
];

function ModeratorPermList({
  specs,
  perms,
  onToggle,
}: {
  specs: NonNullable<AdminUserDetailOut['available_permissions']>;
  perms: string[];
  onToggle: (key: string) => void;
}) {
  return (
    <div className="border-t border-line/50 pt-3.5">
      <div className="mb-1.5 flex items-center justify-between">
        <span className="text-[13px] font-semibold tracking-tight text-accent">Права модератора</span>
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
                onClick={() => onToggle(sp.key)}
                className="flex w-full items-center gap-3 py-2.5 text-left transition hover:opacity-90"
              >
                <span className="min-w-0 flex-1">
                  <span className="block text-sm font-medium">{sp.title}</span>
                  <span className="block text-xs text-muted">{sp.description}</span>
                </span>
                <SwitchVisual checked={on} />
              </button>
            </li>
          );
        })}
      </ul>
    </div>
  );
}

function QuotaOverrideFields({
  draft,
  tgLimit,
  onChange,
  onApplyPreset,
}: {
  draft: QuotaDraft;
  tgLimit: number;
  onChange: (patch: Partial<QuotaDraft>) => void;
  onApplyPreset: (values: QuotaDraft) => void;
}) {
  return (
    <div className="space-y-2.5 pt-1 text-xs">
      <div className="flex flex-wrap gap-1.5">
        {QUOTA_PRESETS.map((preset) => (
          <Button
            key={preset.label}
            type="button"
            variant="secondary"
            small
            onClick={() => onApplyPreset(preset.values)}
          >
            {preset.label}
          </Button>
        ))}
      </div>
      <div className="grid grid-cols-2 gap-2.5">
        <label className="space-y-1">
          <span className="block text-muted">Треков (0 = безлимит)</span>
          <input
            type="number"
            min={0}
            step={1}
            className="input h-9 text-sm"
            placeholder="по умолчанию"
            value={draft.tracks}
            onChange={(e) => onChange({ tracks: e.target.value })}
          />
        </label>
        <label className="space-y-1">
          <span className="block text-muted">Скачиваний (ГБ)</span>
          <input
            type="number"
            min={0}
            step="any"
            className="input h-9 text-sm"
            placeholder="по умолчанию"
            value={draft.dlGb}
            onChange={(e) => onChange({ dlGb: e.target.value })}
          />
        </label>
        <label className="space-y-1">
          <span className="block text-muted">Свои загрузки (ГБ)</span>
          <input
            type="number"
            min={0}
            step="any"
            className="input h-9 text-sm"
            placeholder="по умолчанию"
            value={draft.upGb}
            onChange={(e) => onChange({ upGb: e.target.value })}
          />
        </label>
        <label className="space-y-1">
          <span className="block text-muted">Свои загрузки (файлов)</span>
          <input
            type="number"
            min={0}
            step={1}
            className="input h-9 text-sm"
            placeholder="по умолчанию"
            value={draft.upFiles}
            onChange={(e) => onChange({ upFiles: e.target.value })}
          />
        </label>
        <label className="col-span-2 space-y-1">
          <span className="block text-muted">Отправка в Telegram за раз (5–100 треков, сейчас {tgLimit})</span>
          <input
            type="number"
            min={5}
            max={100}
            step={1}
            className="input h-9 text-sm"
            placeholder="по умолчанию для роли"
            value={draft.tgTracks}
            onChange={(e) => onChange({ tgTracks: e.target.value })}
          />
        </label>
      </div>
    </div>
  );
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
  const [savedDraft, setSavedDraft] = useState<QuotaDraft>(() => draftFromOverrides(u.quotas?.overrides));
  const [draft, setDraft] = useState<QuotaDraft>(() => draftFromOverrides(u.quotas?.overrides));
  const [saving, setSaving] = useState(false);

  const specs = u.available_permissions ?? [];
  const quotasDirty = !draftsEqual(draft, savedDraft);

  const handleRoleChange = (nextRole: UserRole) => {
    setRole(nextRole);
    if (nextRole === 'moderator' && perms.length === 0 && specs.length > 0) {
      setPerms(specs.filter((sp) => sp.default_for_moderator).map((sp) => sp.key));
    }
  };

  const togglePerm = (key: string) => {
    setPerms((prev) => (prev.includes(key) ? prev.filter((k) => k !== key) : [...prev, key]));
  };

  const patchDraft = (patch: Partial<QuotaDraft>) => setDraft((prev) => ({ ...prev, ...patch }));

  const saveAccess = async () => {
    if (u.id == null) return;
    let quotasPayload: QuotasPayload | null = null;
    if (editQuotas || quotasDirty) {
      quotasPayload = parseQuotaDraft(draft);
      if (!quotasPayload) {
        setEditQuotas(true);
        toast('Проверьте значения лимитов: в Telegram допустимо от 5 до 100 треков, остальные числа неотрицательные', 'error');
        return;
      }
    }

    setSaving(true);
    const updated = await attempt(
      () =>
        api.adminSetUserAccess(u.id!, {
          role,
          permissions: role === 'moderator' ? perms : null,
          quotas: quotasPayload,
        }),
      'Права и квоты сохранены',
    );
    setSaving(false);
    if (updated) {
      setRole(effectiveRole(updated));
      setPerms([...(updated.permissions ?? [])]);
      const nextDraft = draftFromOverrides(updated.quotas?.overrides);
      setSavedDraft(nextDraft);
      setDraft(nextDraft);
      syncUserCaches(u.id, updated);
      if (isSelf) {
        void queryClient.invalidateQueries({ queryKey: qk.system.telegram() });
        void refreshSession();
      }
      onUpdated?.(updated);
    }
  };

  const q = u.quotas;

  return (
    <div className={cx('space-y-4', !compact && 'rounded-2xl border border-line/60 bg-surface/80 p-4 sm:p-5')}>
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
          <ChoicePills<UserRole>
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

      {role === 'moderator' && !isSelf && specs.length > 0 && (
        <ModeratorPermList specs={specs} perms={perms} onToggle={togglePerm} />
      )}

      {q && (
        <div className="space-y-3 border-t border-line/50 pt-3.5">
          <div className="flex items-center justify-between gap-2">
            <span className="text-[13px] font-semibold tracking-tight text-muted">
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
            <QuotaOverrideFields
              draft={draft}
              tgLimit={q.tg_share_tracks_limit ?? 10}
              onChange={patchDraft}
              onApplyPreset={setDraft}
            />
          )}
        </div>
      )}

      {(!isSelf || editQuotas || quotasDirty) && (
        <div className="flex justify-end pt-1">
          <Button variant="primary" small busy={saving} onClick={() => void saveAccess()}>
            Сохранить изменения
          </Button>
        </div>
      )}

      {u.id != null && !isSelf && <AdminPasswordResetBlock userId={u.id} username={u.username} />}
    </div>
  );
}

function AdminPasswordResetBlock({ userId, username }: { userId: number; username: string }) {
  const [busy, setBusy] = useState(false);
  const [tempPassword, setTempPassword] = useState<string | null>(null);

  const resetPassword = async () => {
    const ok = await confirmDialog({
      title: `Сбросить пароль для «${username}»?`,
      body: 'Будет создан новый временный пароль, а активные сессии пользователя на других устройствах завершатся.',
      okLabel: 'Сбросить пароль',
      danger: true,
    });
    if (!ok) return;
    setBusy(true);
    const out = await attempt(() => api.adminResetUserPassword(userId), 'Временный пароль создан');
    setBusy(false);
    if (out) setTempPassword(out.temporary_password);
  };

  const copyPassword = async () => {
    if (!tempPassword) return;
    try {
      await navigator.clipboard.writeText(tempPassword);
      toast('Пароль скопирован', 'success');
    } catch (e) {
      console.debug('clipboard write failed', e);
      toast('Не удалось скопировать — выделите пароль вручную', 'info');
    }
  };

  return (
    <div className="space-y-2.5 border-t border-line/50 pt-3.5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <div className="text-sm font-semibold">Пароль аккаунта</div>
          <div className="text-xs text-muted">Если пользователь забыл пароль и не привязал почту или Telegram</div>
        </div>
        <Button type="button" variant="danger" small icon="key" busy={busy} onClick={() => void resetPassword()}>
          Сбросить пароль
        </Button>
      </div>
      {tempPassword && (
        <Notice kind="info">
          <div className="space-y-2">
            <p className="text-xs font-medium text-fg">
              Временный пароль для «{username}» — передайте его пользователю:
            </p>
            <div className="flex flex-wrap items-center gap-2">
              <code className="select-text rounded-lg bg-bg/80 px-2.5 py-1.5 font-mono text-sm font-semibold tracking-wide text-fg">
                {tempPassword}
              </code>
              <Button type="button" small icon="copy" variant="secondary" onClick={() => void copyPassword()}>
                Скопировать
              </Button>
            </div>
            <p className="text-xs text-muted">
              После входа пользователь сможет сменить его на свой в разделе «Безопасность».
            </p>
          </div>
        </Notice>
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
        <SettingsCardsSkeleton cards={3} />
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
