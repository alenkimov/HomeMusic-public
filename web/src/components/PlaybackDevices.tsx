import { useEffect, useState } from 'react';
import { disconnectCast, ensureCastSdk, openCastPicker, useChromecast } from '../lib/chromecast';
import { useListen } from '../lib/listen';
import { isUpload } from '../lib/listenTrack';
import { OFFLINE_WAVE } from '../lib/offlineWave';
import { answerPlaybackTransfer, transferPlayback, usePlaybackDevices } from '../lib/playbackDevices';
import { Icon } from './Icon';
import { TrackCell } from './Track';
import { Button, IconButton, Sheet, Spinner } from './ui';

export function PlaybackDevicesButton({ size = 19, className = '!h-9 !w-9' }: { size?: number; className?: string } = {}) {
  const [open, setOpen] = useState(false);
  const available = useListen((state) => !!state.track && state.context !== OFFLINE_WAVE && !isUpload(state.track)
    && (state.phase === 'playing' || state.phase === 'paused'));
  const { devices, connected, sending } = usePlaybackDevices();
  const cast = useChromecast();

  useEffect(() => {
    if (open && cast.supported) void ensureCastSdk();
  }, [open, cast.supported]);

  const iconTone = cast.connected ? 'text-accent hover:text-accent' : 'text-muted hover:text-fg';

  return (
    <>
      <IconButton
        icon="devices"
        size={size}
        label={cast.connected ? `Играет на ${cast.deviceName ?? 'Chromecast'}` : 'Устройства воспроизведения'}
        disabled={(!available && !cast.connected) || sending}
        busy={sending || cast.connecting}
        className={`${className} ${iconTone}`}
        onClick={() => setOpen(true)}
      />
      <Sheet open={open} onClose={() => setOpen(false)} title="Устройства воспроизведения">
        <div className="space-y-1 px-3 py-3">
          <div className={`flex items-center gap-3 rounded-xl px-3 py-3 ${cast.connected ? 'text-fg' : 'text-accent'}`}>
            <Icon name="devices" size={20} className={cast.connected ? 'text-muted' : undefined} />
            <span className="min-w-0 flex-1">Это устройство</span>
            {!cast.connected && <Icon name="check" size={17} className="ml-auto" />}
          </div>

          {cast.supported && (
            cast.connected ? (
              <div className="flex items-center gap-3 rounded-xl bg-accent/10 px-3 py-3 text-accent">
                <Icon name="wave" size={20} className="shrink-0" />
                <span className="min-w-0 flex-1 truncate font-medium">{cast.deviceName ?? 'Chromecast'}</span>
                <Button small variant="ghost" onClick={() => { disconnectCast(true); setOpen(false); }}>
                  Отключить
                </Button>
              </div>
            ) : (
              <button
                type="button"
                disabled={!available || cast.connecting}
                className="flex w-full items-center gap-3 rounded-xl px-3 py-3 text-left transition-colors duration-150 hover:bg-fg/[0.06] active:bg-fg/[0.11] disabled:opacity-50"
                onClick={() => { setOpen(false); void openCastPicker(); }}
              >
                <Icon name="wave" size={20} className="shrink-0 text-muted" />
                <span className="min-w-0 flex-1 truncate">Chromecast / Google-колонка</span>
                <span className="text-sm text-muted">{cast.connecting ? 'Подключение…' : 'Выбрать'}</span>
              </button>
            )
          )}

          {devices.map((device) => (
            <button key={device.id} type="button" disabled={!available || !connected || sending}
              className="flex w-full items-center gap-3 rounded-xl px-3 py-3 text-left transition-colors duration-150 hover:bg-fg/[0.06] active:bg-fg/[0.11] disabled:opacity-50"
              onClick={() => { setOpen(false); void transferPlayback(device.id); }}>
              <Icon name={device.mobile ? 'phone' : 'devices'} size={20} className="shrink-0 text-muted" />
              <span className="min-w-0 flex-1 truncate">{device.name}</span>
              <span className="text-sm text-muted">Передать</span>
            </button>
          ))}
          {!devices.length && !cast.connected && (
            <p className="px-3 py-3 text-sm text-muted">
              {connected ? 'Откройте Хаб на другом устройстве под этим же аккаунтом.' : 'Связываемся с Хабом'}
            </p>
          )}
        </div>
      </Sheet>
    </>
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
