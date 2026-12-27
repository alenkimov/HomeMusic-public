import { useMemo, useState } from 'react';
import { api } from '../api/client';
import type { AdminUserOut, InviteOut, UserCardOut } from '../api/types';
import { ContextMenu, menuPressProps, useContextMenu, type MenuEntry } from '../components/ContextMenu';
import { Icon } from '../components/Icon';
import { MobileSearchDock } from '../components/MobileSearchDock';
import { CreateInviteSheet, InviteShareSheet, inviteShareUrl } from '../components/InviteModals';
import { UnderlineTabs, type UnderlineTabOption } from '../components/ProfileTabs';
import { Badge, Button, Empty, ErrorState, IconButton, PageHeader, SkeletonRows, cx } from '../components/ui';
import { UserAccessSheet } from '../components/UserAccessPanel';
import { useDesktop } from '../lib/desktop';
import { fmtDate, fmtUsd, fmtWhen, plural } from '../lib/format';
import { imageUrl } from '../lib/img';
import { setQuery as setUrlQuery } from '../lib/insights';
import { primeMobileSearchFocus } from '../lib/mobileSearch';
import { hasPerm, ROLE_LABELS, type UserRole } from '../lib/permissions';
import { useHubQuery } from '../lib/query';
import { qk } from '../lib/queryKeys';
import { Link, navigate, useRoute } from '../lib/router';
import { useSession } from '../lib/session';
import { copyText } from '../lib/share';
import { attempt, confirmDialog, toast } from '../lib/ui';

export type UsersTab = 'all' | 'online' | 'taste' | 'invites';
type RoleFilter = 'all' | UserRole;

function parseTab(raw: string | null, canInvite: boolean, fallback: UsersTab): UsersTab {
  if (raw === 'all' || raw === 'online' || raw === 'taste') return raw;
  if (raw === 'invites' && canInvite) return 'invites';
  if (fallback === 'invites' && !canInvite) return 'all';
  return fallback;
}

export function UsersPage({ defaultTab = 'all' }: { defaultTab?: UsersTab }) {
  const desktop = useDesktop();
  const { me } = useSession();
  const route = useRoute();
  const canInvite = hasPerm(me, 'invite_users');
  const tab = parseTab(route.query.get('tab'), canInvite, defaultTab);

  const [query, setQuery] = useState('');
  const [mobileSearchOpen, setMobileSearchOpen] = useState(false);
  const [mobileSearchSeq, setMobileSearchSeq] = useState(0);
  const [roleFilter, setRoleFilter] = useState<RoleFilter>('all');
  const [creatingInvite, setCreatingInvite] = useState(false);
  const [shownInvite, setShownInvite] = useState<InviteOut>();
  const [accessTarget, setAccessTarget] = useState<{ id: number; username: string } | null>(null);
  const analyticsMenu = useContextMenu();

  const usersRes = useHubQuery({
    queryKey: qk.social.users(),
    queryFn: (s) => api.users(s),
    keep: 'social:users',
  });
  const invitesRes = useHubQuery({
    queryKey: qk.system.adminInvites(),
    queryFn: (s) => api.invites(s),
    enabled: canInvite,
  });
  const adminUsersRes = useHubQuery({
    queryKey: qk.system.adminUsers(),
    queryFn: (s) => api.adminUsers(s),
    enabled: me.is_admin,
  });

  const setTab = (next: UsersTab) => {
    setUrlQuery({ tab: next === defaultTab ? null : next });
  };

  const all = useMemo(() => usersRes.data ?? [], [usersRes.data]);
  const onlineCount = useMemo(() => all.filter((u) => u.online).length, [all]);
  const activeInvites = useMemo(
    () => (invitesRes.data ?? []).filter((i) => i.status === 'active'),
    [invitesRes.data],
  );
  const pastInvites = useMemo(
    () => (invitesRes.data ?? []).filter((i) => i.status !== 'active'),
    [invitesRes.data],
  );

  // Enrich directory rows with admin metadata when viewer is admin
  const adminById = useMemo(() => {
    const map = new Map<number, AdminUserOut>();
    for (const u of adminUsersRes.data?.users ?? []) {
      if (u.id != null) map.set(u.id, u);
    }
    return map;
  }, [adminUsersRes.data]);

  const playerOnlyUsers = useMemo(
    () => (adminUsersRes.data?.users ?? []).filter((u) => !u.in_hub),
    [adminUsersRes.data],
  );

  const normalizedQ = query.trim().toLowerCase();

  const filteredPlayerOnlyUsers = useMemo(() => {
    if (!normalizedQ) return playerOnlyUsers;
    return playerOnlyUsers.filter((pu) =>
      `${pu.username} ${pu.name ?? ''}`.toLowerCase().includes(normalizedQ),
    );
  }, [playerOnlyUsers, normalizedQ]);

  const filteredUsers = useMemo(() => {
    let list = all;
    if (tab === 'online') list = list.filter((u) => u.online);
    if (me.is_admin && roleFilter !== 'all') {
      list = list.filter((u) => u.role === roleFilter);
    }
    if (normalizedQ) {
      list = list.filter((u) => {
        const hay = [
          u.username,
          u.bio ?? '',
          ...u.top_genres,
          adminById.get(u.id)?.name ?? '',
          adminById.get(u.id)?.email ?? '',
        ]
          .join(' ')
          .toLowerCase();
        return hay.includes(normalizedQ);
      });
    }
    if (tab === 'taste') {
      return [...list].sort((a, b) => {
        if (a.id === me.id) return 1;
        if (b.id === me.id) return -1;
        const am = a.match_pct ?? -1;
        const bm = b.match_pct ?? -1;
        if (bm !== am) return bm - am;
        return a.username.localeCompare(b.username, 'ru');
      });
    }
    return list;
  }, [all, tab, me.is_admin, me.id, roleFilter, normalizedQ, adminById]);

  const filteredActiveInvites = useMemo(() => {
    if (!normalizedQ) return activeInvites;
    return activeInvites.filter((inv) =>
      `${inv.code} ${inv.note ?? ''}`.toLowerCase().includes(normalizedQ),
    );
  }, [activeInvites, normalizedQ]);

  const filteredPastInvites = useMemo(() => {
    if (!normalizedQ) return pastInvites;
    return pastInvites.filter((inv) =>
      `${inv.code} ${inv.note ?? ''} ${inv.used_by ?? ''}`.toLowerCase().includes(normalizedQ),
    );
  }, [pastInvites, normalizedQ]);

  const tabs = useMemo<UnderlineTabOption<UsersTab>[]>(() => {
    const base: UnderlineTabOption<UsersTab>[] = [
      { value: 'all', label: 'Все', count: all.length || null },
      { value: 'online', label: 'В сети', count: onlineCount, dot: onlineCount > 0 },
      { value: 'taste', label: 'По вкусу' },
    ];
    if (canInvite) {
      base.push({
        value: 'invites',
        label: 'Приглашения',
        count: activeInvites.length,
        accentCount: true,
      });
    }
    return base;
  }, [all.length, onlineCount, canInvite, activeInvites.length]);

  const revokeInvite = async (inv: InviteOut) => {
    const ok = await confirmDialog({
      title: 'Отозвать приглашение?',
      body: `Код ${inv.code}${inv.note ? ` (${inv.note})` : ''} перестанет действовать.`,
      okLabel: 'Отозвать',
      danger: true,
    });
    if (!ok) return;
    if (await attempt(() => api.deleteInvite(inv.id), 'Приглашение отозвано')) {
      invitesRes.setData((prev) => prev?.filter((i) => i.id !== inv.id));
    }
  };

  const quickCopyInvite = async (inv: InviteOut) => {
    const url = inviteShareUrl(inv, me.public_hub_url || window.location.origin);
    const ok = await copyText(url);
    toast(ok ? 'Ссылка скопирована' : 'Не удалось скопировать', ok ? 'success' : 'error');
  };

  const splitByStatus = tab === 'all' && !normalizedQ && roleFilter === 'all';
  const onlineRows = splitByStatus ? filteredUsers.filter((u) => u.online) : [];
  const offlineRows = splitByStatus ? filteredUsers.filter((u) => !u.online) : [];
  const adminSummary = adminUsersRes.data;

  return (
    <div className="mx-auto max-w-5xl pb-10">
      <PageHeader
        title="Люди"
        sub={all.length > 0 ? `${all.length} ${plural(all.length, ['участник', 'участника', 'участников'])} · ${onlineCount} в сети` : undefined}
        back="/more"
        right={
          <div className="mr-2 flex items-center gap-1.5">
            {!desktop && (
              <IconButton
                icon="search"
                size={19}
                label={tab === 'invites' ? 'Поиск приглашений' : 'Поиск людей'}
                onClick={() => {
                  primeMobileSearchFocus();
                  setMobileSearchOpen(true);
                  setMobileSearchSeq((n) => n + 1);
                }}
                className={mobileSearchOpen || query.trim() ? '!text-accent' : 'text-muted hover:text-fg'}
              />
            )}
            <Button small variant="outline" icon="nodes" onClick={() => navigate('/community/map')}>
              <span className="hidden sm:inline">Карта вкусов</span>
              <span className="sm:hidden">Карта</span>
            </Button>
            {canInvite && (
              <Button
                small
                variant="primary"
                icon="plus"
                aria-label="Пригласить"
                title="Пригласить"
                onClick={() => setCreatingInvite(true)}
              >
                <span className="hidden sm:inline">Пригласить</span>
              </Button>
            )}
            {me.is_admin && (
              <IconButton
                icon="chart"
                size={19}
                label="Аналитика и отчёты"
                onClick={analyticsMenu.fromButton}
                className="text-muted hover:text-fg"
              />
            )}
          </div>
        }
      />

      <div className="space-y-4 px-4 pt-1 sm:px-6">
        {/* Underline tabs (Twenty / Bluesky / Outline style) */}
        <UnderlineTabs
          label="Разделы списка людей"
          value={tab}
          options={tabs}
          onChange={setTab}
        />

        {/* Search (desktop inline; mobile uses bottom MobileSearchDock) & optional admin role filter bar */}
        {(desktop || (me.is_admin && tab !== 'invites')) && (
          <div className="flex flex-wrap items-center gap-2.5">
            {desktop && (
              <div className="relative min-w-[200px] flex-1">
                <Icon
                  name="search"
                  size={16}
                  className="pointer-events-none absolute left-3.5 top-1/2 -translate-y-1/2 text-dim"
                />
                <input
                  type="search"
                  value={query}
                  onChange={(e) => setQuery(e.target.value)}
                  placeholder={tab === 'invites' ? 'Поиск по коду или имени…' : 'Поиск по имени, жанру…'}
                  aria-label={tab === 'invites' ? 'Поиск приглашений' : 'Поиск людей'}
                  className="h-10 w-full rounded-xl border border-line/70 bg-surface pl-10 pr-9 text-sm text-fg placeholder:text-dim outline-none transition focus:border-accent"
                />
                {query && (
                  <button
                    type="button"
                    aria-label="Очистить поиск"
                    onClick={() => setQuery('')}
                    className="absolute right-2 top-1/2 -translate-y-1/2 rounded-full p-1 text-dim transition hover:text-fg"
                  >
                    <Icon name="x" size={14} />
                  </button>
                )}
              </div>
            )}

            {me.is_admin && tab !== 'invites' && (
              <div
                className="no-scrollbar flex max-w-full items-center gap-1 overflow-x-auto rounded-xl bg-surface p-1 text-xs"
                role="group"
                aria-label="Фильтр по роли"
              >
                {(
                  [
                    ['all', 'Все роли'],
                    ['admin', 'Админы'],
                    ['moderator', 'Модеры'],
                    ['user', 'Участники'],
                  ] as const
                ).map(([val, lbl]) => (
                  <button
                    key={val}
                    type="button"
                    aria-pressed={roleFilter === val}
                    onClick={() => setRoleFilter(val)}
                    className={cx(
                      'shrink-0 whitespace-nowrap rounded-lg px-2.5 py-1.5 font-medium transition',
                      roleFilter === val ? 'bg-raised text-fg' : 'text-muted hover:text-fg',
                    )}
                  >
                    {lbl}
                  </button>
                ))}
              </div>
            )}
          </div>
        )}
        {!desktop && (
          <MobileSearchDock
            open={mobileSearchOpen || Boolean(query.trim())}
            value={query}
            onChange={setQuery}
            focusSeq={mobileSearchSeq}
            autoFocus
            placeholder={tab === 'invites' ? 'Поиск по коду или имени…' : 'Поиск по имени, жанру…'}
            onClose={() => {
              setMobileSearchOpen(false);
              setQuery('');
            }}
          />
        )}

        {/* Admin compact summary & quick analytics links (kept lightweight, never obscures the people list) */}
        {me.is_admin && adminSummary && tab !== 'invites' && (
          <div className="flex flex-wrap items-center gap-x-5 gap-y-2 rounded-2xl border border-line/50 bg-surface/50 px-4 py-2.5 text-xs">
            <span className="text-muted">
              Библиотека: <strong className="font-semibold tabular-nums text-fg">{adminSummary.library_tracks.toLocaleString('ru-RU')}</strong> треков
            </span>
            <span className="text-muted">
              ИИ 30 дн: <strong className="font-semibold tabular-nums text-fg">{fmtUsd(adminSummary.ai_cost_30d_usd)}</strong>
              <span className="text-dim"> (всего {fmtUsd(adminSummary.ai_cost_usd)})</span>
            </span>
          </div>
        )}

        {/* TAB: INVITES */}
        {tab === 'invites' && canInvite ? (
          <div className="space-y-5">
            {invitesRes.loading && !invitesRes.data ? (
              <SkeletonRows n={3} />
            ) : invitesRes.error && !invitesRes.data ? (
              <ErrorState text={invitesRes.error} onRetry={() => invitesRes.reload()} />
            ) : !filteredActiveInvites.length && !filteredPastInvites.length ? (
              <Empty
                icon="link"
                title={normalizedQ ? 'Приглашения не найдены' : 'Приглашений пока нет'}
                text={
                  normalizedQ
                    ? 'Попробуйте другой запрос.'
                    : 'Создайте одноразовую ссылку-приглашение, чтобы добавить нового участника.'
                }
              >
                {!normalizedQ && (
                  <Button small variant="primary" icon="plus" onClick={() => setCreatingInvite(true)}>
                    Создать приглашение
                  </Button>
                )}
              </Empty>
            ) : (
              <>
                {filteredActiveInvites.length > 0 && (
                  <section>
                    <h2 className="mb-2 px-1 text-xs font-semibold uppercase tracking-wider text-muted">
                      Активные — {filteredActiveInvites.length}
                    </h2>
                    <ul className="divide-y divide-line/50 overflow-hidden rounded-2xl border border-line/50 bg-surface/75">
                      {filteredActiveInvites.map((inv) => (
                        <li
                          key={inv.id}
                          className="flex min-h-16 items-center gap-3 px-4 py-2.5 transition hover:bg-fg/[0.03]"
                        >
                          <button
                            type="button"
                            className="min-w-0 flex-1 text-left"
                            onClick={() => setShownInvite(inv)}
                          >
                            <span className="flex items-center gap-2">
                              <span className="font-mono text-base font-bold tracking-wider">{inv.code}</span>
                              <Badge tone="accent">активен</Badge>
                            </span>
                            <span className="mt-0.5 block truncate text-xs text-muted">
                              {[inv.note, `до ${fmtDate(inv.expires_at)}`].filter(Boolean).join(' · ')}
                            </span>
                          </button>
                          <IconButton
                            icon="copy"
                            size={18}
                            label="Скопировать ссылку"
                            onClick={() => void quickCopyInvite(inv)}
                            className="text-muted hover:text-fg"
                          />
                          <IconButton
                            icon="link"
                            size={18}
                            label="Показать код и ссылку"
                            onClick={() => setShownInvite(inv)}
                            className="text-muted hover:text-fg"
                          />
                          <IconButton
                            icon="trash"
                            size={18}
                            label="Отозвать приглашение"
                            onClick={() => void revokeInvite(inv)}
                            className="text-muted hover:text-danger"
                          />
                        </li>
                      ))}
                    </ul>
                  </section>
                )}

                {filteredPastInvites.length > 0 && (
                  <section>
                    <h2 className="mb-2 px-1 text-xs font-semibold uppercase tracking-wider text-muted">
                      История — {filteredPastInvites.length}
                    </h2>
                    <ul className="divide-y divide-line/40 overflow-hidden rounded-2xl border border-line/40 bg-surface/45">
                      {filteredPastInvites.map((inv) => (
                        <li key={inv.id} className="flex min-h-14 items-center gap-3 px-4 py-2.5 text-muted">
                          <span className="min-w-0 flex-1">
                            <span className="flex items-center gap-2">
                              <span className="font-mono text-sm line-through">{inv.code}</span>
                              <Badge tone="muted">{inv.status === 'used' ? 'использован' : 'истёк'}</Badge>
                            </span>
                            <span className="mt-0.5 block truncate text-xs">
                              {inv.status === 'used'
                                ? `${inv.note ? `${inv.note} · ` : ''}аккаунт ${inv.used_by ?? '—'} создан ${fmtWhen(inv.used_at)}`
                                : `${inv.note ? `${inv.note} · ` : ''}истёк ${fmtDate(inv.expires_at)}`}
                            </span>
                          </span>
                        </li>
                      ))}
                    </ul>
                  </section>
                )}
              </>
            )}
          </div>
        ) : (
          /* TAB: MEMBERS (All / Online / By Taste) */
          <>
            {usersRes.loading && !all.length ? (
              <SkeletonRows n={6} />
            ) : usersRes.error && !all.length ? (
              <ErrorState text={usersRes.error} onRetry={() => usersRes.reload()} />
            ) : !filteredUsers.length && !(me.is_admin && tab === 'all' && filteredPlayerOnlyUsers.length > 0) ? (
              <Empty
                icon="user"
                title={
                  tab === 'online'
                    ? 'Сейчас никого нет в сети'
                    : normalizedQ || roleFilter !== 'all'
                      ? 'Участники не найдены'
                      : 'Пользователей пока нет'
                }
                text={
                  normalizedQ || roleFilter !== 'all'
                    ? 'Попробуйте изменить запрос или сбросить фильтр.'
                    : undefined
                }
              />
            ) : filteredUsers.length === 0 ? null : splitByStatus ? (
              <div className="space-y-5">
                {onlineRows.length > 0 && (
                  <section>
                    <h2 className="mb-2 flex items-center gap-2 px-1 text-xs font-semibold uppercase tracking-wider text-muted">
                      <span className="h-2 w-2 rounded-full bg-accent" aria-hidden="true" />
                      В сети — {onlineRows.length}
                    </h2>
                    <ul className="divide-y divide-line/45 overflow-hidden rounded-2xl border border-line/50 bg-surface/75">
                      {onlineRows.map((u) => (
                        <MemberRow
                          key={u.id}
                          u={u}
                          adminInfo={adminById.get(u.id)}
                          isMe={u.id === me.id}
                          viewerIsAdmin={me.is_admin}
                          onOpenAccess={() => setAccessTarget({ id: u.id, username: u.username })}
                        />
                      ))}
                    </ul>
                  </section>
                )}

                {offlineRows.length > 0 && (
                  <section>
                    <h2 className="mb-2 px-1 text-xs font-semibold uppercase tracking-wider text-muted">
                      Не в сети — {offlineRows.length}
                    </h2>
                    <ul className="divide-y divide-line/45 overflow-hidden rounded-2xl border border-line/50 bg-surface/75">
                      {offlineRows.map((u) => (
                        <MemberRow
                          key={u.id}
                          u={u}
                          adminInfo={adminById.get(u.id)}
                          isMe={u.id === me.id}
                          viewerIsAdmin={me.is_admin}
                          onOpenAccess={() => setAccessTarget({ id: u.id, username: u.username })}
                        />
                      ))}
                    </ul>
                  </section>
                )}
              </div>
            ) : (
              <ul className="divide-y divide-line/45 overflow-hidden rounded-2xl border border-line/50 bg-surface/75">
                {filteredUsers.map((u) => (
                  <MemberRow
                    key={u.id}
                    u={u}
                    adminInfo={adminById.get(u.id)}
                    isMe={u.id === me.id}
                    viewerIsAdmin={me.is_admin}
                    onOpenAccess={() => setAccessTarget({ id: u.id, username: u.username })}
                  />
                ))}
              </ul>
            )}

            {/* Admin-only Navidrome accounts that have not signed into Hub yet */}
            {me.is_admin && filteredPlayerOnlyUsers.length > 0 && tab === 'all' && (
              <details
                open={Boolean(normalizedQ)}
                className="rounded-2xl border border-line/40 bg-surface/40 px-4 py-3 text-sm"
              >
                <summary className="cursor-pointer select-none font-medium text-muted hover:text-fg">
                  Только в плеере Navidrome — {filteredPlayerOnlyUsers.length} (ещё не заходили в Хаб)
                </summary>
                <ul className="mt-3 divide-y divide-line/40 border-t border-line/40 pt-1">
                  {filteredPlayerOnlyUsers.map((pu) => (
                    <li key={pu.username} className="flex items-center gap-3 py-2.5 text-xs">
                      <span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-raised font-bold uppercase text-muted">
                        {pu.username.slice(0, 1)}
                      </span>
                      <span className="min-w-0 flex-1">
                        <span className="block truncate text-sm font-medium text-fg">{pu.username}</span>
                        <span className="block truncate text-muted">
                          {pu.player_seen_at ? `в плеере ${fmtWhen(pu.player_seen_at)}` : 'ещё не заходил(а)'}
                        </span>
                      </span>
                      <Badge tone="muted">только плеер</Badge>
                    </li>
                  ))}
                </ul>
              </details>
            )}
          </>
        )}
      </div>

      {/* Modals & Drawers */}
      {analyticsMenu.shown && (
        <ContextMenu
          at={analyticsMenu.at}
          head={{ title: 'Аналитика сервера' }}
          onClose={analyticsMenu.close}
          entries={[
            {
              icon: 'history',
              label: 'Аналитика пользователей',
              onSelect: () => navigate('/admin/insights'),
            },
            {
              icon: 'heart',
              label: 'Веса песен у всех',
              onSelect: () => navigate('/admin/taste'),
            },
            'sep',
            {
              icon: 'refresh',
              label: 'Обновить список',
              onSelect: () => {
                usersRes.reload(true);
                if (canInvite) invitesRes.reload(true);
                if (me.is_admin) adminUsersRes.reload(true);
              },
            },
          ]}
        />
      )}

      <CreateInviteSheet
        open={creatingInvite}
        onClose={() => setCreatingInvite(false)}
        onCreated={(inv) => {
          setCreatingInvite(false);
          invitesRes.setData((prev) => [inv, ...(prev ?? [])]);
          setShownInvite(inv);
        }}
      />
      <InviteShareSheet invite={shownInvite} onClose={() => setShownInvite(undefined)} />
      <UserAccessSheet
        userId={accessTarget?.id ?? null}
        username={accessTarget?.username}
        onClose={() => setAccessTarget(null)}
        onUpdated={() => {
          usersRes.reload(true);
          adminUsersRes.reload(true);
        }}
      />
    </div>
  );
}

function MemberRow({
  u,
  adminInfo,
  isMe,
  viewerIsAdmin,
  onOpenAccess,
}: {
  u: UserCardOut;
  adminInfo?: AdminUserOut;
  isMe: boolean;
  viewerIsAdmin: boolean;
  onOpenAccess: () => void;
}) {
  const menu = useContextMenu();
  const to = isMe ? '/user/me' : `/user/${u.id}`;

  const menuEntries: MenuEntry[] = viewerIsAdmin
    ? [
        {
          icon: 'sliders',
          label: 'Роль и права…',
          onSelect: onOpenAccess,
        },
        {
          icon: 'chart',
          label: 'Управление и аналитика',
          onSelect: () => navigate(`/user/${u.id}?tab=manage`),
        },
        'sep',
        {
          icon: 'user',
          label: 'Открыть профиль',
          onSelect: () => navigate(to),
        },
      ]
    : [];

  return (
    <li
      className="group relative flex items-center transition-colors hover:bg-fg/[0.04]"
      {...(viewerIsAdmin ? menuPressProps(menu.openAt) : undefined)}
    >
      <Link to={to} className="flex min-w-0 flex-1 items-center gap-3.5 px-4 py-3 active:opacity-90">
        {/* Avatar + status dot */}
        <div className="relative shrink-0">
          {u.avatar_url ? (
            <img
              src={imageUrl(u.avatar_url)}
              alt=""
              className="h-11 w-11 rounded-full bg-raised object-cover ring-1 ring-fg/10"
            />
          ) : (
            <span className="flex h-11 w-11 items-center justify-center rounded-full bg-accent/15 text-base font-bold uppercase text-accent">
              {u.username.slice(0, 1)}
            </span>
          )}
          {u.online && (
            <span
              className="absolute bottom-0 right-0 h-3 w-3 rounded-full border-2 border-surface bg-accent"
              aria-label="в сети"
            />
          )}
        </div>

        {/* Name, role badge, and compact meta line */}
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-1.5">
            <span className="truncate text-[15px] font-semibold text-fg">{u.username}</span>
            {isMe && <span className="text-xs text-dim">(вы)</span>}
            {u.role === 'admin' && (
              <Badge solid tone="accent">
                {ROLE_LABELS.admin}
              </Badge>
            )}
            {u.role === 'moderator' && (
              <span className="inline-flex shrink-0 items-center rounded-full bg-[#818cf8]/15 px-2 py-0.5 text-[11px] font-semibold text-[#a5b4fc]">
                {ROLE_LABELS.moderator}
              </span>
            )}
          </div>

          <div className="mt-0.5 flex items-center gap-x-1.5 overflow-hidden text-xs text-muted">
            <span className={cx('shrink-0', u.online && 'font-medium text-accent')}>{u.last_seen_label}</span>
            {u.public_playlists_count > 0 && (
              <span className="shrink-0">· {u.public_playlists_count} плейл.</span>
            )}
            {u.top_genres.length > 0 && (
              <span className="hidden min-w-0 truncate sm:inline">· {u.top_genres.slice(0, 2).join(', ')}</span>
            )}
            {viewerIsAdmin && adminInfo && adminInfo.downloads_done > 0 && (
              <span className="hidden shrink-0 text-dim md:inline">
                · {adminInfo.downloads_done} скач.
              </span>
            )}
          </div>
        </div>

        {/* Taste compatibility pill */}
        {u.match_pct != null && !isMe && (
          <div
            className={cx(
              'shrink-0 rounded-full px-2.5 py-1 text-xs font-bold tabular-nums',
              u.match_pct >= 65
                ? 'bg-accent/15 text-accent'
                : u.match_pct >= 35
                  ? 'bg-[#818cf8]/15 text-[#a5b4fc]'
                  : 'bg-fg/[0.06] text-muted',
            )}
            title="Совпадение вкусов с вами"
          >
            {u.match_pct}%
          </div>
        )}

        {!viewerIsAdmin && <Icon name="chevron" size={16} className="shrink-0 text-dim" />}
      </Link>

      {/* Admin 1-click context trigger (`Plane` / `Documenso` / `Discord` pattern) */}
      {viewerIsAdmin && (
        <div className="flex shrink-0 items-center pr-2">
          <IconButton
            icon="more"
            size={18}
            label={`Управление: ${u.username}`}
            onClick={(e) => {
              e.stopPropagation();
              menu.fromButton(e);
            }}
            className="!h-9 !w-9 text-muted hover:text-fg"
          />
        </div>
      )}

      {menu.shown && viewerIsAdmin && (
        <ContextMenu
          at={menu.at}
          head={{ title: u.username, sub: ROLE_LABELS[u.role] }}
          onClose={menu.close}
          entries={menuEntries}
        />
      )}
    </li>
  );
}
