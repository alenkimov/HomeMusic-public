import { toggle, useListen } from '../lib/listen';
import { useHubReachable } from '../lib/reach';
import { OFFLINE_WAVE, useWaveReserve } from '../lib/offlineWave';
import { Link, navigate } from '../lib/router';
import { tastePath, useNewcomer } from '../lib/taste';
import { startWave, useWave } from '../lib/wave';
import { Icon } from './Icon';

export function WaveHero() {
  const { personal, starting, usingReserve } = useWave();
  const wave = useListen((s) => !!s.track && s.context.startsWith('wave:'));
  const localWave = useListen((s) => s.context === OFFLINE_WAVE && !!s.track);
  const phase = useListen((s) => s.phase);
  const newcomer = useNewcomer();
  const online = useHubReachable();
  const reserve = useWaveReserve();
  const busy = starting === '';
  const own = localWave || (wave && personal);
  const on = own && phase !== 'ended';
  const playing = on && phase === 'playing';
  // wanted to play (loading the next track counts): the button then offers a pause
  const running = on && (playing || phase === 'loading' || phase === 'resolving');
  const pick = online && newcomer && !own && !busy;
  const offline = !online || usingReserve || localWave;
  const note = busy ? 'Подбираем треки…'
    : offline && on ? 'Слушаете офлайн'
    : !online && !reserve.ready ? 'Нет скачанных треков'
    : !online ? 'Доступна офлайн'
    : running ? 'Сейчас играет' : on ? 'На паузе' : pick ? 'Выберите исполнителей' : '';
  const label = busy ? 'Моя волна: запускаем' : running ? 'Моя волна: пауза' : on ? 'Моя волна: продолжить' : pick ? 'Моя волна: выбрать исполнителей' : 'Моя волна: слушать';

  return (
    <section aria-label="Моя волна" className="flex items-center gap-1 @[24rem]:gap-3">
      <svg aria-hidden viewBox="0 0 42 36" className="hidden h-9 w-11 shrink-0 text-accent @[21rem]:block" stroke="currentColor" strokeWidth="3" strokeLinecap="round">
        <path d="M3 16v4 M9 10v16 M15 4v28 M21 13v10 M27 8v20 M33 12v12 M39 16v4" />
      </svg>
      <div className="min-w-0 flex-1">
        <h2 className="hm-section-name">Моя волна</h2>
        {note && <p className="text-[13px] text-muted">{note}</p>}
      </div>
      <button
          type="button"
          onClick={() => (on ? toggle() : pick ? navigate(tastePath('wave')) : void startWave(null, 'home_card'))}
          disabled={starting !== null || (!online && !on && !reserve.ready)}
          aria-label={label}
          className="inline-flex h-11 shrink-0 items-center gap-2 rounded-full bg-accent px-3 sm:px-4 font-semibold text-on-accent disabled:opacity-60">
        <Icon name={running ? 'pause' : 'play'} size={18} filled />
        {busy ? 'Запуск…' : running ? 'Пауза' : pick ? 'Выбрать' : on ? 'Продолжить' : 'Слушать'}
      </button>
      <Link to={online ? tastePath() : '/offline'} title="Настройки волны" aria-label="Настройки волны" className="grid size-11 place-items-center rounded-full text-muted hover:bg-raised hover:text-fg">
        <Icon name="sliders" size={20} />
      </Link>
    </section>
  );
}
