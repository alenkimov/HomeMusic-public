import { toggle, useListen } from '../lib/listen';
import { useHubReachable } from '../lib/reach';
import { OFFLINE_WAVE, useWaveReserve } from '../lib/offlineWave';
import { Link, navigate } from '../lib/router';
import { tastePath, useNewcomer } from '../lib/taste';
import { startWave, useWave } from '../lib/wave';
import { Icon } from './Icon';
import { iconButtonClass } from './ui';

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
    <section aria-label="Моя волна" className="flex items-center justify-center gap-2 pt-4 @[44rem]:pt-6">
      <button
          type="button"
          onClick={() => (on ? toggle() : pick ? navigate(tastePath('wave')) : void startWave(null, 'home_card'))}
          disabled={starting !== null || (!online && !on && !reserve.ready)}
          aria-label={label}
          className="group inline-flex min-h-11 items-center gap-3 rounded-full disabled:opacity-60">
        <span className="grid size-11 place-items-center rounded-full bg-accent text-on-accent transition-[transform,filter] duration-150 group-hover:scale-105 group-hover:brightness-[1.08] group-active:scale-95">
          <Icon name={running ? 'pause' : 'play'} size={20} filled />
        </span>
        <span className="text-left">
          <span className="hm-section-name block">Моя волна</span>
          {(offline || pick || busy) && <span className="block text-xs text-muted" role="status">{note}</span>}
        </span>
      </button>
      <Link to={online ? tastePath() : '/offline'} title="Настройки волны" aria-label="Настройки волны" className={iconButtonClass('text-muted hover:text-fg')}>
        <Icon name="sliders" size={20} />
      </Link>
    </section>
  );
}
