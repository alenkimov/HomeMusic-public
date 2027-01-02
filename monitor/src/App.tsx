import { useCallback, useEffect, useState } from 'react';
import { invoke } from '@tauri-apps/api/core';
import { listen } from '@tauri-apps/api/event';
import type { ContainerInfo, MonitorSettings, MonitorSnapshot } from './types';
import {
  BroomIcon,
  CloseIcon,
  DiscIcon,
  DownloadIcon,
  ExternalIcon,
  HomeMusicLogo,
  PlayIcon,
  PowerIcon,
  RefreshIcon,
  SettingsIcon,
  StopIcon,
  TerminalIcon,
} from './icons';

const SERVICE_LABELS: Record<string, string> = {
  hub: 'Хаб',
  'hub-worker': 'Фоновый воркер',
  navidrome: 'Navidrome',
  postgres: 'PostgreSQL',
  'youtube-pot': 'YouTube PO',
  embedder: 'Embedder',
  ollama: 'Ollama',
  caddy: 'Caddy',
  tunnel: 'SSH-туннель',
  'proxy-bridge': 'Прокси-мост',
};

const GPU_SERVICES = new Set(['embedder', 'ollama']);

function fmtBytes(bytes: number | null | undefined): string {
  if (bytes == null || bytes < 0) return '—';
  const gb = 1024 ** 3;
  const mb = 1024 ** 2;
  const kb = 1024;
  if (bytes >= gb) return `${(bytes / gb).toFixed(bytes >= 10 * gb ? 1 : 2)} ГБ`;
  if (bytes >= mb) return `${Math.round(bytes / mb)} МБ`;
  if (bytes >= kb) return `${Math.round(bytes / kb)} КБ`;
  return `${bytes} Б`;
}

function fmtGb(bytes: number | null | undefined): string {
  if (bytes == null || bytes < 0) return '—';
  const gb = bytes / 1024 ** 3;
  return `${gb >= 100 ? Math.round(gb) : gb.toFixed(1)} ГБ`;
}

function fmtRate(bps: number | null | undefined): string {
  if (bps == null || bps < 0) return '0 КБ/с';
  const mb = 1024 ** 2;
  const kb = 1024;
  if (bps >= mb) return `${(bps / mb).toFixed(1)} МБ/с`;
  if (bps >= kb) return `${(bps / kb).toFixed(bps >= 100 * kb ? 0 : 1)} КБ/с`;
  return `${Math.round(bps)} Б/с`;
}

function fmtHour(h: number): string {
  return `${String(h).padStart(2, '0')}:00`;
}

function serviceStateDot(c: ContainerInfo): { color: string; pulse?: boolean; tag?: string } {
  if (c.state === 'running') {
    if (c.health === 'unhealthy') return { color: 'bg-danger', tag: 'сбой' };
    if (c.health === 'starting') return { color: 'bg-warn', pulse: true, tag: 'старт…' };
    return { color: 'bg-accent' };
  }
  if (c.state === 'restarting') return { color: 'bg-warn', pulse: true, tag: 'рестарт' };
  if (c.state === 'exited' || c.state === 'created') return { color: 'bg-dim', tag: 'выкл' };
  return { color: 'bg-danger', tag: c.state };
}

function statusHeadline(snap: MonitorSnapshot): { text: string; tone: string } {
  if (!snap.wsl_running) return { text: 'WSL2 спит', tone: 'text-dim' };
  if (!snap.docker_ok) return { text: 'Docker не отвечает', tone: 'text-danger' };
  if (snap.running_count === 0) return { text: 'Остановлен', tone: 'text-dim' };
  if (snap.status === 'error') return { text: `Есть сбой · ${snap.running_count}/${snap.total_count}`, tone: 'text-danger' };
  if (snap.status === 'warn') return { text: `Внимание · ${snap.running_count}/${snap.total_count}`, tone: 'text-warn' };
  return { text: `Работает · ${snap.running_count}/${snap.total_count}`, tone: 'text-accent' };
}

export function App() {
  const [snap, setSnap] = useState<MonitorSnapshot | null>(null);
  const [settings, setSettings] = useState<MonitorSettings | null>(null);
  const [autostart, setAutostart] = useState(false);
  const [busyKey, setBusyKey] = useState<string | null>(null);
  const [confirmStop, setConfirmStop] = useState(false);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [notice, setNotice] = useState<{ text: string; err?: boolean } | null>(null);

  const flash = useCallback((text: string, err = false) => {
    setNotice({ text, err });
  }, []);

  useEffect(() => {
    if (!notice) return;
    const t = window.setTimeout(() => setNotice(null), 3200);
    return () => window.clearTimeout(t);
  }, [notice]);

  useEffect(() => {
    void invoke<MonitorSnapshot>('get_snapshot').then(setSnap);
    void invoke<MonitorSettings>('get_settings').then(setSettings);
    void invoke<boolean>('get_autostart').then(setAutostart);

    let unlisten: (() => void) | undefined;
    void listen<MonitorSnapshot>('snapshot', (ev) => {
      setSnap(ev.payload);
    }).then((fn) => {
      unlisten = fn;
    });
    return () => {
      unlisten?.();
    };
  }, []);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== 'Escape') return;
      if (confirmStop) setConfirmStop(false);
      else if (settingsOpen) setSettingsOpen(false);
      else void invoke('hide_window');
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [confirmStop, settingsOpen]);

  const runAction = async (key: string, label: string, fn: () => Promise<unknown>, okText?: string) => {
    if (busyKey) return;
    setBusyKey(key);
    flash(label);
    try {
      await fn();
      if (okText) flash(okText);
    } catch (e) {
      flash(String(e), true);
    } finally {
      setBusyKey(null);
    }
  };

  const stackActive = !!snap && snap.wsl_running && snap.running_count > 0;
  const activeDownloads = snap?.hub?.active_downloads ?? 0;
  const reviewDownloads = snap?.hub?.review_downloads ?? 0;
  const bgPolicy = snap?.hub?.background_policy ?? null;

  const handlePowerClick = () => {
    if (busyKey) return;
    if (stackActive) {
      setConfirmStop(true);
    } else {
      void runAction('stack', 'Запускаю HomeMusic…', () => invoke('stack_start'), 'Сервер запущен');
    }
  };

  const handleConfirmStop = () => {
    setConfirmStop(false);
    void runAction('stack', 'Останавливаю сервер…', () => invoke('stack_stop'), 'Сервер выключен');
  };

  const handleService = (service: string, action: 'start' | 'stop' | 'restart') => {
    const verb = action === 'restart' ? 'Перезапускаю' : action === 'stop' ? 'Останавливаю' : 'Запускаю';
    void runAction(
      `svc:${service}`,
      `${verb} ${SERVICE_LABELS[service] ?? service}…`,
      () => invoke('service_action', { service, action }),
    );
  };

  const handleDropCaches = () => {
    void runAction('drop', 'Сбрасываю кеш RAM WSL2…', () => invoke('drop_caches'), 'Кеш WSL2 сброшен');
  };

  const handleLogs = (containerName: string) => {
    void invoke('open_logs', { containerName }).catch((e) => flash(String(e), true));
  };

  const handleUpdateServer = () => {
    void invoke('update_server')
      .then(() => flash('Окно обновления открыто'))
      .catch((e) => flash(String(e), true));
  };

  const handleOpenUrl = (url: string | undefined) => {
    if (!url) return;
    void invoke('open_url', { url }).catch((e) => flash(String(e), true));
  };

  const handleToggleAutostart = async () => {
    try {
      const next = await invoke<boolean>('set_autostart', { enabled: !autostart });
      setAutostart(next);
      flash(next ? 'Автозапуск с Windows включён' : 'Автозапуск отключён');
    } catch (e) {
      flash(String(e), true);
    }
  };

  const handleSaveSettings = async (next: MonitorSettings) => {
    try {
      const saved = await invoke<MonitorSettings>('update_settings', { next });
      setSettings(saved);
      setSettingsOpen(false);
      flash('Настройки сохранены');
    } catch (e) {
      flash(String(e), true);
    }
  };

  const head = snap ? statusHeadline(snap) : { text: 'Проверка…', tone: 'text-muted' };
  const vmmemRatio =
    snap && snap.host_ram_total_bytes > 0
      ? Math.min(100, (snap.vmmem_bytes / snap.host_ram_total_bytes) * 100)
      : 0;
  const gpuVramRatio =
    snap?.gpu && snap.gpu.vram_total_mb > 0
      ? Math.min(100, (snap.gpu.vram_used_mb / snap.gpu.vram_total_mb) * 100)
      : 0;
  const diskUsedRatio =
    snap?.disk && snap.disk.total_bytes > 0
      ? Math.min(100, (snap.disk.used_bytes / snap.disk.total_bytes) * 100)
      : 0;

  return (
    <div className="flex h-full flex-col overflow-hidden rounded-xl border border-fg/[0.09] bg-surface text-fg">
      {/* Header */}
      <header className="flex h-14 shrink-0 items-center gap-2.5 border-b border-fg/[0.07] bg-bg/70 px-3.5">
        <HomeMusicLogo status={snap?.status ?? 'off'} />
        <div className="min-w-0 flex-1 leading-tight">
          <div className="truncate text-[15px] font-bold tracking-tight">HomeMusic</div>
          <div className={`truncate text-xs font-medium ${head.tone}`}>{head.text}</div>
        </div>
        <div className="flex shrink-0 items-center gap-0.5">
          <button
            type="button"
            className="hm-icon-btn h-8 w-8 text-muted hover:text-fg"
            title="Открыть HomeMusic"
            aria-label="Открыть HomeMusic"
            onClick={() => handleOpenUrl(settings?.hub_url ?? 'http://localhost:8080')}
          >
            <ExternalIcon size={15} />
          </button>
          <button
            type="button"
            className="hm-icon-btn h-8 w-8 text-muted hover:text-fg"
            title="Открыть Navidrome"
            aria-label="Открыть Navidrome"
            onClick={() => handleOpenUrl(settings?.navidrome_url ?? 'http://localhost:4533')}
          >
            <DiscIcon size={16} />
          </button>
          <button
            type="button"
            className={`hm-icon-btn h-8 w-8 ${settingsOpen ? 'text-accent' : 'text-muted hover:text-fg'}`}
            title="Настройки"
            aria-label="Настройки"
            onClick={() => setSettingsOpen((v) => !v)}
          >
            <SettingsIcon size={16} />
          </button>
          <button
            type="button"
            disabled={busyKey === 'stack'}
            onClick={handlePowerClick}
            title={stackActive ? 'Выключить сервер' : 'Включить сервер'}
            aria-label={stackActive ? 'Выключить сервер' : 'Включить сервер'}
            className={`ml-1 inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-full transition-[transform,filter,background-color,color] duration-150 hover:scale-105 active:scale-95 disabled:pointer-events-none disabled:opacity-40 ${
              stackActive
                ? 'bg-danger/15 text-danger hover:bg-danger/25'
                : 'bg-accent text-on-accent hover:brightness-[1.08]'
            }`}
          >
            <PowerIcon size={15} />
          </button>
        </div>
      </header>

      {/* Stop confirmation strip */}
      {confirmStop && (
        <div className="shrink-0 border-b border-danger/25 bg-danger/10 px-3.5 py-2.5 text-xs">
          <div className="font-medium text-fg">
            Выключить HomeMusic? У пользователей пропадёт музыка.
          </div>
          {activeDownloads > 0 && (
            <div className="mt-0.5 text-warn">
              Активных загрузок в очереди: {activeDownloads} (продолжатся после включения).
            </div>
          )}
          <div className="mt-2 flex justify-end gap-2">
            <button
              type="button"
              onClick={() => setConfirmStop(false)}
              className="rounded-full bg-raised px-3 py-1 font-medium text-fg transition hover:bg-hover active:scale-[0.97]"
            >
              Отмена
            </button>
            <button
              type="button"
              onClick={handleConfirmStop}
              className="rounded-full bg-danger px-3 py-1 font-semibold text-bg transition hover:brightness-110 active:scale-[0.97]"
            >
              Выключить
            </button>
          </div>
        </div>
      )}

      {/* Body: Settings view OR Live Monitor view */}
      {settingsOpen && settings ? (
        <SettingsPanel
          settings={settings}
          autostart={autostart}
          onToggleAutostart={handleToggleAutostart}
          onSave={handleSaveSettings}
          onClose={() => setSettingsOpen(false)}
        />
      ) : (
        <div className="flex min-h-0 flex-1 flex-col gap-2.5 px-3 py-2.5">
          {/* 2x2 System telemetry cards */}
          <div className="grid shrink-0 grid-cols-2 gap-2">
            {/* WSL2 RAM */}
            <div className="relative overflow-hidden rounded-xl bg-raised/70 px-3 py-2.5">
              <div className="flex items-center justify-between gap-1">
                <span className="text-[11px] font-semibold uppercase tracking-wide text-dim">WSL2 RAM</span>
                {snap?.wsl_running && (
                  <button
                    type="button"
                    disabled={busyKey === 'drop'}
                    onClick={handleDropCaches}
                    title="Сбросить кеш памяти WSL2 (drop_caches)"
                    aria-label="Сбросить кеш памяти WSL2"
                    className="hm-icon-btn -mr-1 h-5 w-5 text-dim hover:text-accent"
                  >
                    <BroomIcon size={13} />
                  </button>
                )}
              </div>
              <div className="mt-0.5 text-[15px] font-bold tabular-nums">
                {snap?.wsl_running ? fmtBytes(snap.vmmem_bytes) : '0 МБ'}
              </div>
              <div className="mt-0.5 truncate text-[11px] tabular-nums text-muted">
                {snap?.linux_mem
                  ? `кеш ${fmtBytes(snap.linux_mem.cached_bytes)}`
                  : snap?.wsl_running
                    ? `из ${fmtGb(snap.host_ram_total_bytes)}`
                    : 'виртуалка спит'}
              </div>
              <div className="mt-2 h-1 overflow-hidden rounded-full bg-fg/10">
                <div
                  className="h-full rounded-full bg-accent transition-[width] duration-300"
                  style={{ width: `${snap?.wsl_running ? Math.max(2, vmmemRatio) : 0}%` }}
                />
              </div>
            </div>

            {/* GPU / VRAM */}
            <div className="relative overflow-hidden rounded-xl bg-raised/70 px-3 py-2.5">
              <div className="flex items-center justify-between gap-1">
                <span className="truncate text-[11px] font-semibold uppercase tracking-wide text-dim">
                  {snap?.gpu ? snap.gpu.name : 'GPU'}
                </span>
                {snap?.gpu?.temp_c != null && (
                  <span className="shrink-0 text-[11px] tabular-nums text-dim">
                    {Math.round(snap.gpu.temp_c)}°
                  </span>
                )}
              </div>
              <div className="mt-0.5 text-[15px] font-bold tabular-nums">
                {snap?.gpu ? `${Math.round(snap.gpu.util_pct)}%` : '—'}
                {snap?.gpu && (
                  <span className="ml-1.5 text-xs font-medium text-muted">
                    {(snap.gpu.vram_used_mb / 1024).toFixed(1)} ГБ
                  </span>
                )}
              </div>
              <div className="mt-0.5 truncate text-[11px] tabular-nums text-muted">
                {snap?.gpu
                  ? `VRAM ${snap.gpu.vram_used_mb} / ${snap.gpu.vram_total_mb} МБ`
                  : 'нет данных NVIDIA'}
              </div>
              <div className="mt-2 h-1 overflow-hidden rounded-full bg-fg/10">
                <div
                  className={`h-full rounded-full transition-[width] duration-300 ${
                    gpuVramRatio > 85 ? 'bg-warn' : 'bg-info'
                  }`}
                  style={{ width: `${gpuVramRatio}%` }}
                />
              </div>
            </div>

            {/* Music Disk */}
            <div className="relative overflow-hidden rounded-xl bg-raised/70 px-3 py-2.5">
              <div className="flex items-center justify-between gap-1">
                <span className="text-[11px] font-semibold uppercase tracking-wide text-dim">Диск</span>
                <span className="truncate text-[10px] text-dim" title={snap?.disk?.path}>
                  {snap?.disk?.path ?? settings?.music_root ?? ''}
                </span>
              </div>
              <div className={`mt-0.5 text-[15px] font-bold tabular-nums ${snap?.disk_low ? 'text-warn' : ''}`}>
                {snap?.disk ? `${fmtGb(snap.disk.free_bytes)} своб.` : '—'}
              </div>
              <div className="mt-0.5 truncate text-[11px] tabular-nums text-muted">
                {snap?.disk
                  ? `${fmtGb(snap.disk.used_bytes)} / ${fmtGb(snap.disk.total_bytes)}`
                  : 'недоступен'}
              </div>
              <div className="mt-2 h-1 overflow-hidden rounded-full bg-fg/10">
                <div
                  className={`h-full rounded-full transition-[width] duration-300 ${
                    snap?.disk_low ? 'bg-danger' : diskUsedRatio > 85 ? 'bg-warn' : 'bg-accent'
                  }`}
                  style={{ width: `${diskUsedRatio}%` }}
                />
              </div>
            </div>

            {/* Network + Stack CPU */}
            <div className="relative overflow-hidden rounded-xl bg-raised/70 px-3 py-2.5">
              <div className="flex items-center justify-between gap-1">
                <span className="text-[11px] font-semibold uppercase tracking-wide text-dim">Стек · Сеть</span>
                {snap?.total_cpu_pct != null && (
                  <span className="text-[11px] font-semibold tabular-nums text-muted">
                    CPU {snap.total_cpu_pct.toFixed(1)}%
                  </span>
                )}
              </div>
              <div className="mt-0.5 truncate text-[14px] font-bold tabular-nums">
                ↓ {fmtRate(snap?.total_net_rx_bps)}
              </div>
              <div className="mt-0.5 truncate text-[11px] tabular-nums text-muted">
                ↑ {fmtRate(snap?.total_net_tx_bps)}
                {snap?.total_mem_bytes != null && ` · ${fmtBytes(snap.total_mem_bytes)}`}
              </div>
              <div className="mt-2 h-1 overflow-hidden rounded-full bg-fg/10">
                <div
                  className="h-full rounded-full bg-fg/40 transition-[width] duration-300"
                  style={{ width: `${Math.min(100, snap?.total_cpu_pct ?? 0)}%` }}
                />
              </div>
            </div>
          </div>

          {/* Live HomeMusic strip */}
          <div className="flex shrink-0 flex-wrap items-center gap-x-3 gap-y-1 rounded-lg bg-raised/45 px-3 py-2 text-xs">
            <span className="inline-flex items-center gap-1.5">
              <span
                className={`h-2 w-2 rounded-full ${
                  snap?.hub?.ok ? 'bg-accent' : stackActive ? 'bg-warn' : 'bg-dim'
                }`}
              />
              <span className="text-muted">Хаб</span>
            </span>
            <span className="inline-flex items-center gap-1.5">
              <span
                className={`h-2 w-2 rounded-full ${
                  snap?.hub?.navidrome ? 'bg-accent' : stackActive ? 'bg-danger' : 'bg-dim'
                }`}
              />
              <span className="text-muted">Navidrome</span>
            </span>

            {activeDownloads > 0 && (
              <span className="inline-flex items-center gap-1 rounded-full bg-accent/15 px-2 py-0.5 text-[11px] font-semibold text-accent tabular-nums">
                <DownloadIcon size={11} />
                {activeDownloads}
              </span>
            )}
            {reviewDownloads > 0 && (
              <span className="inline-flex items-center rounded-full bg-warn/15 px-2 py-0.5 text-[11px] font-semibold text-warn tabular-nums">
                проверить: {reviewDownloads}
              </span>
            )}

            {bgPolicy && (
              <span
                className="ml-auto truncate text-[11px] text-muted"
                title={bgPolicy.note ?? undefined}
              >
                {bgPolicy.mode === 'scheduled'
                  ? `Фон ${fmtHour(bgPolicy.start_hour)}–${fmtHour(bgPolicy.end_hour)} · ${bgPolicy.active_now ? 'идёт' : 'пауза'}`
                  : 'Фон: 24/7'}
              </span>
            )}
          </div>

          {/* Services list */}
          <div className="flex min-h-0 flex-1 flex-col">
            <div className="mb-1 flex shrink-0 items-center justify-between px-1">
              <span className="text-[11px] font-semibold uppercase tracking-wider text-dim">
                Сервисы {snap && snap.total_count > 0 ? `· ${snap.running_count}/${snap.total_count}` : ''}
              </span>
              <button
                type="button"
                onClick={() => void invoke('refresh_now')}
                title="Обновить метрики"
                aria-label="Обновить метрики"
                className="hm-icon-btn h-6 w-6 text-dim hover:text-fg"
              >
                <RefreshIcon size={13} />
              </button>
            </div>

            {!snap || !snap.wsl_running || snap.containers.length === 0 ? (
              <div className="flex flex-1 flex-col items-center justify-center gap-3 rounded-xl bg-bg/45 px-6 text-center">
                <div className="text-sm font-semibold text-fg">
                  {!snap
                    ? 'Читаю состояние…'
                    : !snap.wsl_running
                      ? 'WSL2 не запущен'
                      : snap.error
                        ? 'Docker Engine не отвечает'
                        : 'Контейнеры HomeMusic не найдены'}
                </div>
                <p className="max-w-xs text-xs text-muted">
                  {snap?.error
                    ? snap.error
                    : 'Монитор не будит WSL2 сам — нажми кнопку ниже, чтобы поднять стек HomeMusic.'}
                </p>
                <button
                  type="button"
                  disabled={busyKey === 'stack'}
                  onClick={handlePowerClick}
                  className="inline-flex h-9 items-center gap-2 rounded-full bg-accent px-4 text-sm font-semibold text-on-accent transition hover:brightness-[1.08] active:scale-[0.97] disabled:opacity-50"
                >
                  <PowerIcon size={15} />
                  Включить HomeMusic
                </button>
              </div>
            ) : (
              <ul className="min-h-0 flex-1 space-y-0.5 overflow-y-auto pr-0.5">
                {snap.containers.map((c) => {
                  const dot = serviceStateDot(c);
                  const running = c.state === 'running';
                  const rowBusy = busyKey === `svc:${c.service}`;
                  return (
                    <li
                      key={c.id}
                      className="group flex h-10 items-center gap-2.5 rounded-lg px-2.5 transition-colors duration-150 hover:bg-fg/[0.06] active:bg-fg/[0.11]"
                    >
                      <span
                        className={`h-2 w-2 shrink-0 rounded-full ${dot.color} ${dot.pulse ? 'animate-pulse' : ''}`}
                        title={c.status_text}
                      />
                      <div className="min-w-0 flex-1">
                        <div className="flex items-center gap-1.5">
                          <span className={`truncate text-[13px] font-medium ${running ? 'text-fg' : 'text-muted'}`}>
                            {SERVICE_LABELS[c.service] ?? c.service}
                          </span>
                          {GPU_SERVICES.has(c.service) && (
                            <span className="rounded bg-info/15 px-1 py-px text-[9.5px] font-semibold uppercase text-info">
                              GPU
                            </span>
                          )}
                          {dot.tag && (
                            <span
                              className={`text-[11px] font-medium ${
                                dot.color === 'bg-danger'
                                  ? 'text-danger'
                                  : dot.color === 'bg-warn'
                                    ? 'text-warn'
                                    : 'text-dim'
                              }`}
                            >
                              {dot.tag}
                            </span>
                          )}
                        </div>
                      </div>

                      {/* Telemetry (fades out on hover to reveal quick actions) */}
                      {running && !rowBusy && (
                        <div className="flex shrink-0 items-center gap-2.5 text-xs tabular-nums group-hover:hidden">
                          <span className="w-11 text-right text-muted">
                            {c.cpu_pct != null ? `${c.cpu_pct.toFixed(1)}%` : '—'}
                          </span>
                          <span className="w-14 text-right font-medium text-fg/90">
                            {fmtBytes(c.mem_used_bytes)}
                          </span>
                        </div>
                      )}

                      {/* Quick actions (visible on hover, or always when stopped) */}
                      <div
                        className={`shrink-0 items-center gap-0.5 ${
                          rowBusy
                            ? 'flex text-xs text-muted'
                            : running
                              ? 'hidden group-hover:flex'
                              : 'flex'
                        }`}
                      >
                        {rowBusy ? (
                          <span>…</span>
                        ) : (
                          <>
                            {running ? (
                              <>
                                <button
                                  type="button"
                                  title={`Перезапустить ${c.service}`}
                                  aria-label={`Перезапустить ${c.service}`}
                                  onClick={() => handleService(c.service, 'restart')}
                                  className="hm-icon-btn h-7 w-7 text-muted hover:text-fg"
                                >
                                  <RefreshIcon size={14} />
                                </button>
                                <button
                                  type="button"
                                  title={`Остановить ${c.service}`}
                                  aria-label={`Остановить ${c.service}`}
                                  onClick={() => handleService(c.service, 'stop')}
                                  className="hm-icon-btn h-7 w-7 text-muted hover:text-danger"
                                >
                                  <StopIcon size={12} />
                                </button>
                              </>
                            ) : (
                              <button
                                type="button"
                                title={`Запустить ${c.service}`}
                                aria-label={`Запустить ${c.service}`}
                                onClick={() => handleService(c.service, 'start')}
                                className="hm-icon-btn h-7 w-7 text-accent"
                              >
                                <PlayIcon size={13} />
                              </button>
                            )}
                            <button
                              type="button"
                              title={`Логи ${c.service}`}
                              aria-label={`Логи ${c.service}`}
                              onClick={() => handleLogs(c.name)}
                              className="hm-icon-btn h-7 w-7 text-muted hover:text-fg"
                            >
                              <TerminalIcon size={14} />
                            </button>
                          </>
                        )}
                      </div>
                    </li>
                  );
                })}
              </ul>
            )}
          </div>
        </div>
      )}

      {/* Footer */}
      <footer className="flex h-11 shrink-0 items-center justify-between gap-2 border-t border-fg/[0.07] bg-bg/60 px-3.5 text-xs">
        {notice ? (
          <span className={`truncate font-medium ${notice.err ? 'text-danger' : 'text-accent'}`}>
            {notice.text}
          </span>
        ) : (
          <button
            type="button"
            onClick={handleUpdateServer}
            className="inline-flex items-center gap-1.5 rounded-full bg-raised px-3 py-1.5 text-xs font-medium text-fg transition hover:bg-hover active:scale-[0.97]"
          >
            <DownloadIcon size={13} />
            Обновить сервер
          </button>
        )}
        <button
          type="button"
          onClick={() => void invoke('hide_window')}
          className="text-xs text-dim transition hover:text-fg"
        >
          Скрыть
        </button>
      </footer>
    </div>
  );
}

function SettingsPanel({
  settings,
  autostart,
  onToggleAutostart,
  onSave,
  onClose,
}: {
  settings: MonitorSettings;
  autostart: boolean;
  onToggleAutostart: () => void;
  onSave: (next: MonitorSettings) => void;
  onClose: () => void;
}) {
  const [draft, setDraft] = useState<MonitorSettings>(settings);

  return (
    <form
      className="flex min-h-0 flex-1 flex-col gap-3 overflow-y-auto px-3.5 py-3 text-sm"
      onSubmit={(e) => {
        e.preventDefault();
        onSave(draft);
      }}
    >
      <div className="flex items-center justify-between">
        <span className="text-sm font-bold">Настройки монитора</span>
        <button
          type="button"
          onClick={onClose}
          aria-label="Закрыть настройки"
          className="hm-icon-btn h-7 w-7 text-muted hover:text-fg"
        >
          <CloseIcon size={15} />
        </button>
      </div>

      {/* Autostart switch */}
      <div className="flex items-center justify-between gap-3 rounded-xl bg-raised/70 px-3 py-2.5">
        <div>
          <div className="text-[13px] font-semibold">Запускать вместе с Windows</div>
          <div className="text-[11px] text-muted">Иконка сразу появится в трее при входе</div>
        </div>
        <button
          type="button"
          role="switch"
          aria-checked={autostart}
          onClick={onToggleAutostart}
          className={`relative h-6 w-11 shrink-0 rounded-full transition-colors duration-150 ${
            autostart ? 'bg-accent' : 'bg-line'
          }`}
        >
          <span
            className={`absolute top-0.5 h-5 w-5 rounded-full bg-fg transition-all duration-150 ${
              autostart ? 'left-5.5' : 'left-0.5'
            }`}
          />
        </button>
      </div>

      {/* Discord Rich Presence switch */}
      <div className="space-y-2 rounded-xl bg-raised/70 px-3 py-2.5">
        <div className="flex items-center justify-between gap-3">
          <div>
            <div className="text-[13px] font-semibold">Показывать трек в Discord</div>
            <div className="text-[11px] text-muted">Статус «Слушает HomeMusic» через локальный IPC</div>
          </div>
          <button
            type="button"
            role="switch"
            aria-checked={draft.discord_rpc_enabled}
            onClick={() => setDraft({ ...draft, discord_rpc_enabled: !draft.discord_rpc_enabled })}
            className={`relative h-6 w-11 shrink-0 rounded-full transition-colors duration-150 ${
              draft.discord_rpc_enabled ? 'bg-accent' : 'bg-line'
            }`}
          >
            <span
              className={`absolute top-0.5 h-5 w-5 rounded-full bg-fg transition-all duration-150 ${
                draft.discord_rpc_enabled ? 'left-5.5' : 'left-0.5'
              }`}
            />
          </button>
        </div>
        {draft.discord_rpc_enabled && (
          <label className="block space-y-1 pt-1">
            <span className="text-[11px] text-muted">Discord Application ID</span>
            <input
              type="text"
              value={draft.discord_client_id}
              onChange={(e) => setDraft({ ...draft, discord_client_id: e.target.value.replace(/\D/g, '') })}
              placeholder="Application ID из Discord Developer Portal"
              className="w-full rounded-lg border border-line bg-bg/60 px-2.5 py-1.5 font-mono text-xs text-fg outline-none focus:border-accent"
            />
          </label>
        )}
      </div>

      <label className="block space-y-1">
        <span className="text-xs font-medium text-muted">Предупреждать о диске, если свободно меньше (ГБ)</span>
        <input
          type="number"
          min={0}
          max={1000}
          value={draft.disk_warn_gb}
          onChange={(e) => setDraft({ ...draft, disk_warn_gb: Math.max(0, Number(e.target.value) || 0) })}
          className="w-full rounded-lg border border-line bg-raised px-3 py-2 text-sm text-fg outline-none focus:border-accent"
        />
      </label>

      <label className="block space-y-1">
        <span className="text-xs font-medium text-muted">Дистрибутив WSL2</span>
        <input
          type="text"
          value={draft.wsl_distro}
          onChange={(e) => setDraft({ ...draft, wsl_distro: e.target.value })}
          className="w-full rounded-lg border border-line bg-raised px-3 py-2 text-sm text-fg outline-none focus:border-accent"
        />
      </label>

      <label className="block space-y-1">
        <span className="text-xs font-medium text-muted">URL HomeMusic</span>
        <input
          type="url"
          value={draft.hub_url}
          onChange={(e) => setDraft({ ...draft, hub_url: e.target.value })}
          className="w-full rounded-lg border border-line bg-raised px-3 py-2 text-sm text-fg outline-none focus:border-accent"
        />
      </label>

      <label className="block space-y-1">
        <span className="text-xs font-medium text-muted">URL Navidrome</span>
        <input
          type="url"
          value={draft.navidrome_url}
          onChange={(e) => setDraft({ ...draft, navidrome_url: e.target.value })}
          className="w-full rounded-lg border border-line bg-raised px-3 py-2 text-sm text-fg outline-none focus:border-accent"
        />
      </label>

      <label className="block space-y-1">
        <span className="text-xs font-medium text-muted">Папка проекта HomeMusic</span>
        <input
          type="text"
          value={draft.project_dir}
          onChange={(e) => setDraft({ ...draft, project_dir: e.target.value })}
          className="w-full rounded-lg border border-line bg-raised px-3 py-2 text-xs text-muted outline-none focus:border-accent focus:text-fg"
        />
      </label>

      <div className="mt-auto flex justify-end gap-2 pt-2">
        <button
          type="button"
          onClick={onClose}
          className="rounded-full bg-raised px-4 py-1.5 text-xs font-medium text-fg transition hover:bg-hover active:scale-[0.97]"
        >
          Отмена
        </button>
        <button
          type="submit"
          className="rounded-full bg-accent px-4 py-1.5 text-xs font-semibold text-on-accent transition hover:brightness-[1.08] active:scale-[0.97]"
        >
          Сохранить
        </button>
      </div>
    </form>
  );
}
