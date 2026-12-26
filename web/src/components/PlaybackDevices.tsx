import { useEffect, useState } from 'react';
import { disconnectCast, ensureCastSdk, openCastPicker, useChromecast } from '../lib/chromecast';
import { toast } from '../lib/ui';
import {
  copyJamLink,
  createJam,
  joinJam,
  leaveJam,
  refreshJamRooms,
  useJam,
} from '../lib/jam';
import { useListen } from '../lib/listen';
import { isUpload } from '../lib/listenTrack';
import { OFFLINE_WAVE } from '../lib/offlineWave';
import {
  answerPlaybackTransfer,
  selectRemoteDevice,
  sendRemoteCommand,
  transferPlayback,
  usePlaybackDevices,
} from '../lib/playbackDevices';
import { Icon } from './Icon';
import { TrackCell } from './Track';
import { Button, IconButton, Sheet, Spinner, cx, iconButtonClass } from './ui';

export function PlaybackDevicesButton({ size = 19, className = '!h-9 !w-9' }: { size?: number; className?: string } = {}) {
  const [open, setOpen] = useState(false);
  const [joinCode, setJoinCode] = useState('');
  const available = useListen((state) => !!state.track && state.context !== OFFLINE_WAVE && !isUpload(state.track)
    && (state.phase === 'playing' || state.phase === 'paused'));
  const { devices, connected, sending, remoteTarget } = usePlaybackDevices();
  const jam = useJam();
  const cast = useChromecast();

  useEffect(() => {
    if (!open) return;
    if (cast.supported) void ensureCastSdk();
    void refreshJamRooms();
  }, [open, cast.supported]);

  const remoteDevice = remoteTarget ? devices.find((d) => d.id === remoteTarget) ?? null : null;
  const activeGreen = cast.connected || !!remoteDevice || !!jam.room;
  const iconTone = activeGreen ? 'text-accent hover:text-accent' : 'text-muted hover:text-fg';
  const label = jam.room
    ? `Джем ${jam.room.code}`
    : remoteDevice
      ? `Управление: ${remoteDevice.name}`
      : cast.connected
        ? `Играет на ${cast.deviceName ?? 'Chromecast'}`
        : 'Устройства воспроизведения и Джем';

  const handleJoin = () => {
    const clean = joinCode.trim().toUpperCase();
    if (!clean) return;
    void joinJam(clean).then((ok) => {
      if (ok) {
        setJoinCode('');
        setOpen(false);
      }
    });
  };

  return (
    <>
      <IconButton
        icon="devices"
        size={size}
        label={label}
        disabled={sending}
        busy={sending || cast.connecting || jam.busy}
        className={`${className} ${iconTone}`}
        onClick={() => setOpen(true)}
      />
      <Sheet open={open} onClose={() => setOpen(false)} title="Устройства и Джем">
        <div className="space-y-5 px-3 py-3">
          {/* Section 1: Your devices (Transfer + Remote Control Connect) */}
          <section className="space-y-1">
            <h3 className="px-3 text-[11px] font-semibold uppercase tracking-wider text-muted">
              Ваши устройства
            </h3>

            <button
              type="button"
              onClick={() => {
                if (remoteTarget) selectRemoteDevice(null);
                if (cast.connected) disconnectCast(true);
                setOpen(false);
              }}
              className={cx(
                'flex w-full items-center gap-3 rounded-xl px-3 py-2.5 text-left transition-colors hover:bg-fg/[0.06]',
                !cast.connected && !remoteDevice ? 'text-accent' : 'text-fg',
              )}
            >
              <Icon name="devices" size={20} className={!cast.connected && !remoteDevice ? undefined : 'text-muted'} />
              <span className="min-w-0 flex-1 font-medium">Это устройство</span>
              {!cast.connected && !remoteDevice && <Icon name="check" size={17} className="ml-auto shrink-0" />}
            </button>

            {cast.supported && (
              cast.connected ? (
                <div className="flex items-center gap-3 rounded-xl bg-accent/10 px-3 py-2.5 text-accent">
                  <Icon name="wave" size={20} className="shrink-0" />
                  <span className="min-w-0 flex-1 truncate font-medium">{cast.deviceName ?? 'Chromecast'}</span>
                  <Button small variant="ghost" onClick={() => { disconnectCast(true); setOpen(false); }}>
                    Отключить
                  </Button>
                </div>
              ) : (
                <button
                  type="button"
                  disabled={cast.connecting}
                  className={cx(
                    'flex w-full items-center gap-3 rounded-xl px-3 py-2.5 text-left transition-colors duration-150 hover:bg-fg/[0.06] active:bg-fg/[0.11] disabled:opacity-50',
                    (!available || (cast.ready && !cast.available)) && 'opacity-70',
                  )}
                  onClick={() => {
                    if (!available) {
                      toast('Сначала включите трек, чтобы передать звук на Chromecast', 'info');
                      return;
                    }
                    void openCastPicker().then((ok) => {
                      if (ok) setOpen(false);
                    });
                  }}
                >
                  <Icon name="wave" size={20} className="shrink-0 text-muted" />
                  <div className="min-w-0 flex-1">
                    <div className="truncate">Chromecast / Google-колонка</div>
                    {!available ? (
                      <div className="truncate text-xs text-muted">Включите трек для передачи звука</div>
                    ) : cast.ready && !cast.available ? (
                      <div className="truncate text-xs text-muted">Устройства в Wi-Fi не найдены</div>
                    ) : null}
                  </div>
                  <span className="shrink-0 text-xs text-muted">{cast.connecting ? 'Подключение…' : 'Выбрать'}</span>
                </button>
              )
            )}

            {devices.map((device) => {
              const controlled = remoteTarget === device.id;
              const pb = device.playback;
              const sub = pb?.title
                ? `${pb.playing ? 'Играет' : 'Пауза'} · ${pb.title}${pb.artist ? ` — ${pb.artist}` : ''}`
                : 'Онлайн';
              return (
                <div
                  key={device.id}
                  className={cx(
                    'flex items-center gap-3 rounded-xl px-3 py-2.5 transition-colors',
                    controlled ? 'bg-accent/10' : 'hover:bg-fg/[0.05]',
                  )}
                >
                  <Icon
                    name={device.mobile ? 'phone' : 'devices'}
                    size={20}
                    className={cx('shrink-0', controlled ? 'text-accent' : 'text-muted')}
                  />
                  <div className="min-w-0 flex-1">
                    <div className={cx('truncate text-sm font-medium', controlled && 'text-accent')}>
                      {device.name}
                    </div>
                    <div className="truncate text-xs text-muted">{sub}</div>
                  </div>
                  <div className="flex shrink-0 items-center gap-1.5">
                    <Button
                      small
                      variant={controlled ? 'primary' : 'ghost'}
                      onClick={() => {
                        selectRemoteDevice(controlled ? null : device.id);
                        if (!controlled) setOpen(false);
                      }}
                    >
                      {controlled ? 'Откл.' : 'Пульт'}
                    </Button>
                    {available && (
                      <Button
                        small
                        variant="ghost"
                        disabled={!connected || sending}
                        onClick={() => {
                          setOpen(false);
                          void transferPlayback(device.id);
                        }}
                      >
                        Передать
                      </Button>
                    )}
                  </div>
                </div>
              );
            })}

            {!devices.length && !cast.connected && (
              <p className="px-3 py-2 text-xs text-muted">
                {connected ? 'Откройте Хаб на другом устройстве под этим же аккаунтом, чтобы управлять им удалённо.' : 'Связываемся с Хабом…'}
              </p>
            )}
          </section>

          <div className="h-px bg-fg/10" />

          {/* Section 2: Group Jam («Слушать вместе») */}
          <section className="space-y-2.5">
            <h3 className="px-3 text-[11px] font-semibold uppercase tracking-wider text-muted">
              Слушать вместе (Джем)
            </h3>

            {jam.room ? (
              <div className="space-y-3 rounded-2xl bg-accent/[0.08] p-3.5">
                <div className="flex items-center justify-between gap-2">
                  <div className="min-w-0">
                    <div className="flex items-center gap-2">
                      <Icon name="radio" size={16} className="shrink-0 text-accent" />
                      <span className="font-mono text-sm font-semibold tracking-widest text-accent">
                        {jam.room.code}
                      </span>
                      <span className="rounded-full bg-accent/15 px-2 py-0.5 text-[11px] font-medium text-accent">
                        {jam.isHost ? 'Вы хост' : 'Синхронизация'}
                      </span>
                    </div>
                    <p className="mt-1 truncate text-xs text-muted">
                      Участники ({jam.room.participants.length}):{' '}
                      {jam.room.participants.map((p) => (p.is_host ? `${p.username} ★` : p.username)).join(', ')}
                    </p>
                  </div>
                </div>

                <div className="flex flex-wrap items-center gap-2">
                  <Button small icon="link" variant="primary" onClick={() => void copyJamLink()}>
                    Скопировать ссылку
                  </Button>
                  <Button small variant="ghost" onClick={() => { void leaveJam(); setOpen(false); }}>
                    Выйти
                  </Button>
                </div>
              </div>
            ) : (
              <div className="space-y-2.5 px-1">
                <div className="flex flex-wrap items-center gap-2">
                  <Button
                    small
                    icon="radio"
                    variant="primary"
                    busy={jam.busy}
                    onClick={() => void createJam()}
                  >
                    Начать Джем
                  </Button>
                  <form
                    className="flex min-w-0 flex-1 items-center gap-1.5"
                    onSubmit={(e) => {
                      e.preventDefault();
                      handleJoin();
                    }}
                  >
                    <input
                      type="text"
                      value={joinCode}
                      onChange={(e) => setJoinCode(e.target.value.toUpperCase().replace(/[^A-Z0-9]/g, '').slice(0, 6))}
                      placeholder="Код комнаты"
                      aria-label="Код комнаты Джема"
                      maxLength={6}
                      className="h-8 min-w-0 flex-1 rounded-full bg-fg/[0.08] px-3 font-mono text-xs uppercase tracking-wider text-fg outline-none placeholder:font-sans placeholder:tracking-normal placeholder:text-muted focus:ring-1 focus:ring-accent"
                    />
                    <Button type="submit" small variant="ghost" disabled={joinCode.trim().length < 4 || jam.busy}>
                      Войти
                    </Button>
                  </form>
                </div>

                {jam.rooms.length > 0 && (
                  <div className="space-y-1 pt-1">
                    <div className="px-2 text-[11px] text-muted">Активные на сервере</div>
                    {jam.rooms.map((r) => (
                      <button
                        key={r.code}
                        type="button"
                        disabled={jam.busy}
                        onClick={() => void joinJam(r.code).then((ok) => ok && setOpen(false))}
                        className="flex w-full items-center gap-3 rounded-xl px-2.5 py-2 text-left transition-colors hover:bg-fg/[0.06]"
                      >
                        <Icon name="radio" size={16} className="shrink-0 text-accent" />
                        <div className="min-w-0 flex-1">
                          <div className="truncate text-sm font-medium">
                            Джем · {r.host_name}{' '}
                            <span className="font-mono text-xs text-muted">{r.code}</span>
                          </div>
                          <div className="truncate text-xs text-muted">
                            {r.track_title
                              ? `${r.track_title}${r.track_artist ? ` — ${r.track_artist}` : ''} · `
                              : ''}
                            {r.participant_count} слушают
                          </div>
                        </div>
                        <span className="text-xs font-medium text-accent">Войти</span>
                      </button>
                    ))}
                  </div>
                )}
              </div>
            )}
          </section>
        </div>
      </Sheet>
    </>
  );
}

/** Compact green status strip shown inside DesktopPlayer / MiniPlayer ONLY during active Connect remote control or Group Jam. */
export function ConnectStatusBar({ compact = false }: { compact?: boolean }) {
  const { devices, remoteTarget } = usePlaybackDevices();
  const jam = useJam();
  const remoteDevice = remoteTarget ? devices.find((d) => d.id === remoteTarget) ?? null : null;

  if (!remoteDevice && !jam.room) return null;

  if (remoteDevice) {
    const pb = remoteDevice.playback;
    return (
      <div
        role="status"
        className={cx(
          'flex items-center gap-2 bg-accent/15 text-accent',
          compact ? 'px-2.5 py-1 text-xs' : 'border-b border-accent/20 px-4 py-1 text-xs',
        )}
      >
        <Icon name={remoteDevice.mobile ? 'phone' : 'devices'} size={14} className="shrink-0" />
        <span className="min-w-0 flex-1 truncate">
          <strong className="font-medium">Играет на: {remoteDevice.name}</strong>
          {pb?.title ? ` · ${pb.title}` : ''}
        </span>
        <div className="flex shrink-0 items-center gap-0.5">
          <button
            type="button"
            aria-label="Предыдущий трек на устройстве"
            onClick={() => void sendRemoteCommand('prev')}
            className={iconButtonClass('!h-6 !w-6 text-accent')}
          >
            <Icon name="prev" size={14} filled />
          </button>
          <button
            type="button"
            aria-label={pb?.playing ? 'Пауза на устройстве' : 'Воспроизвести на устройстве'}
            onClick={() => void sendRemoteCommand('toggle')}
            className={iconButtonClass('!h-6 !w-6 text-accent')}
          >
            <Icon name={pb?.playing ? 'pause' : 'play'} size={14} filled={!pb?.playing} stroke={pb?.playing ? 3 : 2} />
          </button>
          <button
            type="button"
            aria-label="Следующий трек на устройстве"
            onClick={() => void sendRemoteCommand('next')}
            className={iconButtonClass('!h-6 !w-6 text-accent')}
          >
            <Icon name="next" size={14} filled />
          </button>
        </div>
        <button
          type="button"
          onClick={() => void sendRemoteCommand('transfer_here')}
          className="shrink-0 rounded-full bg-accent/20 px-2 py-0.5 font-medium text-accent transition-colors hover:bg-accent/30"
        >
          Перенести сюда
        </button>
        <button
          type="button"
          aria-label="Закрыть удалённое управление"
          onClick={() => selectRemoteDevice(null)}
          className={iconButtonClass('!h-6 !w-6 text-accent/80 hover:text-accent')}
        >
          <Icon name="x" size={13} />
        </button>
      </div>
    );
  }

  const room = jam.room!;
  return (
    <div
      role="status"
      className={cx(
        'flex items-center gap-2 bg-accent/15 text-accent',
        compact ? 'px-2.5 py-1 text-xs' : 'border-b border-accent/20 px-4 py-1 text-xs',
      )}
    >
      <Icon name="radio" size={14} className="shrink-0" />
      <span className="min-w-0 flex-1 truncate">
        <strong className="font-medium">Джем · {room.code}</strong>
        {' · '}
        {room.participants.length} слушают
        {jam.isHost ? ' · Вы хост' : ` · Хост: ${room.host_name}`}
      </span>
      <button
        type="button"
        onClick={() => void copyJamLink()}
        className="shrink-0 rounded-full bg-accent/20 px-2 py-0.5 font-medium text-accent transition-colors hover:bg-accent/30"
      >
        Ссылка
      </button>
      <button
        type="button"
        onClick={() => void leaveJam()}
        className="shrink-0 rounded-full px-1.5 py-0.5 text-accent/80 transition-colors hover:bg-accent/20 hover:text-accent"
      >
        Выйти
      </button>
    </div>
  );
}

export function PlaybackTransferOffer() {
  const { incoming, receiving } = usePlaybackDevices();
  const track = incoming?.snapshot.queue[incoming.snapshot.index];
  return (
    <Sheet open={!!incoming || receiving} onClose={() => answerPlaybackTransfer(false)} title="Продолжить здесь?"
      footer={incoming && (
        <div className="flex justify-end gap-2 px-4 py-3">
          <Button small onClick={() => answerPlaybackTransfer(false)}>Отмена</Button>
          <Button small variant="primary" onClick={() => answerPlaybackTransfer(true)}>
            {incoming.snapshot.autoplay ? 'Продолжить' : 'Принять'}
          </Button>
        </div>
      )}>
      {track && (
        <div className="flex items-center px-5 py-4">
          <TrackCell track={{ title: track.title, cover: track.cover_small_url || track.cover_url, identity: track }} sub={`${track.artist} · ${incoming?.sourceName ?? ''}`} />
        </div>
      )}
      {receiving && <div className="flex items-center gap-2 px-5 py-4 text-muted"><Spinner size={17} /> Подготавливаем воспроизведение</div>}
    </Sheet>
  );
}
