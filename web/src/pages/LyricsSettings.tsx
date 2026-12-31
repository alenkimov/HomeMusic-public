import { useState } from 'react';
import { api } from '../api/client';
import { Badge, Button, ChoicePills, ErrorState, IconButton, Loading, Notice, PageHeader, Switch, cx } from '../components/ui';
import { pctLabel } from '../lib/format';
import { useInterval } from '../lib/hooks';
import { useHubQuery } from '../lib/query';
import { queryClient } from '../lib/queryClient';
import { qk } from '../lib/queryKeys';
import type { LyricsSettings } from '../lib/lyrics';
import { Link } from '../lib/router';
import { invalidateLyrics } from '../lib/trackLyrics';
import { attempt, confirmDialog, toast } from '../lib/ui';
import { ServiceBadge } from '../components/ServiceBadge';

/** The admin's «Тексты песен»: which sources the Hub asks for lyrics and in what order (the first that has a text
 * wins), how many of the library's tracks have a text in the database, when a miss is looked for again, and the
 * search for the whole library. The sources are the server's: every user gets the texts they find. */

const HINTS: Record<string, { text: string; tag: string; warn?: boolean }> = {
  spicylyrics: { text: 'Послоговые тексты с дуэтами и бэк-вокалом (SPICY_LYRICS_API_KEY в .env)', tag: 'Developer API' },
  lrcred: { text: 'Apple Music TTML по ISRC: слоги, дуэты (лево/право) и бэк-вокал', tag: 'по слогам' },
  lyricsplus: { text: 'Послоговые тексты, дуэты и бэк-вокал из открытого зеркала YouLy+', tag: 'по слогам' },
  yandex: { text: 'Построчные тексты Яндекс Музыки (база Musixmatch) через подключённый Плюс', tag: 'аккаунт Яндекса' },
  lrclib: { text: 'Построчные и частично пословные тексты, без ключа', tag: 'открытая база' },
  kugou: { text: 'Пословные «караоке»-тексты (KRC), огромная база мировых и азиатских хитов', tag: 'по словам', warn: true },
  netease: { text: 'Сильная база азиатской и мировой музыки, есть пословные «караоке» (YRC)', tag: 'по словам', warn: true },
  musixmatch: { text: 'Пословные и построчные тексты (авто-токен или MUSIXMATCH_TOKEN в .env)', tag: 'неофициальный API', warn: true },
  genius: { text: 'Обычный текст без таймингов — лучший для русского, андерграунда и нецензурных версий; GPU подтянет караоке', tag: 'без таймингов' },
};

function LyricsLabBanner({
  autoV2,
  busy,
  onToggleAutoV2,
}: {
  autoV2: boolean;
  busy: boolean;
  onToggleAutoV2: (next: boolean) => void;
}) {
  return (
    <div className="px-4 pb-4">
      <div className="card flex flex-wrap items-center justify-between gap-3 border border-accent/35 bg-accent/[0.07] p-3.5">
        <div className="min-w-0 flex-1 space-y-1">
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-sm font-bold">Стенд проверки текстов и караоке (Было ↔ Стало)</span>
            <Badge tone={autoV2 ? 'accent' : 'muted'}>
              {autoV2 ? 'Автоэталон v2 включён' : 'Теневой режим'}
            </Badge>
          </div>
          <p className="text-xs text-muted">
            Живое сравнение по голосу: разделение слов и таймингов, срезка краевой рекламы и обновление построчных треков до караоке по словам.
          </p>
        </div>
        <div className="flex shrink-0 flex-wrap items-center gap-3">
          <div className="flex items-center gap-2">
            <span className="text-xs font-medium text-muted">Автоэталон v2</span>
            <Switch checked={autoV2} label="Автоэталон караоке v2" disabled={busy} onChange={onToggleAutoV2} />
          </div>
          <Link to="/lyrics-lab" className="inline-flex min-h-9 shrink-0 items-center justify-center rounded-full bg-accent px-4 text-sm font-semibold text-on-accent hover:brightness-105">
            Открыть стенд
          </Link>
        </div>
      </div>
    </div>
  );
}

export function LyricsSettingsPage() {
  const res = useHubQuery({ queryKey: qk.system.lyricsSettings(), queryFn: (s) => api.lyricsSettings(s) });
  const [busy, setBusy] = useState(false);
  const [scanning, setScanning] = useState(false);
  const v = res.data;
  // while the search runs the counters move
  useInterval(() => res.reload(true), scanning ? 4000 : null);
  if (scanning && v && v.stats.unchecked === 0) setScanning(false);

  const save = async (next: LyricsSettings) => {
    res.setData(next);
    setBusy(true);
    const r = await attempt(() => api.lyricsSaveSettings({ sources: next.sources.map(({ id, on }) => ({ id, on })), retry_days: next.retry_days, on_add: next.on_add }));
    setBusy(false);
    if (r) res.setData(r);
    else res.reload(true);
  };
  const toggleAutoV2 = async (next: boolean) => {
    if (!v) return;
    if (next && !(await confirmDialog({
      title: 'Включить автоэталон v2 для всей медиатеки?',
      body: 'Новые треки будут сразу проходить через судью текстов и очистку рекламы, фоновый анализ на видеокарте обновит построчные треки до караоке по словам, а у слушателей в плеере останется лаконичное окно «Свой текст».',
      okLabel: 'Включить для всех',
    }))) return;
    setBusy(true);
    const r = await attempt(() => api.lyricsLabAutoV2(next));
    setBusy(false);
    if (r) {
      invalidateLyrics();
      void queryClient.invalidateQueries({ queryKey: qk.system.lyricsLab() });
      res.reload(true);
      toast(next ? 'Автоэталон v2 включён — фоновое обновление караоке запущено' : 'Автоэталон v2 переведён обратно в теневой режим', 'success');
    }
  };
  const move = (i: number, by: number) => {
    if (!v) return;
    const sources = [...v.sources];
    const j = i + by;
    if (j < 0 || j >= sources.length) return;
    [sources[i], sources[j]] = [sources[j], sources[i]];
    void save({ ...v, sources });
  };
  const scan = async () => {
    const r = await attempt(() => api.lyricsScan());
    if (r) {
      res.setData(r);
      setScanning(r.stats.unchecked > 0);
      toast(r.stats.unchecked ? `Ищу тексты для ${r.stats.unchecked} треков в фоне` : 'Все треки уже проверены', 'success');
    }
  };

  const retryValue: '7' | '30' | '0' | '' = v
    ? (v.retry_days === 7 ? '7' : v.retry_days === 30 ? '30' : v.retry_days === 0 ? '0' : '')
    : '';

  return (
    <div className="mx-auto max-w-3xl pb-8">
      <PageHeader title="Тексты и перевод" back="/admin?tab=infra" />
      {res.loading ? (
        <Loading />
      ) : res.error || !v ? (
        <ErrorState text={res.error ?? 'Не удалось загрузить'} onRetry={() => res.reload()} />
      ) : (
        <>
          <LyricsLabBanner autoV2={v.auto_v2} busy={busy} onToggleAutoV2={(next) => void toggleAutoV2(next)} />

          <p className="px-4 pb-3 text-sm text-muted">
            {v.auto_v2
              ? 'Хаб собирает текст сразу из нескольких источников сверху вниз, убирает рекламу и звёздочки цензуры, сверяет слова и тайминги с вокалом в записи и оставляет лучший слой караоке.'
              : 'Хаб спрашивает источники сверху вниз и берёт первый найденный текст с таймингами. Найденное хранится в Хабе и открывается сразу, без интернета.'}
          </p>
          <ul className="space-y-2 px-4" aria-label="Источники текстов">
            {v.sources.map((s, i) => {
              const h = HINTS[s.id];
              return (
                <li key={s.id} className={cx('card flex items-center gap-3 p-3', !s.on && 'opacity-55')}>
                  <span className="flex h-6 w-6 shrink-0 items-center justify-center rounded-full bg-raised text-xs text-muted">{i + 1}</span>
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-2 font-semibold">
                      <ServiceBadge service={s.id} label={s.title} />
                      {s.unavailable ? (
                        <Badge tone="warn">{s.unavailable}</Badge>
                      ) : (
                        h && <span className={cx('rounded-full px-2 py-0.5 text-[11px] font-normal', h.warn ? 'bg-warn/15 text-warn' : 'bg-accent/15 text-accent')}>{h.tag}</span>
                      )}
                    </div>
                    {h && <div className="text-xs text-muted">{h.text}</div>}
                  </div>
                  {!v.auto_v2 && (
                    <>
                      <IconButton icon="back" size={18} label={`Выше: ${s.title}`} disabled={busy || i === 0} onClick={() => move(i, -1)} className="!h-9 !w-9 rotate-90 text-muted" />
                      <IconButton icon="back" size={18} label={`Ниже: ${s.title}`} disabled={busy || i === v.sources.length - 1} onClick={() => move(i, 1)} className="!h-9 !w-9 -rotate-90 text-muted" />
                    </>
                  )}
                  <Switch checked={s.on} label={`Источник ${s.title}`} disabled={busy} onChange={(on) => void save({ ...v, sources: v.sources.map((x) => (x.id === s.id ? { ...x, on } : x)) })} />
                </li>
              );
            })}
          </ul>

          {!v.on_add && (
            <div className="px-4 pt-3">
              <Notice kind="warn">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span>Автопоиск текстов при добавлении новых треков выключен.</span>
                  <Button small variant="secondary" disabled={busy} onClick={() => void save({ ...v, on_add: true })}>
                    Включить
                  </Button>
                </div>
              </Notice>
            </div>
          )}

          <div className="grid gap-2 px-4 pt-4 md:grid-cols-2">
            <div className="card p-3">
              <div className="text-xs text-muted">В базе Хаба</div>
              <div className="text-xl font-bold">
                {v.stats.word + v.stats.synced + v.stats.plain} из {v.stats.total}
              </div>
              <div className="text-xs text-dim">
                по словам {v.stats.word} · по строкам {v.stats.synced} · без таймингов {v.stats.plain}
                <br />
                не найдено {v.stats.none} · не проверено {v.stats.unchecked}
              </div>
            </div>
            <div className="card space-y-2 p-3">
              <div className="text-xs text-muted">Повторять поиск ненайденных</div>
              <ChoicePills<'7' | '30' | '0'>
                wrap
                role="radiogroup"
                label="Как часто повторять поиск"
                value={retryValue}
                onChange={(next) => void save({ ...v, retry_days: Number(next) })}
                options={[
                  { value: '7', label: 'Раз в неделю', disabled: busy },
                  { value: '30', label: 'Раз в месяц', disabled: busy },
                  { value: '0', label: 'Никогда', disabled: busy },
                ]}
              />
            </div>
          </div>

          <Translators />

          <div className="px-4 pt-4">
            <Button block icon="refresh" busy={scanning} disabled={!v.stats.unchecked && !scanning} onClick={scan}>
              {v.stats.unchecked ? `Найти тексты для непроверенных треков (${v.stats.unchecked})` : 'Все треки проверены'}
            </Button>
          </div>
        </>
      )}
    </div>
  );
}

function formatEta(minutes: number | null | undefined): string | null {
  if (!minutes || minutes <= 0) return null;
  if (minutes < 60) return `≈ ${minutes} мин`;
  const h = Math.floor(minutes / 60);
  const m = minutes % 60;
  if (h >= 24) {
    const d = Math.floor(h / 24);
    const rh = h % 24;
    return rh ? `≈ ${d} д ${rh} ч` : `≈ ${d} д`;
  }
  return m ? `≈ ${h} ч ${m} мин` : `≈ ${h} ч`;
}

const BG_STATE_META: Record<string, { label: string; tone: 'accent' | 'warn' | 'muted' }> = {
  working: { label: 'Идёт поиск', tone: 'accent' },
  paused_user: { label: 'На паузе', tone: 'muted' },
  done: { label: 'Всё переведено', tone: 'accent' },
  idle: { label: 'Активен', tone: 'muted' },
  off: { label: 'Не настроен', tone: 'warn' },
};

/** Lyrics translation status and multi-tier translation source breakdown. */
function Translators() {
  const res = useHubQuery({ queryKey: qk.system.lyricsTranslateBg(), queryFn: (s) => api.lyricsTranslateBg(s) });
  const [toggling, setToggling] = useState(false);
  const v = res.data;
  const pollMs =
    v && v.configured && v.enabled
      ? v.state === 'working'
        ? 5000
        : v.state === 'idle'
          ? 30_000
          : null
      : null;
  useInterval(() => res.reload(true), pollMs);
  if (!v) return null;

  const barPct = v.total > 0 ? Math.min(100, (v.fresh / v.total) * 100) : 0;
  const allTranslated = (v.fresh >= v.total && v.total > 0) || v.state === 'done';
  const eta = formatEta(v.eta_minutes);
  const meta = BG_STATE_META[v.state] ?? BG_STATE_META.idle;
  const cloudModelShort = v.model ? (v.model.split('/').pop() ?? v.model) : '';

  const onToggle = async (next: boolean) => {
    setToggling(true);
    const r = await attempt(() => api.lyricsTranslateBgToggle(next));
    setToggling(false);
    if (r) {
      res.setData(r);
    }
  };

  return (
    <>
      <h3 className="px-4 pb-1 pt-6 text-base font-bold">Перевод текстов</h3>
      <p className="px-4 pb-3 text-sm text-muted">
        Приоритет отдаётся живым переводам Amalgama-Lab и Genius, затем фоновому пакетному переводу и облачной модели по запросу; ручные правки строк сохраняются.
      </p>
      <div className="px-4">
        <div className="card space-y-3 p-3.5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex flex-wrap items-center gap-2 font-semibold">
              <ServiceBadge service="llm" label="Перевод песен" />
              <Badge tone="accent">Amalgama-Lab · Genius · Пакетный ИИ</Badge>
              {v.cloud_configured && cloudModelShort && (
                <Badge tone="muted">По запросу: {cloudModelShort}</Badge>
              )}
            </div>
            <div className="flex items-center gap-2.5">
              <Badge tone={meta.tone}>{meta.label}</Badge>
              {v.configured && (
                <Switch checked={v.enabled} label="Фоновый перевод текстов" disabled={toggling} onChange={(on) => void onToggle(on)} />
              )}
            </div>
          </div>

          {v.state === 'working' && v.current_artist && v.current_title && (
            <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl bg-accent/10 px-3 py-2 text-xs">
              <span className="truncate text-fg">
                Ищет: <span className="font-semibold">{v.current_artist} — {v.current_title}</span>
              </span>
              {v.rate_per_hour != null && <span className="shrink-0 font-medium text-accent tabular-nums">~{Math.round(v.rate_per_hour)} тр/ч</span>}
            </div>
          )}

          {v.note && v.state !== 'working' && (
            <div className="rounded-xl bg-fg/5 px-3 py-2 text-xs text-muted">{v.note}</div>
          )}

          {v.total > 0 && (
            <div className="space-y-2">
              <div className="flex flex-wrap items-baseline justify-between gap-2 text-xs">
                <span className="font-medium text-fg">Переведено ({v.target.toUpperCase()})</span>
                {allTranslated ? (
                  <span className="tabular-nums text-muted">
                    <span className="text-accent">✓</span> Переведены все {v.total.toLocaleString('ru-RU')}
                  </span>
                ) : (
                  <span className="text-muted tabular-nums">
                    {v.fresh.toLocaleString('ru-RU')} из {v.total.toLocaleString('ru-RU')} · {pctLabel(v.fresh, v.total)}
                    {eta ? ` · осталось ${eta}` : ''}
                  </span>
                )}
              </div>
              {!allTranslated && (
                <div className="h-2 overflow-hidden rounded-full bg-fg/10">
                  <div className="h-full rounded-full bg-accent transition-[width] duration-500" style={{ width: `${barPct}%` }} />
                </div>
              )}
              <div className="flex flex-wrap gap-1.5 text-[11px]">
                <span className="rounded-full bg-accent/15 px-2.5 py-0.5 text-accent tabular-nums">
                  Amalgama-Lab (люди): {v.human_amalgama.toLocaleString('ru-RU')}
                </span>
                <span className="rounded-full bg-accent/15 px-2.5 py-0.5 text-accent tabular-nums">
                  Genius (люди): {v.human_genius.toLocaleString('ru-RU')}
                </span>
                <span className="rounded-full bg-fg/10 px-2.5 py-0.5 text-fg tabular-nums">
                  Пакетный ИИ: {v.helium.toLocaleString('ru-RU')}
                </span>
                {(v.cloud > 0 || v.cloud_configured) && (
                  <span className="rounded-full bg-fg/10 px-2.5 py-0.5 text-fg tabular-nums">
                    По запросу (облако): {v.cloud.toLocaleString('ru-RU')}
                  </span>
                )}
                {!allTranslated && (
                  <span className="rounded-full bg-fg/10 px-2.5 py-0.5 text-muted tabular-nums">
                    Осталось перевести: {v.untranslated.toLocaleString('ru-RU')}
                  </span>
                )}
              </div>
            </div>
          )}

          <div className="text-[11px] text-dim">
            Старые машинные и локальные переводы автоматически вычищаются и заменяются при открытии или фоновом поиске.
          </div>
        </div>
      </div>
    </>
  );
}
