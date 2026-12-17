import { TrackTitle } from '../components/TrackTitle';
import { useState, type ReactNode } from 'react';
import { api } from '../api/client';
import type { AdminUserDetailOut, UserRole } from '../api/types';
import { Button, ErrorState, Loading, PageHeader, ProgressBar, SectionTitle, Segmented, cx } from '../components/ui';
import { setQuery } from '../lib/insights';
import { effectiveRole, ROLE_FULL_LABELS } from '../lib/permissions';
import { Link, useRoute } from '../lib/router';
import { useSession } from '../lib/session';
import { attempt } from '../lib/ui';
import { ListeningTab } from './insights/Listening';
import { MapTab } from './insights/MapTab';
import { MixesTab, WavesTab } from './insights/Recs';
import { TasteTab } from './insights/Taste';
import { downloadStatusLabel, fmtDate, fmtUsd, fmtWhen, inputKindLabel, plural } from '../lib/format';
import { useHubQuery } from '../lib/query';
import { qk } from '../lib/queryKeys';
import { Stat, UserBadges } from './Admin';

const MONTHS = ['январь', 'февраль', 'март', 'апрель', 'май', 'июнь', 'июль', 'август', 'сентябрь', 'октябрь', 'ноябрь', 'декабрь'];

function monthLabel(m: string): string {
  const [y, mm] = m.split('-').map(Number);
  return `${MONTHS[mm - 1] ?? m} ${y}`;
}

const TABS = [
  { value: 'overview', label: 'Обзор' },
  { value: 'listening', label: 'Прослушивания' },
  { value: 'taste', label: 'Вкус' },
  { value: 'map', label: 'Карта' },
  { value: 'mixes', label: 'Миксы' },
  { value: 'waves', label: 'Волна' },
] as const;

type TabKey = (typeof TABS)[number]['value'];

const tabOf = (v: string | null): TabKey => TABS.find((t) => t.value === v)?.value ?? 'overview';

/** `/admin/user/:id?tab=…` — the user with tabs; the tab and its filters live in the address. */
export function AdminUserPage({ id }: { id: number }) {
  const res = useHubQuery({ queryKey: qk.system.adminUser(id), queryFn: (s) => api.adminUser(id, s) });
  const u = res.data;
  const tab = tabOf(useRoute().query.get('tab'));

  return (
    <div className="pb-6">
      <PageHeader title={u?.username ?? 'Пользователь'} back="/admin" sub={u?.name && u.name !== u.username ? u.name : undefined} toolbar={
        <div className="px-4 pb-3">
          <Segmented<TabKey> label="Разделы" value={tab} options={[...TABS]} onChange={(v) => setQuery({ tab: v === 'overview' ? null : v })} />
        </div>
      } />
      {tab === 'listening' ? (
        <ListeningTab userId={id} />
      ) : tab === 'taste' ? (
        <TasteTab userId={id} />
      ) : tab === 'map' ? (
        <MapTab userId={id} />
      ) : tab === 'mixes' ? (
        <MixesTab userId={id} />
      ) : tab === 'waves' ? (
        <WavesTab userId={id} />
      ) : res.loading ? (
        <Loading />
      ) : res.error || !u ? (
        <ErrorState text={res.error ?? 'Не найдено'} onRetry={() => res.reload()} />
      ) : (
        <OverviewTab u={u} onUpdated={(next) => res.setData(next)} />
      )}
    </div>
  );
}

function OverviewTab({ u, onUpdated }: { u: AdminUserDetailOut; onUpdated: (next: AdminUserDetailOut) => void }) {
  const { me } = useSession();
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
      () => api.adminSetUserAccess(u.id!, {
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
      onUpdated(updated);
    }
  };

  const q = u.quotas;

  return (
    <>
      <div className="flex flex-wrap items-center gap-1.5 px-4 pb-3">
        <UserBadges u={u} />
        {u.id != null && (
          <Link to={`/user/${u.id}`} className="ml-auto text-xs font-semibold text-accent hover:underline">
            Открыть профиль →
          </Link>
        )}
      </div>

      <div className="grid grid-cols-3 gap-2 px-4">
        <Stat value={fmtUsd(u.ai_cost_30d_usd)} label="ИИ за 30 дней" />
        <Stat value={fmtUsd(u.ai_cost_usd)} label="ИИ всего" />
        <Stat value={String(u.ai_requests)} label={plural(u.ai_requests, ['запрос к ИИ', 'запроса к ИИ', 'запросов к ИИ'])} />
        <Stat value={String(u.downloads_done)} label="скачано" />
        <Stat value={String(u.tracks_added)} label="в библиотеке" />
        <Stat value={String(u.uploads)} label="своих файлов" />
        <Stat value={u.starred_songs == null ? '—' : String(u.starred_songs)} label="♥ понравилось" />
        <Stat value={u.playlists == null ? '—' : String(u.playlists)} label="плейлистов" />
        {u.downloads_active > 0
          ? <Stat value={String(u.downloads_active)} label={u.downloads_failed ? `качается, ${u.downloads_failed} с ошибкой` : 'качается'} />
          : <Stat value={String(u.downloads_failed)} label="не скачалось" />}
      </div>

      {u.id != null && (
        <>
          <SectionTitle>Роль и права доступа</SectionTitle>
          <div className="mx-4 space-y-4 rounded-2xl bg-surface p-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="text-sm font-medium">Роль в сервисе</span>
              {isSelf ? (
                <span className="text-xs text-muted">Администратор (вы)</span>
              ) : (
                <Segmented<UserRole>
                  label="Роль пользователя"
                  value={role}
                  onChange={handleRoleChange}
                  options={[
                    { value: 'user', label: 'Пользователь' },
                    { value: 'moderator', label: 'Модератор' },
                    { value: 'admin', label: 'Админ' },
                  ]}
                />
              )}
            </div>

            {role === 'moderator' && !isSelf && specs.length > 0 && (
              <div className="space-y-1 border-t border-line/60 pt-3">
                <div className="pb-1.5 text-xs font-semibold uppercase tracking-wider text-accent">
                  Что может делать этот модератор?
                </div>
                <ul className="divide-y divide-line/50">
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

            {q && (
              <div className="space-y-3 border-t border-line/60 pt-3">
                <div className="flex items-center justify-between">
                  <span className="text-xs font-semibold uppercase tracking-wider text-muted">Квоты и место на диске</span>
                  <button
                    type="button"
                    onClick={() => setEditQuotas((v) => !v)}
                    className="text-xs font-semibold text-accent hover:underline"
                  >
                    {editQuotas ? 'Скрыть лимиты' : 'Настроить лимиты'}
                  </button>
                </div>
                <div className="space-y-2.5 text-xs">
                  <QuotaRow label="Треков в коллекции" used={q.tracks_used} limit={q.tracks_limit} unit="треков" />
                  <QuotaRow label="Скачано новых файлов" used={q.download_gb_used} limit={q.download_gb_limit} unit="ГБ" />
                  <QuotaRow label="Свои загрузки" used={q.upload_gb_used} limit={q.upload_gb_limit} unit="ГБ" extra={`${q.upload_files_used}${q.upload_files_limit ? ` / ${q.upload_files_limit}` : ''} шт.`} />
                </div>
                {editQuotas && (
                  <div className="grid grid-cols-2 gap-2.5 pt-1 text-xs">
                    <label className="space-y-1">
                      <span className="block text-muted">Лимит треков (0 = безлимит)</span>
                      <input type="number" min={0} className="input h-9 text-sm" placeholder="по умолчанию" value={qTracks} onChange={(e) => setQTracks(e.target.value)} />
                    </label>
                    <label className="space-y-1">
                      <span className="block text-muted">Лимит скачиваний (ГБ)</span>
                      <input type="number" min={0} className="input h-9 text-sm" placeholder="по умолчанию" value={qDlGb} onChange={(e) => setQDlGb(e.target.value)} />
                    </label>
                    <label className="space-y-1">
                      <span className="block text-muted">Лимит загрузок (ГБ)</span>
                      <input type="number" min={0} className="input h-9 text-sm" placeholder="по умолчанию" value={qUpGb} onChange={(e) => setQUpGb(e.target.value)} />
                    </label>
                    <label className="space-y-1">
                      <span className="block text-muted">Лимит загрузок (файлов)</span>
                      <input type="number" min={0} className="input h-9 text-sm" placeholder="по умолчанию" value={qUpFiles} onChange={(e) => setQUpFiles(e.target.value)} />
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
        </>
      )}

      <SectionTitle>Аккаунт</SectionTitle>
      <dl className="mx-4 overflow-hidden rounded-2xl bg-surface text-sm">
        <Row k="Роль" v={ROLE_FULL_LABELS[effectiveRole(u)]} />
        <Row k="Приглашение" v={u.invite_note ?? (u.email ? 'нет, по почте' : '—')} />
        {u.email && <Row k="Почта" v={u.email} />}
        <Row k="Аккаунт в Хабе с" v={fmtDate(u.created_at)} />
        <Row k="Последний раз в Хабе" v={fmtWhen(u.last_seen_at) || '—'} />
        <Row k="Последний раз в плеере" v={fmtWhen(u.player_seen_at) || '—'} />
        <Row k="Последний запрос к ИИ" v={fmtWhen(u.ai_last_at) || '—'} />
      </dl>

      {u.ai_months.length > 0 && (
        <>
          <SectionTitle>ИИ по месяцам</SectionTitle>
          <dl className="mx-4 overflow-hidden rounded-2xl bg-surface text-sm">
            {u.ai_months.map((m) => (
              <Row key={m.month} k={monthLabel(m.month)} v={`${fmtUsd(m.cost_usd)} · ${m.requests} ${plural(m.requests, ['запрос', 'запроса', 'запросов'])}`} />
            ))}
          </dl>
        </>
      )}

      {u.ai_recent.length > 0 && (
        <>
          <SectionTitle>Последние запросы к ИИ</SectionTitle>
          <ul className="mx-4 overflow-hidden rounded-2xl bg-surface text-sm">
            {u.ai_recent.map((r, i) => (
              <li key={i} className="flex min-h-12 items-center gap-3 border-b border-line/60 px-4 py-2 last:border-0">
                <span className="min-w-0 flex-1">
                  <span className="block">{inputKindLabel(r.kind)}</span>
                  <span className="block text-xs text-muted">
                    {fmtWhen(r.created_at)} · {(r.tokens_in + r.tokens_out).toLocaleString('ru-RU')} токенов
                  </span>
                </span>
                <span className="shrink-0 font-semibold">{fmtUsd(r.cost_usd)}</span>
              </li>
            ))}
          </ul>
        </>
      )}

      {u.recent_downloads.length > 0 && (
        <>
          <SectionTitle>Последние загрузки</SectionTitle>
          <ul className="mx-4 overflow-hidden rounded-2xl bg-surface text-sm">
            {u.recent_downloads.map((d, i) => (
              <li key={i} className="flex min-h-12 items-center gap-3 border-b border-line/60 px-4 py-2 last:border-0">
                <span className="min-w-0 flex-1">
                  <span className="block truncate"><TrackTitle title={d.title || '—'} track={d} /></span>
                  <span className="block truncate text-xs text-muted">
                    {d.artist} · {fmtWhen(d.created_at)}
                  </span>
                </span>
                <span className="shrink-0 text-xs text-muted">{downloadStatusLabel(d.status)}</span>
              </li>
            ))}
          </ul>
        </>
      )}
    </>
  );
}

function QuotaRow({ label, used, limit, unit, extra }: { label: string; used: number; limit: number; unit: string; extra?: string }) {
  const ratio = limit > 0 ? Math.min(1, used / limit) : 0;
  return (
    <div>
      <div className="flex items-center justify-between gap-2">
        <span className="text-muted">{label}</span>
        <span className="tabular-nums font-medium">
          {used} {limit > 0 ? `/ ${limit} ${unit}` : `${unit} (безлимит)`}
          {extra ? ` · ${extra}` : ''}
        </span>
      </div>
      {limit > 0 && <ProgressBar value={ratio} className="mt-1" label={label} />}
    </div>
  );
}

function Row({ k, v }: { k: ReactNode; v: ReactNode }) {
  return (
    <div className="flex min-h-11 items-center gap-3 border-b border-line/60 px-4 py-2 last:border-0">
      <dt className="flex-1 text-muted">{k}</dt>
      <dd className="min-w-0 truncate text-right">{v}</dd>
    </div>
  );
}
