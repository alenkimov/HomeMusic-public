import { useVoiceSearch } from '../lib/voiceSearch';
import type { TinyAsrLang } from '../lib/tinyAsrOffline';
import { Icon } from './Icon';
import { Spinner, cx } from './ui';

export interface VoiceSearchButtonProps {
  onResult: (text: string) => void;
  onError?: (message: string) => void;
  language?: TinyAsrLang;
  size?: 'sm' | 'md';
  className?: string;
}

export function VoiceSearchButton({
  onResult,
  onError,
  language,
  size = 'md',
  className,
}: VoiceSearchButtonProps) {
  const { phase, downloadPercent, toggle } = useVoiceSearch({ onResult, onError, language });

  const downloading = phase === 'downloading';
  const recording = phase === 'recording';
  const processing = phase === 'processing';
  const busy = downloading || processing;

  const label = downloading
    ? `Загрузка голосовой модели (34 МБ)… ${downloadPercent} %`
    : recording
      ? 'Остановить запись'
      : processing
        ? 'Распознавание…'
        : 'Голосовой поиск';

  const dim = size === 'sm' ? 'size-8' : 'h-9 w-9';
  const iconSize = size === 'sm' ? 17 : 18;

  return (
    <button
      type="button"
      data-voice-btn=""
      aria-label={label}
      title={label}
      aria-pressed={recording}
      aria-busy={busy || undefined}
      disabled={busy}
      onClick={toggle}
      className={cx(
        'relative flex shrink-0 items-center justify-center rounded-full transition-[background-color,color,transform] duration-150 active:scale-95 disabled:pointer-events-none disabled:opacity-75',
        dim,
        recording
          ? 'bg-danger/20 text-danger ring-1 ring-inset ring-danger/60'
          : 'text-[#b3b3b3] hover:bg-white/10 hover:text-white',
        className,
      )}
    >
      {busy ? (
        <Spinner size={iconSize - 2} className="text-accent" />
      ) : (
        <Icon name="mic" size={iconSize} />
      )}
      {recording && (
        <span
          aria-hidden="true"
          className="absolute right-1 top-1 size-2 rounded-full bg-danger ring-1 ring-bg"
        />
      )}
    </button>
  );
}
