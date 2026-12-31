import { useState } from 'react';
import { api, errorMessage } from '../api/client';
import type { NowPlayingSettingsOut } from '../api/clientExtras';
import { useHubQuery } from '../lib/query';
import { queryClient } from '../lib/queryClient';
import { qk } from '../lib/queryKeys';
import { confirmDialog, toast } from '../lib/ui';
import { Icon } from './Icon';
import { Button, SectionCard, Segmented, SwitchVisual } from './ui';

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
  const [bannerOpen, setBannerOpen] = useState(false);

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
    <SectionCard title="Статус прослушивания" flush>
      <div className="divide-y divide-line/50">
        <button
          type="button"
          role="switch"
          aria-checked={Boolean(data?.enabled)}
          disabled={busy || !data}
          onClick={() => data && void applyUpdate({ enabled: !data.enabled })}
          className="flex min-h-13.5 w-full items-center gap-3 px-4 py-2.5 text-left text-sm transition-colors duration-150 hover:bg-fg/[0.04] active:bg-fg/[0.08] disabled:pointer-events-none disabled:opacity-50"
        >
          <span className="grid size-8 shrink-0 place-items-center rounded-lg bg-fg/[0.05] text-muted">
            <Icon name="wave" size={17} />
          </span>
          <span className="min-w-0 flex-1">
            <span className="block font-semibold text-fg">Публичная ссылка «Сейчас играет»</span>
            <span className="mt-0.5 block text-xs leading-snug text-muted">
              Живая карточка текущего трека для Discord, профиля Telegram и сайтов
            </span>
          </span>
          <SwitchVisual checked={Boolean(data?.enabled)} disabled={busy || !data} />
        </button>

        {data?.enabled && (
          <div className="space-y-3 p-4">
            <div className="flex flex-wrap gap-2">
              <Button small variant="secondary" icon="copy" onClick={() => void copyText(jsonUrl, 'Ссылка на JSON скопирована')}>
                Скопировать ссылку статуса (JSON)
              </Button>
              <Button small variant="secondary" icon="copy" onClick={() => void copyText(svgUrl, 'Ссылка на SVG-баннер скопирована')}>
                Скопировать баннер (SVG)
              </Button>
            </div>

            <details
              className="group border-t border-line/50 pt-2.5"
              onToggle={(e) => setBannerOpen(e.currentTarget.open)}
            >
              <summary className="flex min-h-10 cursor-pointer list-none items-center justify-between gap-2 text-xs font-semibold text-muted transition-colors hover:text-fg [&::-webkit-details-marker]:hidden">
                <span>Настроить баннер для сайта и GitHub</span>
                <Icon name="chevron" size={15} className="shrink-0 text-dim transition-transform duration-150 group-open:rotate-90" />
              </summary>
              <div className="space-y-3 pt-2.5">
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

                {bannerOpen && (
                  <div className="overflow-hidden rounded-xl bg-bg/50 p-2">
                    <img
                      src={previewUrl}
                      alt="Предпросмотр баннера «Сейчас играет»"
                      className="mx-auto block max-w-full"
                    />
                  </div>
                )}

                <div className="flex flex-wrap gap-2">
                  <Button
                    small
                    variant="secondary"
                    onClick={() => void copyText(`![Сейчас играет](${svgUrl})`, 'Markdown-код скопирован')}
                  >
                    Markdown
                  </Button>
                  <Button small variant="ghost" disabled={busy} onClick={() => void regenerate()}>
                    Перевыпустить токен
                  </Button>
                </div>
              </div>
            </details>
          </div>
        )}
      </div>
    </SectionCard>
  );
}
