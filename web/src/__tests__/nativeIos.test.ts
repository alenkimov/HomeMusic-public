import { afterEach, describe, expect, it } from 'vitest';
import { formats, resetFormatsCache } from '../lib/formats';
import { createNativeIosAudioDeck, getNativeIos, isNativeIos } from '../lib/nativeIos';

interface SentMessage {
  cmd: string;
  deckId?: number;
  url?: string;
  volume?: number;
  muted?: boolean;
  seconds?: number;
  rate?: number;
}

function makeFakeElement(): HTMLAudioElement {
  const target = new EventTarget();
  const attrs = new Map<string, string>();
  Object.assign(target, {
    getAttribute: (k: string) => attrs.get(k) ?? null,
    removeAttribute: (k: string) => {
      attrs.delete(k);
    },
  });
  return target as HTMLAudioElement;
}

describe('Native iOS AVPlayer audio deck bridge', () => {
  const origWindow = globalThis.window;

  afterEach(() => {
    resetFormatsCache();
    if (origWindow === undefined) {
      Reflect.deleteProperty(globalThis, 'window');
    } else {
      globalThis.window = origWindow;
    }
  });

  it('activates only when both window.HomeMusicIOS and webkit.messageHandlers.homemusic exist', () => {
    expect(isNativeIos()).toBe(false);
    expect(getNativeIos()).toBeNull();

    const sent: SentMessage[] = [];
    const fakeWin = {
      location: { origin: 'https://music.pleasedonthackme.ru' },
      HomeMusicIOS: {
        versionName: '2026.12.61',
        versionCode: 20261261,
        serverUrl: 'https://music.pleasedonthackme.ru',
      },
      webkit: {
        messageHandlers: {
          homemusic: {
            postMessage: (msg: SentMessage) => {
              sent.push(msg);
            },
          },
        },
      },
    };
    Object.assign(globalThis, { window: fakeWin });

    expect(isNativeIos()).toBe(true);
    expect(getNativeIos()?.versionName).toBe('2026.12.61');

    const deck = createNativeIosAudioDeck(makeFakeElement());
    const events: string[] = [];
    for (const ev of ['loadedmetadata', 'canplay', 'playing', 'pause', 'ended']) {
      deck.addEventListener(ev, () => events.push(ev));
    }

    deck.volume = 0.42;
    deck.src = '/api/listen/stream?ref=dz:123';
    expect(deck.src).toBe('https://music.pleasedonthackme.ru/api/listen/stream?ref=dz:123');
    expect(sent.some((m) => m.cmd === 'deckLoad' && m.url === 'https://music.pleasedonthackme.ru/api/listen/stream?ref=dz:123')).toBe(true);
    expect(sent.some((m) => m.cmd === 'deckVolume' && Math.abs((m.volume ?? 0) - 0.42) < 1e-6)).toBe(true);

    const deckId = sent.find((m) => m.cmd === 'deckLoad')?.deckId ?? 0;
    const playPromise = deck.play();
    const emit = (fakeWin as { __hmIosDeckEvent?: (id: number, ev: string, p?: Record<string, unknown>) => void }).__hmIosDeckEvent;
    expect(typeof emit).toBe('function');
    emit?.(deckId, 'loadedmetadata', { duration: 195.4, currentTime: 0 });
    emit?.(deckId, 'canplay', { duration: 195.4, currentTime: 0 });
    emit?.(deckId, 'playing', { duration: 195.4, currentTime: 1.25 });

    return playPromise.then(() => {
      expect(deck.paused).toBe(false);
      expect(deck.duration).toBeCloseTo(195.4, 2);
      expect(deck.currentTime).toBeGreaterThanOrEqual(1.25);
      expect(events).toEqual(['loadedmetadata', 'canplay', 'playing']);

      deck.currentTime = 48.5;
      expect(sent.some((m) => m.cmd === 'deckSeek' && m.seconds === 48.5)).toBe(true);

      deck.pause();
      expect(deck.paused).toBe(true);
      expect(sent.some((m) => m.cmd === 'deckPause')).toBe(true);

      deck.removeAttribute('src');
      expect(deck.getAttribute('src')).toBeNull();
      expect(sent.some((m) => m.cmd === 'deckClear')).toBe(true);
    });
  });

  it('disables opus-mp4 negotiation on native iOS so AVPlayer always receives hardware-decoded AAC/MP3/FLAC', () => {
    const fakeWin = {
      location: { origin: 'https://music.pleasedonthackme.ru' },
      HomeMusicIOS: {
        versionName: '2026.12.65',
        versionCode: 20261265,
        serverUrl: 'https://music.pleasedonthackme.ru',
      },
      webkit: {
        messageHandlers: {
          homemusic: {
            postMessage: () => {},
          },
        },
      },
    };
    Object.assign(globalThis, { window: fakeWin });
    resetFormatsCache();

    expect(isNativeIos()).toBe(true);
    expect(formats()).toEqual({ cant: 'ogg,webm', can: '' });
  });
});
