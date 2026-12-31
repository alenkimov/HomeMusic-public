import { useEffect } from 'react';
import { api } from '../api/client';
import { BackgroundPolicyCard } from '../components/BackgroundPolicyCard';
import { SettingsGroup, SettingsItem } from '../components/SettingsSections';
import { PageHeader, UnderlineTabs } from '../components/ui';
import { effectiveRole, hasAnyPerm, hasPerm, isStaff } from '../lib/permissions';
import { useHubQuery } from '../lib/query';
import { qk } from '../lib/queryKeys';
import { useHubReachable } from '../lib/reach';
import { navigate, useRoute } from '../lib/router';
import { useSession } from '../lib/session';

type AdminTabId = 'server' | 'users' | 'infra' | 'curator';

interface AdminTabMeta {
  id: AdminTabId;
  label: string;
}

const ALL_ADMIN_TABS: readonly AdminTabMeta[] = [
  { id: 'server', label: 'Сервер и GPU' },
  { id: 'users', label: 'Участники и аналитика' },
  { id: 'infra', label: 'Сеть, бэкапы и парсеры' },
  { id: 'curator', label: 'Куратор медиатеки' },
];

function AdminServerTab({ checksWrong, behind }: { checksWrong: number; behind: number }) {
  return (
    <div className="space-y-6">
      <SettingsGroup title="Состояние и обновления">
        <SettingsItem
          icon="activity"
          title="Проверка внешних сервисов"
          subtitle="Ночной и ручной мониторинг каталогов и парсеров"
          badge={checksWrong > 0 ? String(checksWrong) : undefined}
          badgeTone="warn"
          to="/admin/checks"
        />
        <SettingsItem
          icon="server"
          title="О сервере и обновления ядра (yt-dlp)"
          subtitle="Версия сборки, коммит и состояние зависимостей"
          badge={behind > 0 ? String(behind) : undefined}
          badgeTone="warn"
          to="/admin/about"
        />
      </SettingsGroup>
      <BackgroundPolicyCard />
    </div>
  );
}

function AdminUsersTab({ isAdmin }: { isAdmin: boolean }) {
  return (
    <div className="space-y-6">
      <SettingsGroup title="Сообщество и аналитика">
        <SettingsItem
          icon="users"
          title="Управление участниками, квотами и приглашениями"
          subtitle="Права доступа, квоты диска и ссылки-приглашения"
          to="/users"
        />
        {isAdmin && (
          <>
            <SettingsItem
              icon="chart"
              title="Аналитика прослушиваний и ИИ"
              subtitle="Активность участников, волны и отчёты сервера"
              to="/admin/insights"
            />
            <SettingsItem
              icon="nodes"
              title="Матрица и веса вкусов"
              subtitle="Совместимость вкусов и распределение рекомендаций"
              to="/admin/taste"
            />
          </>
        )}
      </SettingsGroup>
    </div>
  );
}

function AdminInfraTab({ backupWord }: { backupWord: string | undefined }) {
  return (
    <div className="space-y-6">
      <SettingsGroup title="Сеть и хранилище">
        <SettingsItem
          icon="globe"
          title="Прокси и журнал внешних запросов"
          subtitle="Привязка прокси к сервисам и ошибки 429"
          to="/admin/outbound"
        />
        <SettingsItem
          icon="database"
          title="Резервные копии базы (Google Диск)"
          subtitle="Автокопии, проверка целостности и откат"
          badge={backupWord}
          badgeTone="warn"
          to="/admin/backup"
        />
      </SettingsGroup>
      <SettingsGroup title="Тексты и караоке Хаба">
        <SettingsItem
          icon="lyrics"
          title="Источники текстов и караоке"
          subtitle="Порядок парсеров, ИИ-перевод и фоновый поиск"
          to="/lyrics-sources"
        />
        <SettingsItem
          icon="lyrics"
          title="Стенд проверки караоке (Было ↔ Стало)"
          subtitle="Сравнение разметки по вокалу"
          to="/lyrics-lab"
        />
      </SettingsGroup>
    </div>
  );
}

function AdminCuratorTab({
  canTidy,
  canQuality,
  canFiles,
  canEditMeta,
  tidyWaiting,
  qualityValue,
}: {
  canTidy: boolean;
  canQuality: boolean;
  canFiles: boolean;
  canEditMeta: boolean;
  tidyWaiting: number;
  qualityValue: string | undefined;
}) {
  return (
    <div className="space-y-6">
      <SettingsGroup title="Куратор медиатеки">
        {canTidy && (
          <>
            <SettingsItem
              icon="wand"
              title="Наведение порядка"
              subtitle="Дубликаты, объединения и разбор жалоб слушателей"
              badge={tidyWaiting > 0 ? (tidyWaiting > 99 ? '99+' : String(tidyWaiting)) : undefined}
              to="/tidy"
            />
            <SettingsItem
              icon="shield"
              title="Правила доверия авто-уборки"
              subtitle="Какие исправления применяются без подтверждения"
              to="/tidy/trust"
            />
            <SettingsItem
              icon="history"
              title="Журнал изменений медиатеки"
              subtitle="История объединений и правок с возможностью отката"
              to="/tidy/journal"
            />
          </>
        )}
        {canQuality && (
          <SettingsItem
            icon="equalizer"
            title="Улучшение качества аудиофайлов"
            subtitle="Поиск и замена слабых записей на более высокий битрейт"
            value={qualityValue}
            to="/quality"
          />
        )}
        {canFiles && (
          <SettingsItem
            icon="folder"
            title="Все файлы медиатеки и Корзина"
            subtitle="Файлы на диске сервера и восстановление удалённого"
            to="/files"
          />
        )}
        {canEditMeta && (
          <SettingsItem
            icon="ban"
            title="Скрытые из поиска артисты и тёзки"
            subtitle="Общие правила скрытия профилей и чужих релизов"
            to="/hidden"
          />
        )}
      </SettingsGroup>
    </div>
  );
}

export function AdminPage() {
  const { me } = useSession();
  const route = useRoute();
  const online = useHubReachable();

  const staff = isStaff(me);
  const isAdmin = effectiveRole(me) === 'admin';
  const canInvite = hasPerm(me, 'invite_users');
  const canTidy = hasPerm(me, 'manage_tidy');
  const canQuality = hasPerm(me, 'manage_files');
  const canFiles = hasAnyPerm(me, 'manage_files', 'delete_files');
  const canEditMeta = hasPerm(me, 'edit_metadata');
  const showCuratorTab = canTidy || canQuality || canFiles || canEditMeta;

  useEffect(() => {
    if (!staff) navigate('/settings', { replace: true });
  }, [staff]);

  const backup = useHubQuery({
    queryKey: qk.system.backup(),
    queryFn: (s) => api.backup(s),
    enabled: online && isAdmin,
    keep: 'menu:backup',
  }).data;
  const behind = useHubQuery({
    queryKey: qk.system.updates(),
    queryFn: (s) => api.updates(s),
    enabled: online && isAdmin,
    keep: 'menu:updates',
  }).data?.outdated.length ?? 0;
  const checksWrong = useHubQuery({
    queryKey: qk.system.serviceChecks(),
    queryFn: (s) => api.serviceChecks(s),
    enabled: online && isAdmin,
    keep: 'menu:checks',
  }).data?.attention ?? 0;
  const tidyWaiting = useHubQuery({
    queryKey: qk.tidy.overview(),
    queryFn: (s) => api.tidy(s),
    enabled: online && canTidy,
    keep: 'menu:tidy',
  }).data?.total ?? 0;
  const quality = useHubQuery({
    queryKey: qk.system.quality(),
    queryFn: (s) => api.quality(s),
    enabled: online && canQuality,
    keep: 'menu:quality',
  }).data;

  if (!staff) return null;

  const allowedTabs = ALL_ADMIN_TABS.filter((t) => {
    if (t.id === 'server' || t.id === 'infra') return isAdmin;
    if (t.id === 'users') return isAdmin || canInvite;
    return showCuratorTab;
  });

  if (!allowedTabs.length) return null;

  const requestedTab = route.query.get('tab') as AdminTabId | null;
  const defaultTab: AdminTabId = isAdmin ? 'server' : showCuratorTab ? 'curator' : 'users';
  const activeTab: AdminTabId = allowedTabs.some((t) => t.id === requestedTab)
    ? (requestedTab as AdminTabId)
    : (allowedTabs.find((t) => t.id === defaultTab)?.id ?? allowedTabs[0].id);

  const backupWord = !backup ? undefined : !backup.connected ? 'не настроены' : backup.stale || backup.error ? 'не отправляются' : undefined;
  const waiting = (quality?.rows ?? []).filter((r) => r.state === 'found').length;
  const weak = quality?.weak ?? 0;
  const qualityValue = waiting ? `ждут решения: ${waiting}` : weak ? `слабых: ${weak}` : undefined;

  const options = allowedTabs.map((t) => {
    const label = t.id === 'users' && !isAdmin ? 'Приглашения и участники' : t.label;
    if (t.id === 'server' && checksWrong + behind > 0) {
      return { value: t.id, label, count: checksWrong + behind, urgent: true };
    }
    if (t.id === 'infra' && backupWord) {
      return { value: t.id, label, dot: true };
    }
    if (t.id === 'curator' && tidyWaiting > 0) {
      return {
        value: t.id,
        label,
        count: tidyWaiting > 99 ? 99 : tidyWaiting,
        countSuffix: tidyWaiting > 99 ? '+' : undefined,
        accentCount: true,
      };
    }
    return { value: t.id, label };
  });

  return (
    <div className="pb-10">
      <PageHeader title={isAdmin ? 'Управление сервером' : 'Куратор медиатеки'} back="/settings" />
      <div className="space-y-6 px-4 lg:px-6">
        <UnderlineTabs<AdminTabId>
          idPrefix="admin-tab"
          panelIdPrefix="admin-panel"
          label="Разделы управления"
          value={activeTab}
          options={options}
          onChange={(next) => navigate(`/admin?tab=${next}`, { replace: true })}
        />

        <div
          id={`admin-panel-${activeTab}`}
          role="tabpanel"
          aria-labelledby={`admin-tab-${activeTab}`}
        >
          {activeTab === 'server' && isAdmin && <AdminServerTab checksWrong={checksWrong} behind={behind} />}
          {activeTab === 'users' && (isAdmin || canInvite) && <AdminUsersTab isAdmin={isAdmin} />}
          {activeTab === 'infra' && isAdmin && <AdminInfraTab backupWord={backupWord} />}
          {activeTab === 'curator' && showCuratorTab && (
            <AdminCuratorTab
              canTidy={canTidy}
              canQuality={canQuality}
              canFiles={canFiles}
              canEditMeta={canEditMeta}
              tidyWaiting={tidyWaiting}
              qualityValue={qualityValue}
            />
          )}
        </div>
      </div>
    </div>
  );
}
