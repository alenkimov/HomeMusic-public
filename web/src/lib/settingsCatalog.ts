import type { MeOut } from '../api/types';
import type { IconName } from '../components/Icon';
import { isDesktop } from './desktop';
import { effectiveRole, hasAnyPerm, isStaff, type PermissionKey } from './permissions';

export type SettingsTabId =
  | 'account'
  | 'audio'
  | 'lyrics'
  | 'appearance'
  | 'storage'
  | 'services'
  | 'device';

export interface SettingsTabMeta {
  id: SettingsTabId;
  title: string;
  subtitle: string;
  icon: IconName;
}

export const SETTINGS_TABS: readonly SettingsTabMeta[] = [
  {
    id: 'account',
    title: 'Аккаунт и вход',
    subtitle: 'Пароль, Telegram, почта, Passkey, сессии',
    icon: 'shield',
  },
  {
    id: 'audio',
    title: 'Звук и воспроизведение',
    subtitle: 'Громкость −14 LUFS, эквалайзер, кроссфейд',
    icon: 'equalizer',
  },
  {
    id: 'lyrics',
    title: 'Тексты и караоке',
    subtitle: 'Перевод строк, фуригана, караоке в панели',
    icon: 'lyrics',
  },
  {
    id: 'appearance',
    title: 'Оформление',
    subtitle: 'Акцентный цвет, иконка под бит, стекло плеера',
    icon: 'palette',
  },
  {
    id: 'storage',
    title: 'Память и офлайн',
    subtitle: 'Кеш прослушанного и скачанные списки',
    icon: 'hardDrive',
  },
  {
    id: 'services',
    title: 'Сервисы и перенос',
    subtitle: 'Spotify, Яндекс, ВК, Telegram, «Сейчас играет»',
    icon: 'link',
  },
  {
    id: 'device',
    title: 'Устройство и обновления',
    subtitle: 'Версия, установщики и «Что нового»',
    icon: 'devices',
  },
];

export function parseSettingsTab(raw: string | null): SettingsTabId | null {
  if (!raw) return null;
  return SETTINGS_TABS.some((t) => t.id === raw) ? (raw as SettingsTabId) : null;
}

export interface SettingsSearchItem {
  id: string;
  title: string;
  subtitle: string;
  section: string;
  to: string;
  icon: IconName;
  keywords: readonly string[];
  requireAdmin?: boolean;
  requireStaff?: boolean;
  requirePerms?: readonly PermissionKey[];
  desktopOnly?: boolean;
  mobileOnly?: boolean;
}

export const SETTINGS_SEARCH_ITEMS: readonly SettingsSearchItem[] = [
  {
    id: 'account-password',
    title: 'Пароль аккаунта и Subsonic',
    subtitle: 'Смена пароля и восстановление доступа',
    section: 'Аккаунт и вход',
    to: '/settings?tab=account',
    icon: 'shield',
    keywords: ['пароль', 'сменить пароль', 'восстановление', 'subsonic', 'navidrome', 'вход'],
  },
  {
    id: 'account-telegram',
    title: 'Привязка Telegram и вход в 1 касание',
    subtitle: 'Быстрый вход и сброс пароля через бота',
    section: 'Аккаунт и вход',
    to: '/settings?tab=account',
    icon: 'shield',
    keywords: ['телеграм', 'telegram', 'тг', 'tg', 'привязка', 'бот', 'вход'],
  },
  {
    id: 'account-email',
    title: 'Почта для входа и восстановления',
    subtitle: 'Привязка и смена электронного адреса',
    section: 'Аккаунт и вход',
    to: '/settings?tab=account',
    icon: 'shield',
    keywords: ['почта', 'email', 'e-mail', 'код', 'письмо'],
  },
  {
    id: 'account-passkey-tokens',
    title: 'Passkey, API-токены (hm_pat) и активные сессии',
    subtitle: 'Ключи доступа без пароля и выход на других устройствах',
    section: 'Аккаунт и вход',
    to: '/settings?tab=account',
    icon: 'key',
    keywords: ['passkey', 'паскей', 'face id', 'отпечаток', 'токен', 'token', 'hm_pat', 'api', 'сессии', 'устройства', 'выйти'],
  },
  {
    id: 'audio-loudness',
    title: 'Выравнивание громкости (−14 LUFS)',
    subtitle: 'Единая громкость без резких перепадов и перегруза',
    section: 'Звук и воспроизведение',
    to: '/settings?tab=audio',
    icon: 'volume',
    keywords: ['громкость', 'lufs', 'выравнивание', 'нормализация', 'звук', 'тише', 'громче'],
  },
  {
    id: 'audio-eq',
    title: 'Эквалайзер (10 полос)',
    subtitle: 'Бас, вокал, электроника, ночной и свои пресеты',
    section: 'Звук и воспроизведение',
    to: '/settings?tab=audio',
    icon: 'equalizer',
    keywords: ['эквалайзер', 'eq', 'бас', 'басы', 'частоты', 'пресет', 'звук', 'наушники'],
  },
  {
    id: 'audio-crossfade',
    title: 'Плавный переход и умные переходы',
    subtitle: 'Наложение треков и пропуск тишины на краях',
    section: 'Звук и воспроизведение',
    to: '/settings?tab=audio',
    icon: 'crossfade',
    keywords: ['кроссфейд', 'crossfade', 'плавный переход', 'переход', 'тишина', 'наложение', 'паузы'],
  },
  {
    id: 'audio-hidden',
    title: 'Скрытые треки и артисты',
    subtitle: 'Что не попадает в «Мою волну» и миксы',
    section: 'Звук и воспроизведение',
    to: '/hidden',
    icon: 'ban',
    keywords: ['скрытое', 'скрытые', 'бан', 'дизлайк', 'не нравится', 'пропускать'],
  },
  {
    id: 'lyrics-translate',
    title: 'Перевод песен и знакомые языки',
    subtitle: 'Выбор языка перевода, подача под строкой или вместо оригинала',
    section: 'Тексты и караоке',
    to: '/settings?tab=lyrics',
    icon: 'lyrics',
    keywords: ['перевод', 'тексты', 'текст', 'песни', 'язык', 'строки', 'субтитры'],
  },
  {
    id: 'lyrics-reading',
    title: 'Транскрипция азиатских песен и размытие строк',
    subtitle: 'Фуригана, произношение латиницей и фокус на активной строке караоке',
    section: 'Тексты и караоке',
    to: '/settings?tab=lyrics',
    icon: 'lyrics',
    keywords: ['караоке', 'фуригана', 'латиница', 'ромадзи', 'транскрипция', 'размытие', 'японский', 'корейский'],
  },
  {
    id: 'lyrics-karaoke-dock',
    title: 'Караоке в панели плеера и лента при перемотке',
    subtitle: 'Слова вместо кнопок и анимация подсказки на ПК',
    section: 'Тексты и караоке',
    to: '/settings?tab=lyrics',
    icon: 'lyrics',
    keywords: ['караоке', 'лента', 'барабан', 'перемотка', 'плеер', 'строка'],
    desktopOnly: true,
  },
  {
    id: 'appearance-theme',
    title: 'Акцентный цвет, логотип и живая иконка под бит',
    subtitle: 'Палитра интерфейса, своя SVG-иконка и пульсация в такт',
    section: 'Оформление',
    to: '/settings?tab=appearance',
    icon: 'palette',
    keywords: ['оформление', 'тема', 'цвет', 'акцент', 'палитра', 'иконка', 'бит', 'логотип'],
  },
  {
    id: 'appearance-glass',
    title: 'Стекло карточек плеера, списки и шкала годов',
    subtitle: 'Светлое и тёмное стекло, раздел «Для вас», фильтры и быстрая шкала справа',
    section: 'Оформление',
    to: '/settings?tab=appearance',
    icon: 'palette',
    keywords: ['стекло', 'liquid', 'glass', 'карточки', 'фильтры', 'для вас', 'плитки', 'шкала', 'годы'],
  },
  {
    id: 'appearance-mobile-gestures',
    title: 'Анимация свайпа в очередь и живая лента фильтров',
    subtitle: 'Отклик нижнего плеера при свайпе и инерция тегов на телефоне',
    section: 'Оформление',
    to: '/settings?tab=appearance',
    icon: 'queueNext',
    keywords: ['свайп', 'жесты', 'очередь', 'живая лента', 'волна тегов'],
    mobileOnly: true,
  },
  {
    id: 'storage-offline',
    title: 'Кеш прослушанного, «Любимое» и офлайн-волна',
    subtitle: 'Шкала памяти устройства, авто-кеш и скачанные списки',
    section: 'Память и офлайн',
    to: '/settings?tab=storage',
    icon: 'hardDrive',
    keywords: ['кэш', 'кеш', 'память', 'офлайн', 'без сети', 'место', 'гб', 'скачанное', 'хранилище', 'волна'],
  },
  {
    id: 'storage-downloads',
    title: 'Очередь загрузок',
    subtitle: 'Активные скачивания и треки, ждущие выбора',
    section: 'Память и офлайн',
    to: '/downloads',
    icon: 'download',
    keywords: ['загрузки', 'скачивание', 'очередь', 'скачать'],
  },
  {
    id: 'services-import',
    title: 'Перенос из Spotify, Яндекс Музыки и ВКонтакте',
    subtitle: 'Плейлисты, любимые треки, история Spotify и загрузка файлов',
    section: 'Сервисы и перенос',
    to: '/settings?tab=services',
    icon: 'transfer',
    keywords: ['перенос', 'импорт', 'spotify', 'яндекс', 'вк', 'vk', 'загрузить', 'файлы', 'mp3', 'flac'],
  },
  {
    id: 'services-connections',
    title: 'Сторонние сервисы, Telegram-бот и «Сейчас играет»',
    subtitle: 'Last.fm, ListenBrainz, отправка треков и SVG-баннер статуса',
    section: 'Сервисы и перенос',
    to: '/settings?tab=services',
    icon: 'link',
    keywords: ['подключения', 'интеграции', 'скробблинг', 'lastfm', 'listenbrainz', 'сейчас играет', 'discord', 'svg', 'баннер', 'navidrome'],
  },
  {
    id: 'device-updates',
    title: 'Приложения Android, iPhone, Windows и обновления',
    subtitle: 'Установщики, адрес сервера, батарея и «Что нового»',
    section: 'Устройство и обновления',
    to: '/settings?tab=device',
    icon: 'devices',
    keywords: ['устройство', 'обновление', 'версия', 'android', 'apk', 'iphone', 'ios', 'ipa', 'windows', 'exe', 'pwa', 'батарея', 'что нового'],
  },
  {
    id: 'quick-history',
    title: 'История прослушиваний',
    subtitle: 'Недавно игравшие треки',
    section: 'Быстрый доступ',
    to: '/history',
    icon: 'history',
    keywords: ['история', 'недавние', 'слушал'],
  },
  {
    id: 'quick-taste',
    title: 'Настройка вкуса и любимые исполнители',
    subtitle: 'Выбор артистов для рекомендаций и волны',
    section: 'Быстрый доступ',
    to: '/taste',
    icon: 'mix',
    keywords: ['вкус', 'рекомендации', 'волна', 'исполнители'],
  },
  {
    id: 'curator-tidy',
    title: 'Наведение порядка и жалобы (Tidy)',
    subtitle: 'Дубликаты, слияния и разбор жалоб в медиатеке',
    section: 'Куратор медиатеки',
    to: '/tidy',
    icon: 'wand',
    keywords: ['tidy', 'порядок', 'наведение порядка', 'жалобы', 'дубликаты', 'куратор'],
    requireStaff: true,
    requirePerms: ['manage_tidy'],
  },
  {
    id: 'curator-quality',
    title: 'Улучшение качества аудиофайлов',
    subtitle: 'Замена слабых MP3/AAC на более высокий битрейт',
    section: 'Куратор медиатеки',
    to: '/quality',
    icon: 'equalizer',
    keywords: ['качество', 'битрейт', 'flac', 'замена', 'аудиофайлы'],
    requireStaff: true,
    requirePerms: ['manage_files'],
  },
  {
    id: 'curator-files',
    title: 'Все файлы медиатеки и Корзина',
    subtitle: 'Обзор файлов на диске и восстановление удалённого',
    section: 'Куратор медиатеки',
    to: '/files',
    icon: 'folder',
    keywords: ['файлы', 'корзина', 'диск', 'удалить'],
    requireStaff: true,
    requirePerms: ['manage_files', 'delete_files'],
  },
  {
    id: 'admin-server',
    title: 'Управление сервером, GPU и фоновые задачи',
    subtitle: 'Режим 24/7 или тихое расписание для тяжёлых задач',
    section: 'Управление сервером',
    to: '/admin',
    icon: 'server',
    keywords: ['сервер', 'gpu', 'фоновая работа', 'расписание', 'тихий режим', 'нагрев', 'ядро'],
    requireAdmin: true,
  },
  {
    id: 'admin-checks',
    title: 'Проверка внешних сервисов',
    subtitle: 'Ночной и ручной мониторинг каталогов и парсеров',
    section: 'Управление сервером',
    to: '/admin/checks',
    icon: 'activity',
    keywords: ['проверка сервисов', 'мониторинг', 'статус', 'ошибки'],
    requireAdmin: true,
  },
  {
    id: 'admin-about',
    title: 'О сервере и обновления ядра (yt-dlp)',
    subtitle: 'Версия сборки, коммит и состояние зависимостей',
    section: 'Управление сервером',
    to: '/admin/about',
    icon: 'server',
    keywords: ['о сервере', 'yt-dlp', 'версия сервера', 'коммит'],
    requireAdmin: true,
  },
  {
    id: 'admin-outbound',
    title: 'Прокси и журнал внешних запросов',
    subtitle: 'Маршрутизация сервисов, лимиты 429 и диагностика',
    section: 'Управление сервером',
    to: '/admin/outbound',
    icon: 'globe',
    keywords: ['прокси', 'proxy', 'запросы', 'журнал', 'сеть', '429'],
    requireAdmin: true,
  },
  {
    id: 'admin-backup',
    title: 'Резервные копии базы (Google Диск)',
    subtitle: 'Расписание бэкапов, проверка и откат',
    section: 'Управление сервером',
    to: '/admin/backup',
    icon: 'database',
    keywords: ['бэкап', 'резервные копии', 'backup', 'google диск', 'откат'],
    requireAdmin: true,
  },
  {
    id: 'admin-lyrics-sources',
    title: 'Источники текстов и ИИ-перевод Хаба',
    subtitle: 'Приоритет парсеров и стенд проверки караоке',
    section: 'Управление сервером',
    to: '/lyrics-sources',
    icon: 'lyrics',
    keywords: ['источники текстов', 'парсеры', 'genius', 'musixmatch', 'lrclib', 'стенд', 'было стало'],
    requireAdmin: true,
  },
  {
    id: 'admin-users',
    title: 'Участники и приглашения',
    subtitle: 'Права доступа, квоты диска и ссылки-приглашения',
    section: 'Управление',
    to: '/admin?tab=users',
    icon: 'users',
    keywords: ['участники', 'пользователи', 'приглашения', 'инвайты', 'квоты'],
    requireStaff: true,
    requirePerms: ['invite_users'],
  },
  {
    id: 'admin-analytics',
    title: 'Аналитика прослушиваний и матрица вкусов',
    subtitle: 'Активность участников, ИИ-отчёты и веса вкусов',
    section: 'Управление сервером',
    to: '/admin?tab=users',
    icon: 'chart',
    keywords: ['аналитика', 'статистика сервера', 'insights', 'ии', 'матрица', 'веса', 'вкусы'],
    requireAdmin: true,
  },
];

function normalizeRu(text: string): string {
  return text.toLowerCase().replace(/ё/g, 'е').trim();
}

function withinOneTypo(a: string, b: string): boolean {
  if (Math.abs(a.length - b.length) > 1) return false;
  let i = 0;
  let j = 0;
  let edits = 0;
  while (i < a.length && j < b.length) {
    if (a[i] === b[j]) {
      i++;
      j++;
      continue;
    }
    if (++edits > 1) return false;
    if (a.length > b.length) i++;
    else if (b.length > a.length) j++;
    else {
      i++;
      j++;
    }
  }
  if (i < a.length || j < b.length) edits++;
  return edits <= 1;
}

function scoreToken(token: string, words: readonly string[], fullBlob: string): number {
  if (words.some((w) => w.startsWith(token))) return 4;
  if (fullBlob.includes(token)) return 3;
  if (token.length >= 4 && words.some((w) => w.length >= 4 && withinOneTypo(token, w))) return 1;
  return 0;
}

export function canSeeSettingsItem(item: SettingsSearchItem, me: Pick<MeOut, 'is_admin' | 'role' | 'permissions'> | null | undefined): boolean {
  if (item.requireAdmin && effectiveRole(me) !== 'admin') return false;
  if (item.requireStaff && !isStaff(me)) return false;
  if (item.requirePerms && item.requirePerms.length > 0 && !hasAnyPerm(me, ...item.requirePerms)) return false;
  const desktop = isDesktop();
  if (item.desktopOnly && !desktop) return false;
  if (item.mobileOnly && desktop) return false;
  return true;
}

export function searchSettingsItems(
  rawQuery: string,
  me: Pick<MeOut, 'is_admin' | 'role' | 'permissions'> | null | undefined,
): SettingsSearchItem[] {
  const norm = normalizeRu(rawQuery);
  if (!norm) return [];
  const tokens = norm.split(/\s+/).filter(Boolean);
  if (!tokens.length) return [];

  const scored: Array<{ item: SettingsSearchItem; score: number }> = [];
  for (const item of SETTINGS_SEARCH_ITEMS) {
    if (!canSeeSettingsItem(item, me)) continue;
    const titleNorm = normalizeRu(item.title);
    const subNorm = normalizeRu(item.subtitle);
    const secNorm = normalizeRu(item.section);
    const kwNorm = item.keywords.map(normalizeRu);
    const blob = [titleNorm, subNorm, secNorm, ...kwNorm].join(' ');
    const words = blob.split(/[\s,()«»·/—−-]+/).filter(Boolean);

    let total = 0;
    let allMatched = true;
    for (const tok of tokens) {
      const s = scoreToken(tok, words, blob);
      if (s === 0) {
        allMatched = false;
        break;
      }
      total += s + (titleNorm.includes(tok) ? 2 : 0);
    }
    if (allMatched) scored.push({ item, score: total });
  }

  scored.sort((a, b) => b.score - a.score);
  return scored.map((x) => x.item);
}
