import { useMemo, useRef, useState, type ChangeEvent, type FormEvent, type ReactNode } from 'react';
import { api } from '../api/client';
import type { AdminUserDetailOut, PlaylistOut, UserProfileOut } from '../api/types';
import { Icon } from '../components/Icon';
import { UnderlineTabs, type UnderlineTabOption } from '../components/ProfileTabs';
import { QuotaMetersList } from '../components/QuotaMeters';
import { TasteEuler } from '../components/TasteEuler';
import { TrackTitle } from '../components/TrackTitle';
import {
  Badge,
  Button,
  Cover,
  ErrorState,
  IconButton,
  PageHeader,
  Segmented,
  Sheet,
  SkeletonRows,
  cx,
} from '../components/ui';
import { UserAccessEditor, UserAccessSheet } from '../components/UserAccessPanel';
import { downloadStatusLabel, fmtDate, fmtUsd, fmtWhen, inputKindLabel, plural, tracksWord } from '../lib/format';
import { imageUrl } from '../lib/img';
import { effectiveRole, ROLE_FULL_LABELS, ROLE_LABELS } from '../lib/permissions';
import { useHubQuery } from '../lib/query';
import { forgetSnapshots, queryClient } from '../lib/queryClient';
import { qk } from '../lib/queryKeys';
import { Link, navigate, ROUTE_EVENT, useRoute } from '../lib/router';
import { useSession } from '../lib/session';
import { attempt } from '../lib/ui';
import { ListeningTab } from './insights/Listening';
import { MapTab } from './insights/MapTab';
import { MixesTab, WavesTab } from './insights/Recs';
import { TasteTab } from './insights/Taste';

type ProfileTab = 'overview' | 'compat' | 'manage';
type ManageSub = 'access' | 'activity' | 'listening' | 'taste' | 'map' | 'mixes' | 'waves';

const MANAGE_SUBS: ReadonlyArray<{ value: ManageSub; label: string }> = [
  { value: 'access', label: 'Права и квоты' },
  { value: 'activity', label: 'Аккаунт и ИИ' },
  { value: 'listening', label: 'Прослушивания' },
  { value: 'taste', label: 'Вкус' },
  { value: 'map', label: 'Карта' },
  { value: 'mixes', label: 'Миксы' },
  { value: 'waves', label: 'Волна' },
];

const MONTHS = ['январь', 'февраль', 'март', 'апрель', 'май', 'июнь', 'июль', 'август', 'сентябрь', 'октябрь', 'ноябрь', 'декабрь'];

function monthLabel(m: string): string {
  const [y, mm] = m.split('-').map(Number);
  return `${MONTHS[mm - 1] ?? m} ${y}`;
}

function userHue(username: string): number {
  let h = 0;
  for (let i = 0; i < username.length; i++) h = (h * 31 + username.charCodeAt(i)) % 360;
  return h;
}

function ambientBannerStyle(username: string): string {
  const h = userHue(username);
  const h2 = (h + 44) % 360;
  return [
    `radial-gradient(ellipse 80% 90% at 18% 20%, hsl(${h} 58% 36% / 0.72), transparent 65%)`,
    `radial-gradient(ellipse 70% 80% at 84% 15%, hsl(${h2} 55% 28% / 0.65), transparent 68%)`,
    `linear-gradient(135deg, hsl(${h} 42% 16%) 0%, hsl(${h2} 45% 11%) 100%)`,
  ].join(', ');
}

function parseProfileTab(raw: string | null, isMe: boolean, canManage: boolean): ProfileTab {
  if (raw === 'compat' && !isMe) return 'compat';
  if (raw === 'manage' && canManage) return 'manage';
  return 'overview';
}

function parseManageSub(raw: string | null): ManageSub {
  return MANAGE_SUBS.find((s) => s.value === raw)?.value ?? 'access';
}

export function UserProfilePage({ id }: { id: number | 'me' }) {
  const { me, refresh: refreshSession } = useSession();
  const route = useRoute();
  const res = useHubQuery({
    queryKey: qk.social.profile(id),
    queryFn: (s) => api.userProfile(id, s),
  });
  const [editing, setEditing] = useState(false);
  const [quickAccessOpen, setQuickAccessOpen] = useState(false);
  const [savingPl, setSavingPl] = useState<string | null>(null);
  const u = res.data;

  const isMe = u ? u.is_me : id === 'me' || id === me.id;
  const canManage = me.is_admin;
  const tab = parseProfileTab(route.query.get('tab'), isMe, canManage);
  const sub = parseManageSub(route.query.get('sub'));

  const setProfileTab = (next: ProfileTab, nextSub?: ManageSub) => {
    const raw = window.location.hash.replace(/^#/, '') || '/';
    const qi = raw.indexOf('?');
    const path = qi >= 0 ? raw.slice(0, qi) : raw;
    const q = new URLSearchParams();
    if (next !== 'overview') q.set('tab', next);
    if (next === 'manage' && nextSub && nextSub !== 'access') q.set('sub', nextSub);
    const s = q.toString();
    window.history.replaceState(window.history.state, '', '#' + path + (s ? `?${s}` : ''));
    window.dispatchEvent(new Event(ROUTE_EVENT));
  };

  const tabs = useMemo<UnderlineTabOption<ProfileTab>[]>(() => {
    const list: UnderlineTabOption<ProfileTab>[] = [{ value: 'overview', label: 'Обзор' }];
    if (!isMe) {
      list.push({
        value: 'compat',
        label: 'Совместимость',
        count: u?.compatibility?.score_pct ?? null,
        countSuffix: '%',
        accentCount: (u?.compatibility?.score_pct ?? 0) >= 65,
      });
    }
    if (canManage) {
      list.push({ value: 'manage', label: 'Управление' });
    }
    return list;
  }, [isMe, canManage, u?.compatibility?.score_pct]);

  const toggleSavePlaylist = async (p: PlaylistOut) => {
    setSavingPl(p.id);
    const wasSaved = Boolean(p.saved);
    const ok = await attempt(
      () => (wasSaved ? api.playlistUnsave(p.id) : api.playlistSave(p.id)),
      wasSaved ? 'Убрано из вашей медиатеки' : 'Плейлист сохранён в медиатеку',
    );
    setSavingPl(null);
    if (ok) {
      res.setData((prev) =>
        prev
          ? {
              ...prev,
              playlists: prev.playlists.map((item) => (item.id === p.id ? { ...item, saved: !wasSaved } : item)),
            }
          : prev,
      );
    }
  };

  return (
    <div className="pb-12">
      <PageHeader
        hero
        title={u?.username ?? 'Профиль'}
        back="/users"
        right={
          u?.is_me ? (
            <Button small variant="outline" icon="edit" onClick={() => setEditing(true)} className="mr-2 bg-bg/55 backdrop-blur-sm">
              Редактировать
            </Button>
          ) : u ? (
            <div className="mr-2 flex items-center gap-1.5">
              {me.is_admin && (
                <Button
                  small
                  variant="outline"
                  icon="sliders"
                  onClick={() => setQuickAccessOpen(true)}
                  className="bg-bg/55 backdrop-blur-sm"
                >
                  Права и квоты
                </Button>
              )}
              <Button
                small
                variant="ghost"
                icon="nodes"
                onClick={() => navigate('/community/map')}
                className="bg-bg/45 backdrop-blur-sm"
              >
                <span className="hidden sm:inline">Карта</span>
              </Button>
            </div>
          ) : undefined
        }
      />

      {res.loading && !u ? (
        <div className="mx-auto max-w-5xl px-4 pt-6 sm:px-6">
          <SkeletonRows n={6} />
        </div>
      ) : res.error || !u ? (
        <ErrorState text={res.error ?? 'Профиль не найден'} onRetry={() => res.reload()} />
      ) : (
        <>
          {/* Full-bleed Bluesky + Spotify Artist Hero */}
          <section data-hero-bleed="" className="relative -mt-(--hm-page-bar-height) isolate overflow-hidden">
            <div className="relative min-h-[calc(12rem+var(--hm-bar-top)+var(--hm-page-pull,0px))] w-full overflow-hidden sm:min-h-[calc(15rem+var(--hm-bar-top)+var(--hm-page-pull,0px))]">
              <div
                data-hero-art=""
                className="absolute inset-0 bg-cover bg-center"
                style={u.banner_url ? { backgroundImage: `url(${imageUrl(u.banner_url)})` } : { background: ambientBannerStyle(u.username) }}
              />
              <div
                aria-hidden="true"
                className="absolute inset-0"
                style={{ background: 'linear-gradient(0deg, var(--color-bg) 0%, rgb(11 11 12 / 0.52) 45%, rgb(11 11 12 / 0.18) 100%)' }}
              />
            </div>

            <div className="mx-auto max-w-5xl px-4 sm:px-6">
              <div className="relative -mt-14 flex flex-wrap items-end justify-between gap-4 pb-4 sm:-mt-16">
                <div className="flex min-w-0 items-end gap-4 sm:gap-5">
                  <div className="relative shrink-0">
                    {u.avatar_url ? (
                      <img
                        src={imageUrl(u.avatar_url)}
                        alt={u.username}
                        className="h-24 w-24 rounded-full bg-raised object-cover shadow-xl ring-4 ring-bg sm:h-28 sm:w-28"
                      />
                    ) : (
                      <span className="flex h-24 w-24 items-center justify-center rounded-full bg-accent text-4xl font-bold uppercase text-on-accent shadow-xl ring-4 ring-bg sm:h-28 sm:w-28">
                        {u.username.slice(0, 1)}
                      </span>
                    )}
                    {u.online && (
                      <span
                        className="absolute bottom-1.5 right-1.5 h-4 w-4 rounded-full border-[3px] border-bg bg-accent"
                        aria-label="в сети"
                      />
                    )}
                  </div>

                  <div className="min-w-0 pb-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <h1 className="hm-page-title truncate">{u.username}</h1>
                      {u.role === 'admin' && (
                        <Badge solid tone="accent">
                          {ROLE_LABELS.admin}
                        </Badge>
                      )}
                      {u.role === 'moderator' && (
                        <span className="inline-flex shrink-0 items-center rounded-full bg-[#818cf8]/15 px-2.5 py-0.5 text-xs font-semibold text-[#a5b4fc]">
                          {ROLE_LABELS.moderator}
                        </span>
                      )}
                    </div>
                    <p className="mt-1 flex flex-wrap items-center gap-x-2 text-xs text-muted">
                      <span className={cx(u.online && 'font-medium text-accent')}>{u.last_seen_label}</span>
                      <span>·</span>
                      <span>в Хабе с {fmtDate(u.created_at)}</span>
                    </p>
                  </div>
                </div>

                {/* Quick compatibility badge on other user hero */}
                {!u.is_me && u.compatibility?.score_pct != null && tab !== 'compat' && (
                  <button
                    type="button"
                    onClick={() => setProfileTab('compat')}
                    className="inline-flex items-center gap-2 rounded-full border border-accent/35 bg-accent/12 px-3.5 py-1.5 text-xs font-semibold text-accent transition hover:bg-accent/20"
                  >
                    <span className="text-sm font-bold tabular-nums">{u.compatibility.score_pct}%</span>
                    <span>{u.compatibility.verdict}</span>
                    <Icon name="chevron" size={14} />
                  </button>
                )}
              </div>

              {u.bio && (
                <p className="max-w-2xl whitespace-pre-line pb-4 text-sm leading-relaxed text-fg/85">
                  {u.bio}
                </p>
              )}

              {/* Bluesky-style Horizontal Underline Tabs */}
              <UnderlineTabs
                label="Разделы профиля"
                value={tab}
                options={tabs}
                onChange={(v) => setProfileTab(v)}
              />
            </div>
          </section>

          {/* Tab Panel Content */}
          <div className="mx-auto max-w-5xl px-4 pt-6 sm:px-6">
            {tab === 'compat' && !u.is_me ? (
              u.compatibility ? (
                <TasteEuler
                  compat={u.compatibility}
                  myName={me.username}
                  myAvatar={me.avatar_url}
                  theirName={u.username}
                  theirAvatar={u.avatar_url}
                />
              ) : (
                <p className="text-sm text-muted">Недостаточно данных для сравнения вкусов.</p>
              )
            ) : tab === 'manage' && canManage ? (
              <AdminManagePanel
                userId={u.id}
                sub={sub}
                onSelectSub={(nextSub) => setProfileTab('manage', nextSub)}
                onAccessChanged={() => res.reload(true)}
              />
            ) : (
              <OverviewPanel
                u={u}
                savingPl={savingPl}
                onToggleSavePlaylist={toggleSavePlaylist}
                onOpenCompat={() => setProfileTab('compat')}
              />
            )}
          </div>
        </>
      )}

      {editing && u && (
        <EditProfileSheet
          u={u}
          onClose={() => setEditing(false)}
          onSaved={(next) => {
            res.setData(next);
            queryClient.setQueryData(qk.social.profile('me'), next);
            queryClient.setQueryData(qk.social.profile(next.id), next);
            forgetSnapshots(['social:users', 'social:map']);
            void queryClient.invalidateQueries({ queryKey: qk.social.users() });
            void queryClient.invalidateQueries({ queryKey: qk.social.map() });
            void refreshSession();
          }}
        />
      )}

      {me.is_admin && u && !u.is_me && (
        <UserAccessSheet
          userId={quickAccessOpen ? u.id : null}
          username={u.username}
          onClose={() => setQuickAccessOpen(false)}
          onUpdated={() => res.reload(true)}
        />
      )}
    </div>
  );
}

/** `Обзор` tab — Koito bold KPI numbers + ryplay genre pills + Spotify/Feishin artist & playlist shelves + Immich quotas. */
function OverviewPanel({
  u,
  savingPl,
  onToggleSavePlaylist,
  onOpenCompat,
}: {
  u: UserProfileOut;
  savingPl: string | null;
  onToggleSavePlaylist: (p: PlaylistOut) => Promise<void>;
  onOpenCompat: () => void;
}) {
  return (
    <div className="space-y-8">
      {/* Koito-inspired bold stat numbers without heavy card-in-card nesting */}
      {u.stats ? (
        <section className="space-y-5">
          <div className="flex items-baseline justify-between gap-2">
            <h2 className="hm-section-name">Статистика</h2>
            {u.is_me && (
              <Link to="/stats" className="inline-flex items-center gap-1 text-xs font-semibold text-accent hover:underline">
                Подробная статистика
                <Icon name="chevron" size={14} />
              </Link>
            )}
          </div>

          <div className="grid grid-cols-3 gap-4 border-y border-line/50 py-4 sm:grid-cols-4 sm:gap-6">
            <div>
              <div className="text-2xl font-bold tracking-tight tabular-nums sm:text-3xl">
                {u.stats.plays_count.toLocaleString('ru-RU')}
              </div>
              <div className="mt-0.5 text-xs text-muted">прослушиваний</div>
            </div>
            <div>
              <div className="text-2xl font-bold tracking-tight tabular-nums sm:text-3xl">
                {u.stats.hours_listened} <span className="text-base font-medium text-muted">ч</span>
              </div>
              <div className="mt-0.5 text-xs text-muted">за год</div>
            </div>
            <div>
              <div className="text-2xl font-bold tracking-tight tabular-nums sm:text-3xl">
                {u.stats.liked_count.toLocaleString('ru-RU')}
              </div>
              <div className="mt-0.5 text-xs text-muted">любимых треков</div>
            </div>
            {!u.is_me && u.compatibility?.score_pct != null && (
              <button
                type="button"
                onClick={onOpenCompat}
                className="col-span-3 flex items-center justify-between rounded-2xl bg-accent/10 px-4 py-2.5 text-left transition hover:bg-accent/15 sm:col-span-1 sm:flex-col sm:items-start sm:justify-center sm:bg-transparent sm:p-0 sm:hover:bg-transparent"
              >
                <span className="text-2xl font-bold tracking-tight tabular-nums text-accent sm:text-3xl">
                  {u.compatibility.score_pct}%
                </span>
                <span className="text-xs font-medium text-accent/90 sm:mt-0.5 sm:text-muted">
                  совпадение с вами →
                </span>
              </button>
            )}
          </div>

          {/* Genres */}
          {u.stats.top_genres.length > 0 && (
            <div className="flex flex-wrap gap-1.5">
              {u.stats.top_genres.map((g, i) => (
                <span
                  key={g}
                  className={cx(
                    'rounded-full px-3 py-1 text-xs font-medium',
                    i === 0 ? 'bg-accent/15 text-accent' : 'bg-fg/[0.06] text-muted',
                  )}
                >
                  {g}
                </span>
              ))}
            </div>
          )}

          {/* Favorite Artists shelf (Spotify / Feishin circular portrait shelf) */}
          {u.stats.top_artists.length > 0 && (
            <div className="space-y-3">
              <h3 className="text-xs font-semibold uppercase tracking-wider text-muted">
                Любимые исполнители
              </h3>
              <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
                {u.stats.top_artists.map((a) => (
                  <button
                    key={a.id}
                    type="button"
                    onClick={() => navigate(`/artist-named/${encodeURIComponent(a.name)}`)}
                    className="group flex items-center gap-3 rounded-2xl bg-surface/75 p-2.5 text-left transition hover:bg-raised"
                  >
                    {a.photo_url ? (
                      <img
                        src={imageUrl(a.photo_url)}
                        alt=""
                        className="h-11 w-11 shrink-0 rounded-full object-cover shadow transition-transform duration-200 group-hover:scale-105"
                      />
                    ) : (
                      <span className="flex h-11 w-11 shrink-0 items-center justify-center rounded-full bg-fg/10 text-sm font-bold">
                        {a.name.slice(0, 1)}
                      </span>
                    )}
                    <span className="min-w-0 truncate text-sm font-medium group-hover:text-accent">
                      {a.name}
                    </span>
                  </button>
                ))}
              </div>
            </div>
          )}
        </section>
      ) : !u.is_me ? (
        <div className="rounded-2xl border border-line/50 bg-surface/50 px-4 py-3 text-sm text-muted">
          Пользователь скрыл свою музыкальную статистику.
        </div>
      ) : null}

      {/* Playlists shelf */}
      {(u.is_me || u.show_playlists) && (
        <section className="space-y-3">
          <div className="flex items-baseline justify-between gap-2">
            <h2 className="hm-section-name">
              {u.is_me ? 'Мои плейлисты' : 'Публичные плейлисты'}
            </h2>
            <span className="text-xs tabular-nums text-muted">{u.playlists.length}</span>
          </div>

          {u.playlists.length === 0 ? (
            <p className="text-sm text-muted">
              {u.is_me ? 'У вас пока нет плейлистов.' : 'У пользователя пока нет публичных плейлистов.'}
            </p>
          ) : (
            <ul className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
              {u.playlists.map((p) => (
                <li
                  key={p.id}
                  className="group flex items-center gap-3 rounded-2xl border border-line/40 bg-surface/70 p-2.5 transition hover:border-line hover:bg-raised/80"
                >
                  <Link to={`/playlist/${p.id}`} className="flex min-w-0 flex-1 items-center gap-3">
                    <Cover src={p.cover_url ?? null} size={56} icon="playlist" className="rounded-xl" />
                    <span className="min-w-0 flex-1">
                      <span className="flex items-center gap-1.5">
                        <span className="truncate text-sm font-semibold group-hover:text-accent">{p.name}</span>
                        {u.is_me && p.is_public === false && (
                          <span className="shrink-0 rounded bg-fg/10 px-1.5 py-0.5 text-[10px] text-muted">скрыт</span>
                        )}
                      </span>
                      <span className="mt-0.5 block truncate text-xs text-muted">
                        {tracksWord(p.song_count + (p.pending_count ?? 0))}
                      </span>
                    </span>
                  </Link>
                  {!u.is_me && (
                    <IconButton
                      icon="heart"
                      size={18}
                      filled={Boolean(p.saved)}
                      busy={savingPl === p.id}
                      label={p.saved ? 'Убрать плейлист из медиатеки' : 'Сохранить плейлист в медиатеку'}
                      onClick={() => void onToggleSavePlaylist(p)}
                      className={p.saved ? '!text-accent' : 'text-muted hover:text-fg'}
                    />
                  )}
                </li>
              ))}
            </ul>
          )}
        </section>
      )}

      {/* Own Immich-style quotas */}
      {u.is_me && u.quotas && (
        <section className="space-y-3 rounded-2xl border border-line/50 bg-surface/65 p-4 sm:p-5">
          <div>
            <h2 className="text-base font-bold tracking-tight">Мои лимиты и хранилище</h2>
            <p className="mt-0.5 text-xs text-muted">
              Треки, которые уже есть на сервере, не тратят ваш лимит скачиваний.
            </p>
          </div>
          <QuotaMetersList q={u.quotas} />
        </section>
      )}
    </div>
  );
}

/** Admin-only `Управление` tab inside `/user/:id` — unifies role/permissions, quotas, account/AI logs, and analytics! */
function AdminManagePanel({
  userId,
  sub,
  onSelectSub,
  onAccessChanged,
}: {
  userId: number;
  sub: ManageSub;
  onSelectSub: (s: ManageSub) => void;
  onAccessChanged: () => void;
}) {
  const detail = useHubQuery({
    queryKey: qk.system.adminUser(userId),
    queryFn: (s) => api.adminUser(userId, s),
    enabled: sub === 'access' || sub === 'activity',
  });

  return (
    <div className="space-y-5">
      <Segmented<ManageSub>
        label="Разделы управления"
        value={sub}
        options={[...MANAGE_SUBS]}
        onChange={onSelectSub}
      />

      {sub === 'listening' ? (
        <ListeningTab userId={userId} />
      ) : sub === 'taste' ? (
        <TasteTab userId={userId} />
      ) : sub === 'map' ? (
        <MapTab userId={userId} />
      ) : sub === 'mixes' ? (
        <MixesTab userId={userId} />
      ) : sub === 'waves' ? (
        <WavesTab userId={userId} />
      ) : detail.loading && !detail.data ? (
        <SkeletonRows n={5} />
      ) : detail.error || !detail.data ? (
        <ErrorState text={detail.error ?? 'Не удалось загрузить данные пользователя'} onRetry={() => detail.reload()} />
      ) : sub === 'access' ? (
        <UserAccessEditor
          key={detail.data.id ?? 'none'}
          u={detail.data}
          onUpdated={(next) => {
            detail.setData(next);
            onAccessChanged();
          }}
        />
      ) : (
        <AdminActivityView u={detail.data} />
      )}
    </div>
  );
}

function AdminActivityView({ u }: { u: AdminUserDetailOut }) {
  return (
    <div className="space-y-6">
      {/* Compact KPI numbers */}
      <div className="grid grid-cols-3 gap-3 sm:grid-cols-5">
        <AdminKpi value={fmtUsd(u.ai_cost_30d_usd)} label="ИИ за 30 дн" />
        <AdminKpi value={fmtUsd(u.ai_cost_usd)} label={`ИИ всего (${u.ai_requests})`} />
        <AdminKpi value={String(u.downloads_done)} label="скачано" />
        <AdminKpi value={String(u.tracks_added)} label="в библиотеке" />
        <AdminKpi value={String(u.uploads)} label="своих файлов" />
      </div>

      {/* Account info */}
      <section className="space-y-2">
        <h3 className="text-xs font-semibold uppercase tracking-wider text-muted">Аккаунт</h3>
        <dl className="divide-y divide-line/45 overflow-hidden rounded-2xl border border-line/50 bg-surface/70 text-sm">
          <MetaRow k="Роль" v={ROLE_FULL_LABELS[effectiveRole(u)]} />
          <MetaRow k="Приглашение" v={u.invite_note ?? (u.email ? 'по почте' : '—')} />
          {u.email && <MetaRow k="Почта" v={u.email} />}
          <MetaRow k="Аккаунт в Хабе с" v={fmtDate(u.created_at)} />
          <MetaRow k="Последний раз в Хабе" v={fmtWhen(u.last_seen_at) || '—'} />
          <MetaRow k="Последний раз в плеере" v={fmtWhen(u.player_seen_at) || '—'} />
          <MetaRow k="Последний запрос к ИИ" v={fmtWhen(u.ai_last_at) || '—'} />
        </dl>
      </section>

      {u.ai_months.length > 0 && (
        <section className="space-y-2">
          <h3 className="text-xs font-semibold uppercase tracking-wider text-muted">ИИ по месяцам</h3>
          <dl className="divide-y divide-line/45 overflow-hidden rounded-2xl border border-line/50 bg-surface/70 text-sm">
            {u.ai_months.map((m) => (
              <MetaRow
                key={m.month}
                k={monthLabel(m.month)}
                v={`${fmtUsd(m.cost_usd)} · ${m.requests} ${plural(m.requests, ['запрос', 'запроса', 'запросов'])}`}
              />
            ))}
          </dl>
        </section>
      )}

      {u.ai_recent.length > 0 && (
        <section className="space-y-2">
          <h3 className="text-xs font-semibold uppercase tracking-wider text-muted">Последние запросы к ИИ</h3>
          <ul className="divide-y divide-line/45 overflow-hidden rounded-2xl border border-line/50 bg-surface/70 text-sm">
            {u.ai_recent.map((r, i) => (
              <li key={i} className="flex min-h-12 items-center gap-3 px-4 py-2">
                <span className="min-w-0 flex-1">
                  <span className="block">{inputKindLabel(r.kind)}</span>
                  <span className="block text-xs text-muted">
                    {fmtWhen(r.created_at)} · {(r.tokens_in + r.tokens_out).toLocaleString('ru-RU')} токенов
                  </span>
                </span>
                <span className="shrink-0 font-semibold tabular-nums">{fmtUsd(r.cost_usd)}</span>
              </li>
            ))}
          </ul>
        </section>
      )}

      {u.recent_downloads.length > 0 && (
        <section className="space-y-2">
          <h3 className="text-xs font-semibold uppercase tracking-wider text-muted">Последние загрузки</h3>
          <ul className="divide-y divide-line/45 overflow-hidden rounded-2xl border border-line/50 bg-surface/70 text-sm">
            {u.recent_downloads.map((d, i) => (
              <li key={i} className="flex min-h-12 items-center gap-3 px-4 py-2">
                <span className="min-w-0 flex-1">
                  <span className="block truncate">
                    <TrackTitle title={d.title || '—'} track={d} />
                  </span>
                  <span className="block truncate text-xs text-muted">
                    {d.artist} · {fmtWhen(d.created_at)}
                  </span>
                </span>
                <span className="shrink-0 text-xs text-muted">{downloadStatusLabel(d.status)}</span>
              </li>
            ))}
          </ul>
        </section>
      )}
    </div>
  );
}

function AdminKpi({ value, label }: { value: string; label: string }) {
  return (
    <div className="min-w-0 rounded-2xl border border-line/50 bg-surface/70 px-3.5 py-3">
      <div className="truncate text-lg font-bold tabular-nums">{value}</div>
      <div className="truncate text-[11px] text-muted">{label}</div>
    </div>
  );
}

function MetaRow({ k, v }: { k: ReactNode; v: ReactNode }) {
  return (
    <div className="flex min-h-11 items-center gap-3 px-4 py-2">
      <dt className="flex-1 text-muted">{k}</dt>
      <dd className="min-w-0 truncate text-right font-medium">{v}</dd>
    </div>
  );
}

function EditProfileSheet({
  u,
  onClose,
  onSaved,
}: {
  u: UserProfileOut;
  onClose: () => void;
  onSaved: (next: UserProfileOut) => void;
}) {
  const [bio, setBio] = useState(u.bio ?? '');
  const [showStats, setShowStats] = useState(u.privacy?.show_stats ?? true);
  const [showPlaylists, setShowPlaylists] = useState(u.privacy?.show_playlists ?? true);
  const [showOnline, setShowOnline] = useState(u.privacy?.show_online ?? true);
  const [busy, setBusy] = useState(false);
  const [imgBusy, setImgBusy] = useState<'avatar' | 'banner' | null>(null);
  const avatarInput = useRef<HTMLInputElement>(null);
  const bannerInput = useRef<HTMLInputElement>(null);

  const onFile = async (kind: 'avatar' | 'banner', e: ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    e.target.value = '';
    if (!file) return;
    setImgBusy(kind);
    const updated = await attempt(
      () => (kind === 'avatar' ? api.uploadAvatar(file) : api.uploadBanner(file)),
      kind === 'avatar' ? 'Аватар обновлён' : 'Баннер обновлён',
    );
    setImgBusy(null);
    if (updated) onSaved(updated);
  };

  const removeImage = async (kind: 'avatar' | 'banner') => {
    setImgBusy(kind);
    const ok = await attempt(
      () => (kind === 'avatar' ? api.deleteAvatar() : api.deleteBanner()),
      kind === 'avatar' ? 'Аватар удалён' : 'Баннер удалён',
    );
    setImgBusy(null);
    if (ok) {
      onSaved({
        ...u,
        avatar_url: kind === 'avatar' ? null : u.avatar_url,
        banner_url: kind === 'banner' ? null : u.banner_url,
      });
    }
  };

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    const updated = await attempt(
      () =>
        api.updateProfile({
          bio: bio.trim(),
          show_stats: showStats,
          show_playlists: showPlaylists,
          show_online: showOnline,
        }),
      'Профиль сохранён',
    );
    setBusy(false);
    if (updated) {
      onSaved(updated);
      onClose();
    }
  };

  return (
    <Sheet open onClose={onClose} title="Настройки профиля">
      <form onSubmit={submit} className="space-y-4 pb-2">
        <div className="grid grid-cols-2 gap-2.5">
          <div className="space-y-1.5 rounded-2xl bg-raised p-3">
            <div className="text-xs font-semibold">Аватар</div>
            <div className="flex items-center gap-2">
              <Button small variant="outline" busy={imgBusy === 'avatar'} onClick={() => avatarInput.current?.click()}>
                Загрузить
              </Button>
              {u.avatar_url && (
                <IconButton icon="trash" size={16} label="Удалить аватар" onClick={() => void removeImage('avatar')} />
              )}
            </div>
            <input ref={avatarInput} type="file" accept="image/*" className="hidden" onChange={(e) => void onFile('avatar', e)} />
          </div>
          <div className="space-y-1.5 rounded-2xl bg-raised p-3">
            <div className="text-xs font-semibold">Баннер</div>
            <div className="flex items-center gap-2">
              <Button small variant="outline" busy={imgBusy === 'banner'} onClick={() => bannerInput.current?.click()}>
                Загрузить
              </Button>
              {u.banner_url && (
                <IconButton icon="trash" size={16} label="Удалить баннер" onClick={() => void removeImage('banner')} />
              )}
            </div>
            <input ref={bannerInput} type="file" accept="image/*" className="hidden" onChange={(e) => void onFile('banner', e)} />
          </div>
        </div>

        <div>
          <label className="label" htmlFor="hm-profile-bio">
            О себе
          </label>
          <textarea
            id="hm-profile-bio"
            className="input min-h-[76px] resize-none py-2.5"
            placeholder="Любимые жанры, настроение, пара слов…"
            maxLength={280}
            value={bio}
            onChange={(e) => setBio(e.target.value)}
          />
          <div className="mt-1 text-right text-[11px] text-dim">{bio.length}/280</div>
        </div>

        <div className="divide-y divide-line/40 rounded-2xl bg-raised px-3.5 py-1">
          <PrivacySwitch
            label="Показывать статистику"
            sub="Прослушивания, часы и любимые артисты"
            checked={showStats}
            onChange={setShowStats}
          />
          <PrivacySwitch
            label="Показывать плейлисты"
            sub="Публичные плейлисты видны другим в профиле"
            checked={showPlaylists}
            onChange={setShowPlaylists}
          />
          <PrivacySwitch
            label="Показывать статус «в сети»"
            sub="Когда вы последний раз заходили"
            checked={showOnline}
            onChange={setShowOnline}
          />
        </div>

        <div className="flex justify-end gap-2">
          <Button type="button" variant="ghost" onClick={onClose}>
            Отмена
          </Button>
          <Button type="submit" variant="primary" busy={busy}>
            Сохранить
          </Button>
        </div>
      </form>
    </Sheet>
  );
}

function PrivacySwitch({
  label,
  sub,
  checked,
  onChange,
}: {
  label: string;
  sub: string;
  checked: boolean;
  onChange: (v: boolean) => void;
}) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      onClick={() => onChange(!checked)}
      className="flex w-full items-center gap-3 py-2.5 text-left"
    >
      <span className="min-w-0 flex-1">
        <span className="block text-sm font-medium">{label}</span>
        <span className="block text-xs text-muted">{sub}</span>
      </span>
      <span className={cx('relative h-6 w-10 shrink-0 rounded-full transition-colors', checked ? 'bg-accent' : 'bg-fg/20')}>
        <span className={cx('absolute top-0.5 h-5 w-5 rounded-full bg-bg transition-[left]', checked ? 'left-[18px]' : 'left-0.5')} />
      </span>
    </button>
  );
}
