import { useCallback, useEffect, useRef, useState } from 'react';
import { api } from '../api/client';
import { KIND_LABEL, type LyricsOut, type LyricsVariant } from '../lib/lyrics';
import { useSession } from '../lib/session';
import { attempt, confirmDialog, toast } from '../lib/ui';
import { Icon } from './Icon';
import { MainStar } from './MainStar';
import { ServiceBadge } from './ServiceBadge';
import { Button, Loading, Sheet, Spinner } from './ui';

type Probe = Awaited<ReturnType<typeof api.lyricsProbe>>;
interface Asked {
  id: string;
  title: string;
  /** when the source was asked (a running clock is shown until it answers) */
  since: number;
  answer: Probe | null;
}

const SOURCE_HINT: Record<string, string> = {
  spicylyrics: 'api.spicylyrics.org — послоговый, дуэты, бэк-вокал',
  lrclib: 'lrclib.net',
  lrcred: 'lrc.red — TTML с дуэтами и бэк-вокалом по ISRC',
  lyricsplus: 'lyricsplus — Apple Music TTML, дуэты и бэк-вокал',
  karalyr: 'karalyr.com — открытая база караоке по словам',
  yandex: 'Яндекс Музыка — построчные тексты (с Плюсом)',
  spotify: 'Spotify — официальные построчные тексты',
  kugou: 'Kugou — пословное караоке (KRC)',
  netease: 'music.163.com — пословное караоке (YRC)',
  qqmusic: 'y.qq.com — построчные тексты',
  musixmatch: 'Musixmatch — пословные и построчные тексты',
  genius: 'genius.com — обычный текст (силён в русском и андерграунде)',
  ovh: 'api.lyrics.ovh',
};
const secs = (n: number) => `${n.toFixed(1).replace('.', ',')} с`;

/** «Другой вариант»: every source is asked at once, each on its own line — its clock runs while it looks, then what
 * it has (to take at once, without waiting for the slow ones), «no text» or «did not answer» with «Ещё раз». The
 * choice is kept for the track. The last line, apart: «this track has no lyrics». */
export function LyricsVariants({
  trackId,
  current,
  autoV2 = false,
  initialText = '',
  startManual = false,
  onClose,
  onPicked,
}: {
  trackId: number;
  current?: number | null;
  autoV2?: boolean;
  initialText?: string;
  startManual?: boolean;
  onClose: () => void;
  onPicked: (r: LyricsOut) => void;
}) {
  const { me } = useSession();
  const isAdmin = Boolean(me.is_admin || me.role === 'admin');
  const simplifiedUserMode = autoV2 && !isAdmin;
  const [adminDiagOpen, setAdminDiagOpen] = useState(!autoV2);
  const shouldProbeSources = !simplifiedUserMode && adminDiagOpen;

  const [rows, setRows] = useState<Asked[] | null>(() => (shouldProbeSources ? null : []));
  const [saved, setSaved] = useState<LyricsVariant[]>([]);
  const [busy, setBusy] = useState<number | 'none' | 'manual' | 'reset' | null>(null);
  const [manualOpen, setManualOpen] = useState(startManual || simplifiedUserMode);
  const [manualText, setManualText] = useState('');
  const [now, setNow] = useState(() => performance.now());
  const alive = useRef(true);
  // the player redraws the text many times a second, and `onClose` is a new function each time: the sources are
  // asked once per opening, not per redraw
  const close = useRef(onClose);
  useEffect(() => {
    close.current = onClose;
  }, [onClose]);

  const ask = useCallback((id: string, refresh = false) => {
    const started = performance.now();
    setRows((list) => list?.map((r) => (r.id === id ? { ...r, since: started, answer: null } : r)) ?? list);
    const put = (answer: Probe) => alive.current && setRows((list) => list?.map((r) => (r.id === id ? { ...r, answer } : r)) ?? list);
    api.lyricsProbe(trackId, id, refresh)
      .then(put)
      .catch(() => put({ source: id, source_title: '', status: 'error', seconds: (performance.now() - started) / 1000, kind: null, preview: null, variant_id: null, cached: false }));
  }, [trackId]);

  useEffect(() => {
    alive.current = true;
    if (!shouldProbeSources) {
      return () => {
        alive.current = false;
      };
    }
    api.lyricsVariants(trackId)
      .then((variants) => alive.current && setSaved(variants))
      .catch((e) => console.debug('lyrics variants load failed', e));
    api.lyricsSources()
      .then((list) => {
        if (!alive.current) return;
        const started = performance.now();
        setNow(started);
        setRows(list.map((x) => ({ id: x.id, title: x.title, since: started, answer: null })));
        list.forEach((x) => ask(x.id));
      })
      .catch(() => {
        if (alive.current) {
          toast('Не удалось получить список источников', 'error');
          close.current();
        }
      });
    return () => {
      alive.current = false;
    };
  }, [trackId, ask, shouldProbeSources]);

  const waiting = rows?.filter((r) => !r.answer).length ?? 0;
  useEffect(() => {
    if (!waiting) return;
    const t = window.setInterval(() => setNow(performance.now()), 100);
    return () => window.clearInterval(t);
  }, [waiting]);

  const pick = async (variant: number) => {
    setBusy(variant);
    const r = await attempt(() => api.lyricsChoose(trackId, variant));
    setBusy(null);
    if (r) onPicked(r);
  };
  const none = async () => {
    if (!(await confirmDialog({ title: 'У этого трека нет текста?', body: 'Текст перестанет показываться для этого трека — у всех, кто его слушает. Вернуть можно будет кнопкой «Вернуть текст».', okLabel: 'Не показывать текст', danger: true }))) return;
    setBusy('none');
    const r = await attempt(() => api.lyricsChoose(trackId, null));
    setBusy(null);
    if (r) onPicked(r);
  };
  const saveManual = async () => {
    const clean = manualText.trim();
    if (!clean) return;
    setBusy('manual');
    const r = await attempt(() => api.lyricsManual(trackId, clean));
    setBusy(null);
    if (r) {
      toast('Текст сохранён — караоке и перевод появятся после фоновой обработки', 'success');
      onPicked(r);
    }
  };
  const resetAuto = async () => {
    setBusy('reset');
    const r = await attempt(() => api.lyricsReset(trackId));
    setBusy(null);
    if (r) {
      toast('Текст пересобран автоматически', 'success');
      onPicked(r);
    }
  };
  const found = rows?.filter((r) => r.answer?.status === 'found').length ?? 0;
  const listed = new Set(rows?.map((row) => row.answer?.variant_id));
  const archived = saved.filter((v) => !listed.has(v.variant_id));

  return (
    <Sheet open onClose={onClose} title={simplifiedUserMode ? 'Исправить текст песни' : 'Варианты текста'}>
      {!rows ? (
        <Loading />
      ) : (
        <div className="-mx-4 -my-3">
          <div className="flex flex-wrap items-center justify-between gap-2 px-4 pb-2 pt-3">
            <p className="text-xs text-muted" aria-live="polite">
              {!shouldProbeSources
                ? 'Хаб сам выбирает эталонный текст и синхронизирует караоке по голосу в записи.'
                : waiting
                  ? `Опрашиваю одновременно · осталось ${waiting} из ${rows.length}`
                  : found
                    ? `Готово: текст есть в ${found} из ${rows.length}`
                    : 'Готово: текста нет ни в одном источнике'}
            </p>
            <div className="flex flex-wrap items-center gap-1.5">
              {autoV2 && (
                <Button small icon="refresh" busy={busy === 'reset'} disabled={busy !== null} onClick={() => void resetAuto()}>
                  Автоэталон
                </Button>
              )}
              {!simplifiedUserMode && (
                <Button small icon="edit" disabled={busy !== null} onClick={() => setManualOpen((v) => !v)}>
                  {manualOpen ? 'Скрыть' : 'Свой текст'}
                </Button>
              )}
              {autoV2 && isAdmin && (
                <Button
                  small
                  variant="ghost"
                  disabled={busy !== null}
                  onClick={() => {
                    const next = !adminDiagOpen;
                    setAdminDiagOpen(next);
                    setRows(next ? null : []);
                  }}
                >
                  {adminDiagOpen ? 'Скрыть источники' : 'Диагностика'}
                </Button>
              )}
            </div>
          </div>
          {manualOpen && (
            <div className="space-y-2.5 border-t border-line/60 bg-raised/50 px-4 py-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span className="text-xs font-semibold">Свой текст песни</span>
                {initialText && !manualText.trim() && (
                  <button
                    type="button"
                    onClick={() => setManualText(initialText)}
                    className="text-xs text-accent hover:underline"
                  >
                    Подставить текущий
                  </button>
                )}
              </div>
              <textarea
                className="input min-h-44 w-full resize-y font-sans text-sm leading-relaxed"
                rows={9}
                value={manualText}
                onChange={(e) => setManualText(e.target.value)}
                placeholder="Вставьте обычный текст песни или LRC с таймингами [00:12.34]…"
                aria-label="Текст песни"
              />
              <p className="text-xs text-muted">
                После сохранения нейросеть в фоне синхронизирует слова для караоке и переведёт иностранный текст.
              </p>
              <div className="flex flex-wrap items-center gap-2">
                <Button small variant="primary" busy={busy === 'manual'} disabled={busy !== null || !manualText.trim()} onClick={() => void saveManual()}>
                  Сохранить
                </Button>
                <Button small variant="ghost" disabled={busy !== null} onClick={() => setManualOpen(false)}>
                  Отмена
                </Button>
              </div>
            </div>
          )}
          <ul>
            {rows.map((r) => {
              const a = r.answer;
              return (
                <li key={r.id} className="flex items-start gap-3 border-t border-line/60 px-4 py-3">
                  <span className="flex h-6 w-5 shrink-0 items-center justify-center">
                    {!a ? <Spinner size={16} /> : <Icon name={a.status === 'found' ? 'check' : a.status === 'none' ? 'minus' : 'alert'} size={18} className={a.status === 'found' ? 'text-accent' : a.status === 'none' ? 'text-dim' : 'text-warn'} />}
                  </span>
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-x-2">
                      <ServiceBadge service={r.id} label={r.title} className="text-sm font-semibold" />
                      <span className="text-xs tabular-nums text-muted">
                        {!a
                          ? `ищу… ${secs(Math.max(0, (now - r.since) / 1000))}`
                          : a.status === 'found'
                            ? `${a.kind ? KIND_LABEL[a.kind] : ''} · ${a.cached ? 'сохранён' : secs(a.seconds)}`
                            : a.status === 'none'
                              ? `текста нет · ${secs(a.seconds)}`
                              : a.status === 'timeout'
                                ? `не ответил за ${Math.round(a.seconds)} с`
                                : `ошибка · ${secs(a.seconds)}`}
                      </span>
                    </div>
                    {a?.status === 'found' && a.preview ? (
                      <p className="mt-1 line-clamp-3 whitespace-pre-line text-xs text-muted">{a.preview}</p>
                    ) : (
                      !a && <p className="text-xs text-dim">{SOURCE_HINT[r.id] ?? ''}</p>
                    )}
                  </div>
                  {a?.variant_id && (
                    <MainStar main={a.variant_id === current} onMake={() => void pick(a.variant_id!)}
                      busy={busy === a.variant_id} disabled={busy !== null}
                      className="-my-2" label={a.variant_id === current ? `Текст сейчас: ${r.title}` : `Взять текст: ${r.title}`} />
                  )}
                  {(a?.cached || a?.status === 'timeout' || a?.status === 'error') && (
                    <Button small disabled={busy !== null} onClick={() => ask(r.id, true)}>
                      {a.cached ? 'Обновить' : 'Ещё раз'}
                    </Button>
                  )}
                </li>
              );
            })}
          </ul>
          {archived.length > 0 && (
            <section className="border-t border-line/60">
              <h3 className="px-4 pb-1 pt-3 text-xs text-muted">Сохранённые варианты</h3>
              <ul>
                {archived.map((v) => {
                  const ai = v.source === 'aligned' || v.source === 'whisper';
                  const manual = v.source === 'manual';
                  return (
                    <li key={v.variant_id} className="flex items-start gap-3 border-t border-line/60 px-4 py-3 first:border-t-0">
                      <div className="min-w-0 flex-1">
                        <div className="flex flex-wrap items-center gap-x-1.5 text-sm font-semibold">
                          {ai && <Icon name="sparkle" size={14} filled className="shrink-0 text-ai" />}
                          {manual && <Icon name="edit" size={14} className="shrink-0 text-accent" />}
                          <span>{v.source_title}</span>
                          {v.kind && <span className="text-xs font-normal text-muted">· {KIND_LABEL[v.kind]}</span>}
                        </div>
                        <div className="text-xs text-muted">
                          {v.coverage ? `Восстановлено строк ${v.coverage.fixed} из ${v.coverage.total}` : v.date}
                        </div>
                        <p className="mt-1 line-clamp-3 whitespace-pre-line text-xs text-muted">{v.preview}</p>
                      </div>
                      <MainStar main={v.variant_id === current} onMake={() => void pick(v.variant_id)} busy={busy === v.variant_id}
                        disabled={busy !== null} label={`Выбрать: ${v.source_title}`} />
                    </li>
                  );
                })}
              </ul>
            </section>
          )}
          {current && (
            <button type="button" disabled={!!busy} onClick={() => void none()} className="block w-full border-t border-line/60 px-4 py-3 text-center text-xs text-dim hover:bg-fg/5 hover:text-muted">
              Это не тот текст, а другого нет — не показывать текст для этого трека
            </button>
          )}
        </div>
      )}
    </Sheet>
  );
}
