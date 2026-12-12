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
  const caption = busy ? 'busy'
    : offline && on ? 'offline-playing'
    : !online && !reserve.ready ? 'offline-empty'
    : !online ? 'offline-ready'
    : running ? 'playing' : on ? 'paused' : pick ? 'pick' : 'idle';
  const captions: Array<[string, string]> = [
    ['idle', 'Бесконечный поток под ваш вкус'],
    ['pick', 'Выберите исполнителей, чтобы начать'],
    ['busy', 'Подбираем первые треки…'],
    ['playing', 'Играет — подстраивается под каждый пропуск и ♥'],
    ['paused', 'На паузе — продолжим с того же места'],
    ['offline-playing', 'Офлайн-волна'],
    ['offline-ready', 'Готова играть без сети'],
    ['offline-empty', 'Запас треков для офлайна пуст'],
  ];
  const label = busy ? 'Моя волна: запускаем' : running ? 'Моя волна: пауза' : on ? 'Моя волна: продолжить' : pick ? 'Моя волна: выбрать исполнителей' : 'Моя волна: слушать';

  return (
    <section className="mx-4 mb-3 mt-5 flex items-center gap-2 border-y border-line py-3">
      <div className="min-w-0 flex-1">
        <h2 className="text-xl font-semibold">Моя волна</h2>
        <p className={caption === 'idle' ? 'hidden text-sm text-muted sm:block' : 'text-sm text-muted'}>{captions.find(([key]) => key === caption)?.[1]}</p>
      </div>
      <button
          type="button"
          onClick={() => (on ? toggle() : pick ? navigate(tastePath('wave')) : void startWave(null, 'home_card'))}
          disabled={starting !== null || (!online && !on && !reserve.ready)}
          aria-label={label}
          className="inline-flex h-11 shrink-0 items-center gap-2 rounded-full bg-accent px-3 sm:px-4 font-semibold text-on-accent disabled:opacity-60">
        <Icon name={busy || running ? 'pause' : 'play'} size={18} filled />
        {busy || running ? 'Пауза' : pick ? 'Выбрать' : 'Слушать'}
      </button>
      <Link to={online ? tastePath() : '/offline'} title="Настройки волны" aria-label="Настройки волны" className="grid size-11 place-items-center">
        <Icon name="sliders" size={20} />
      </Link>
    </section>
  );
}
