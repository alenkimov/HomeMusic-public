import { useState } from 'react';
import { api, errorMessage } from '../api/client';
import type { NowPlayingSettingsOut } from '../api/clientExtras';
import { useHubQuery } from '../lib/query';
import { queryClient } from '../lib/queryClient';
import { qk } from '../lib/queryKeys';
import { confirmDialog, toast } from '../lib/ui';
import { Icon } from './Icon';
import { Button, Segmented, cx } from './ui';

type BannerTheme = 'dark' | 'light';

async function copyText(text: string, label: string) {
  try {
    await navigator.clipboard.writeText(text);
    toast(label);
  } catch (e) {
    console.debug('clipboard write failed', e);
    toast('Не удалось скопировать в буфер обмена');
  }
}

export function NowPlayingCard() {
  const query = useHubQuery({
    queryKey: qk.system.nowPlaying(),
    queryFn: (s) => api.nowPlayingSettings(s),
  });
  const [busy, setBusy] = useState(false);
  const [theme, setTheme] = useState<BannerTheme>('dark');
  const [compact, setCompact] = useState(false);
  const [previewTick, setPreviewTick] = useState(0);

  const data = query.data;
  const origin = window.location.origin;

  const jsonUrl = data ? `${origin}${data.json_path}` : '';
  const svgQuery = new URLSearchParams();
  if (theme !== 'dark') svgQuery.set('theme', theme);
  if (compact) svgQuery.set('compact', '1');
  const qs = svgQuery.toString();
  const svgUrl = data ? `${origin}${data.svg_path}${qs ? `?${qs}` : ''}` : '';
  const previewUrl = data ? `${data.svg_path}?theme=${theme}${compact ? '&compact=1' : ''}&_=${previewTick}` : '';

  const applyUpdate = async (patch: { enabled?: boolean; regenerate?: boolean }) => {
    setBusy(true);
    try {
      const next: NowPlayingSettingsOut = await api.nowPlayingUpdate(patch);
      queryClient.setQueryData(qk.system.nowPlaying(), next);
      setPreviewTick((n) => n + 1);
      if (patch.regenerate) toast('Токен обновлён — старые ссылки больше не работают');
    } catch (e) {
      toast(errorMessage(e));
    } finally {
      setBusy(false);
    }
  };

  const regenerate = async () => {
    const ok = await confirmDialog({
      title: 'Перевыпустить токен статуса?',
      body: 'Старые ссылки на JSON и SVG-баннер перестанут работать, их придётся обновить в виджетах и профилях.',
      okLabel: 'Перевыпустить',
    });
    if (ok) await applyUpdate({ regenerate: true });
  };

  return (
    <section>
      <h2 className="px-2 pb-1 text-[17px] font-semibold tracking-tight">Статус «Сейчас играет» и баннер</h2>
      <div className="space-y-3 rounded-xl bg-fg/[0.04] p-3">
        <button
          type="button"
          role="switch"
          aria-checked={Boolean(data?.enabled)}
          disabled={busy || !data}
          onClick={() => data && void applyUpdate({ enabled: !data.enabled })}
          className="flex w-full items-center gap-3 rounded-lg px-1 py-1 text-left text-[15px] transition-colors duration-150 hover:bg-fg/[0.05] disabled:opacity-50"
        >
          <span className="grid size-6 shrink-0 place-items-center text-muted">
            <Icon name="wave" size={17} />
          </span>
          <span className="min-w-0 flex-1">
            <span className="block truncate font-medium">Публичная ссылка статуса</span>
            <span className="block text-xs text-muted">
              JSON для Discord RPC, Telegram и виджетов + SVG-баннер для GitHub README и сайтов
            </span>
          </span>
          <span className={cx('relative h-6 w-10 shrink-0 rounded-full transition-colors', data?.enabled ? 'bg-accent' : 'bg-fg/20')}>
            <span className={cx('absolute top-0.5 h-5 w-5 rounded-full bg-bg transition-[left]', data?.enabled ? 'left-[18px]' : 'left-0.5')} />
          </span>
        </button>

        {data?.enabled && (
          <div className="space-y-3 border-t border-fg/[0.07] pt-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <Segmented<BannerTheme>
                label="Тема баннера"
                value={theme}
                onChange={setTheme}
                options={[
                  { value: 'dark', label: 'Тёмный' },
                  { value: 'light', label: 'Светлый' },
                ]}
              />
              <Segmented<'full' | 'compact'>
                label="Размер баннера"
                value={compact ? 'compact' : 'full'}
                onChange={(v) => setCompact(v === 'compact')}
                options={[
                  { value: 'full', label: 'Обычный' },
                  { value: 'compact', label: 'Компактный' },
                ]}
              />
            </div>

            <div className="overflow-hidden rounded-xl bg-bg/40 p-2">
              <img
                src={previewUrl}
                alt="Предпросмотр баннера «Сейчас играет»"
                className="mx-auto block max-w-full"
              />
            </div>

            <div className="flex flex-wrap gap-2">
              <Button small variant="ghost" onClick={() => void copyText(jsonUrl, 'Ссылка на JSON скопирована')}>
                Скопировать JSON
              </Button>
              <Button small variant="ghost" onClick={() => void copyText(svgUrl, 'Ссылка на SVG-баннер скопирована')}>
                Скопировать баннер (SVG)
              </Button>
              <Button
                small
                variant="ghost"
                onClick={() => void copyText(`![Сейчас играет](${svgUrl})`, 'Markdown-код скопирован')}
              >
                Markdown
              </Button>
              <Button small variant="ghost" disabled={busy} onClick={() => void regenerate()}>
                Перевыпустить токен
              </Button>
            </div>
          </div>
        )}
      </div>
    </section>
  );
}
