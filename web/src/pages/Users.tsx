import { useMemo, useState } from 'react';
import { api } from '../api/client';
import type { AdminUserOut, InviteOut } from '../api/types';
import { ContextMenu, useContextMenu } from '../components/ContextMenu';
import { CreateInviteSheet, InviteShareSheet, inviteShareUrl } from '../components/InviteModals';
import { UnderlineTabs, type UnderlineTabOption } from '../components/ProfileTabs';
import { Button, IconButton, PageHeader } from '../components/ui';
import { UserAccessSheet } from '../components/UserAccessPanel';
import { InvitesSection, MembersSection, UsersFilterBar, type RoleFilter, type UsersTab } from '../components/UsersSections';
import { useDesktop } from '../lib/desktop';
import { plural } from '../lib/format';
import { setQuery as setUrlQuery } from '../lib/insights';
import { primeMobileSearchFocus } from '../lib/mobileSearch';
import { hasPerm } from '../lib/permissions';
import { useHubQuery } from '../lib/query';
import { qk } from '../lib/queryKeys';
import { navigate, useRoute } from '../lib/router';
import { useSession } from '../lib/session';
import { copyText } from '../lib/share';
import { useRegisterPullSearch } from '../lib/topPull';
import { attempt, confirmDialog, toast } from '../lib/ui';

export type { UsersTab };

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

  useRegisterPullSearch(
    !desktop && !mobileSearchOpen
      ? () => {
          primeMobileSearchFocus();
          setMobileSearchOpen(true);
          setMobileSearchSeq((n) => n + 1);
        }
      : null,
  );

  const usersRes = useHubQuery({ queryKey: qk.social.users(), queryFn: (s) => api.users(s), keep: 'social:users' });
  const invitesRes = useHubQuery({ queryKey: qk.system.adminInvites(), queryFn: (s) => api.invites(s), enabled: canInvite });
  const adminUsersRes = useHubQuery({ queryKey: qk.system.adminUsers(), queryFn: (s) => api.adminUsers(s), enabled: me.is_admin });

  const all = useMemo(() => usersRes.data ?? [], [usersRes.data]);
  const onlineCount = useMemo(() => all.filter((u) => u.online).length, [all]);
  const activeInvites = useMemo(() => (invitesRes.data ?? []).filter((i) => i.status === 'active'), [invitesRes.data]);
  const pastInvites = useMemo(() => (invitesRes.data ?? []).filter((i) => i.status !== 'active'), [invitesRes.data]);
  const adminById = useMemo(() => {
    const map = new Map<number, AdminUserOut>();
    for (const u of adminUsersRes.data?.users ?? []) if (u.id != null) map.set(u.id, u);
    return map;
  }, [adminUsersRes.data]);
  const playerOnlyUsers = useMemo(() => (adminUsersRes.data?.users ?? []).filter((u) => !u.in_hub), [adminUsersRes.data]);

  const normalizedQ = query.trim().toLowerCase();
  const filteredPlayerOnly = useMemo(
    () => (normalizedQ ? playerOnlyUsers.filter((pu) => `${pu.username} ${pu.name ?? ''}`.toLowerCase().includes(normalizedQ)) : playerOnlyUsers),
    [playerOnlyUsers, normalizedQ],
  );
  const filteredUsers = useMemo(() => {
    let list = all;
    if (tab === 'online') list = list.filter((u) => u.online);
    if (me.is_admin && roleFilter !== 'all') list = list.filter((u) => u.role === roleFilter);
    if (normalizedQ) {
      list = list.filter((u) => [u.username, u.bio ?? '', ...u.top_genres, adminById.get(u.id)?.name ?? '', adminById.get(u.id)?.email ?? ''].join(' ').toLowerCase().includes(normalizedQ));
    }
    if (tab !== 'taste') return list;
    return [...list].sort((a, b) => (a.id === me.id ? 1 : b.id === me.id ? -1 : (b.match_pct ?? -1) - (a.match_pct ?? -1) || a.username.localeCompare(b.username, 'ru')));
  }, [all, tab, me.is_admin, me.id, roleFilter, normalizedQ, adminById]);

  const filteredActiveInvites = useMemo(() => (normalizedQ ? activeInvites.filter((inv) => `${inv.code} ${inv.note ?? ''}`.toLowerCase().includes(normalizedQ)) : activeInvites), [activeInvites, normalizedQ]);
  const filteredPastInvites = useMemo(() => (normalizedQ ? pastInvites.filter((inv) => `${inv.code} ${inv.note ?? ''} ${inv.used_by ?? ''}`.toLowerCase().includes(normalizedQ)) : pastInvites), [pastInvites, normalizedQ]);
  const tabs = useMemo<UnderlineTabOption<UsersTab>[]>(() => {
    const base: UnderlineTabOption<UsersTab>[] = [
      { value: 'all', label: 'Все', count: all.length || null },
      { value: 'online', label: 'В сети', count: onlineCount, dot: onlineCount > 0 },
      { value: 'taste', label: 'По вкусу' },
    ];
    if (canInvite) base.push({ value: 'invites', label: 'Приглашения', count: activeInvites.length, accentCount: true });
    return base;
  }, [all.length, onlineCount, canInvite, activeInvites.length]);

  const revokeInvite = async (inv: InviteOut) => {
    const ok = await confirmDialog({ title: 'Отозвать приглашение?', body: `Код ${inv.code}${inv.note ? ` (${inv.note})` : ''} перестанет действовать.`, okLabel: 'Отозвать', danger: true });
    if (ok && await attempt(() => api.deleteInvite(inv.id), 'Приглашение отозвано')) {
      invitesRes.setData((prev) => prev?.filter((i) => i.id !== inv.id));
    }
  };
  const quickCopyInvite = async (inv: InviteOut) => {
    const ok = await copyText(inviteShareUrl(inv, me.public_hub_url || window.location.origin));
    toast(ok ? 'Ссылка скопирована' : 'Не удалось скопировать', ok ? 'success' : 'error');
  };

  const splitByStatus = tab === 'all' && !normalizedQ && roleFilter === 'all';
  return (
    <div className="mx-auto max-w-5xl pb-10">
      <PageHeader
        title="Люди"
        sub={all.length > 0 ? `${all.length} ${plural(all.length, ['участник', 'участника', 'участников'])} · ${onlineCount} в сети` : undefined}
        back="/home"
        right={
          <div className="mr-1 flex items-center gap-1">
            {!desktop && (
              <IconButton icon="search" size={19} label={tab === 'invites' ? 'Поиск приглашений' : 'Поиск людей'}
                onClick={() => { primeMobileSearchFocus(); setMobileSearchOpen(true); setMobileSearchSeq((n) => n + 1); }}
                className={mobileSearchOpen || query.trim() ? '!text-accent' : 'text-muted hover:text-fg'} />
            )}
            <Button small variant="outline" icon="nodes" onClick={() => navigate('/community/map')} className="max-sm:hidden">
              Карта вкусов
            </Button>
            <IconButton icon="nodes" size={19} label="Карта вкусов" onClick={() => navigate('/community/map')} className="text-muted hover:text-fg sm:hidden" />
            {canInvite && (
              <>
                <Button small variant="primary" icon="plus" onClick={() => setCreatingInvite(true)} className="max-sm:hidden">
                  Пригласить
                </Button>
                <IconButton icon="plus" size={20} label="Пригласить" onClick={() => setCreatingInvite(true)} className="!text-accent sm:hidden" />
              </>
            )}
            {me.is_admin && <IconButton icon="chart" size={19} label="Аналитика и отчёты" onClick={analyticsMenu.fromButton} className="text-muted hover:text-fg" />}
          </div>
        }
      />

      <div className="space-y-4 px-4 pt-1 lg:px-6">
        <UnderlineTabs label="Разделы списка людей" value={tab} options={tabs} onChange={(next) => setUrlQuery({ tab: next === defaultTab ? null : next })} />
        <UsersFilterBar
          desktop={desktop} isAdmin={me.is_admin} tab={tab} query={query} roleFilter={roleFilter}
          mobileSearchOpen={mobileSearchOpen} mobileSearchSeq={mobileSearchSeq} adminSummary={adminUsersRes.data}
          onQueryChange={setQuery} onRoleFilterChange={setRoleFilter} onMobileClose={() => { setMobileSearchOpen(false); setQuery(''); }}
        />
        {tab === 'invites' && canInvite ? (
          <InvitesSection
            loading={invitesRes.loading} error={invitesRes.error} hasData={Boolean(invitesRes.data)} normalizedQ={normalizedQ}
            activeInvites={filteredActiveInvites} pastInvites={filteredPastInvites} onRetry={() => invitesRes.reload()}
            onCreate={() => setCreatingInvite(true)} onShow={setShownInvite} onCopy={(inv) => void quickCopyInvite(inv)} onRevoke={(inv) => void revokeInvite(inv)}
          />
        ) : (
          <MembersSection
            loading={usersRes.loading} error={usersRes.error} hasAny={all.length > 0} tab={tab} normalizedQ={normalizedQ}
            roleFilter={roleFilter} isAdmin={me.is_admin} meId={me.id} splitByStatus={splitByStatus}
            onlineRows={splitByStatus ? filteredUsers.filter((u) => u.online) : []}
            offlineRows={splitByStatus ? filteredUsers.filter((u) => !u.online) : []}
            filteredUsers={filteredUsers} playerOnlyUsers={filteredPlayerOnly} adminById={adminById}
            onRetry={() => usersRes.reload()} onOpenAccess={setAccessTarget}
          />
        )}
      </div>

      {analyticsMenu.shown && (
        <ContextMenu at={analyticsMenu.at} head={{ title: 'Аналитика сервера' }} onClose={analyticsMenu.close} entries={[
          { icon: 'history', label: 'Аналитика пользователей', onSelect: () => navigate('/admin/insights') },
          { icon: 'heart', label: 'Веса песен у всех', onSelect: () => navigate('/admin/taste') },
          'sep',
          { icon: 'refresh', label: 'Обновить список', onSelect: () => { usersRes.reload(true); if (canInvite) invitesRes.reload(true); if (me.is_admin) adminUsersRes.reload(true); } },
        ]} />
      )}
      <CreateInviteSheet open={creatingInvite} onClose={() => setCreatingInvite(false)} onCreated={(inv) => { setCreatingInvite(false); invitesRes.setData((prev) => [inv, ...(prev ?? [])]); setShownInvite(inv); }} />
      <InviteShareSheet invite={shownInvite} onClose={() => setShownInvite(undefined)} />
      <UserAccessSheet userId={accessTarget?.id ?? null} username={accessTarget?.username} onClose={() => setAccessTarget(null)} onUpdated={() => { usersRes.reload(true); adminUsersRes.reload(true); }} />
    </div>
  );
}
