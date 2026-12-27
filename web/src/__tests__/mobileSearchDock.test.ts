import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

describe('native iOS LiquidGlassSearchBar bridge & mobile search focus sync', () => {
  beforeEach(() => {
    vi.stubGlobal('navigator', {
      userAgent: 'Mozilla/5.0 (iPhone; CPU iPhone OS 26_0 like Mac OS X) AppleWebKit/605.1.15 HomeMusicIOS/2026.12.74',
      maxTouchPoints: 5,
    });
    vi.stubGlobal('document', {
      activeElement: null,
      documentElement: {
        dataset: {},
        style: {
          setProperty: vi.fn(),
          getPropertyValue: () => '',
        },
      },
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    });
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('routes native LiquidGlassSearchBar input, submit, focus, and close events to the topmost search owner', async () => {
    const postMessage = vi.fn();
    vi.stubGlobal('window', {
      HomeMusicIOS: {
        versionName: '2026.12.74',
        versionCode: 20261274,
        serverUrl: 'https://music.example.test',
        nativeSearchBar: true,
      },
      webkit: {
        messageHandlers: {
          homemusic: { postMessage },
        },
      },
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      setTimeout,
      clearTimeout,
    });

    const {
      focusIosSearchBar,
      isTopIosSearchOwner,
      registerIosSearchOwner,
      supportsIosNativeSearchBar,
      syncIosSearchBar,
    } = await import('../lib/nativeIos');
    const { setIosNativeSearchFocused } = await import('../lib/mobileSearch');

    expect(supportsIosNativeSearchBar()).toBe(true);

    const ownerA = Symbol('search-tab');
    const inputsA: string[] = [];
    const submitsA: string[] = [];
    let closedA = 0;

    const offA = registerIosSearchOwner(ownerA, {
      onInput: (t) => inputsA.push(t),
      onSubmit: (t) => submitsA.push(t),
      onClose: () => {
        closedA += 1;
      },
      onFocus: (f) => setIosNativeSearchFocused(f),
    });

    expect(isTopIosSearchOwner(ownerA)).toBe(true);

    syncIosSearchBar({
      visible: true,
      text: 'Ado',
      placeholder: 'Трек, артист или альбом',
      count: 13,
      closable: false,
      dockOffset: 118,
      focus: true,
      selectAll: true,
    });
    expect(postMessage).toHaveBeenCalledWith({
      cmd: 'searchBarSync',
      visible: true,
      text: 'Ado',
      placeholder: 'Трек, артист или альбом',
      count: 13,
      closable: false,
      dockOffset: 118,
      focus: true,
      selectAll: true,
    });

    focusIosSearchBar(true);
    expect(postMessage).toHaveBeenCalledWith({ cmd: 'searchBarFocus', selectAll: true });

    const dispatch = (window as Window & { __hmIosSearchEvent?: (k: string, v?: string) => void }).__hmIosSearchEvent;
    expect(typeof dispatch).toBe('function');

    dispatch?.('focus', '1');
    expect(document.documentElement.dataset.iosGlassSearch).toBe('1');

    dispatch?.('input', 'Дикий Запад');
    expect(inputsA).toEqual(['Дикий Запад']);

    dispatch?.('submit', 'Дикий Запад');
    expect(submitsA).toEqual(['Дикий Запад']);

    dispatch?.('focus', '0');
    expect(document.documentElement.dataset.iosGlassSearch).toBeUndefined();

    dispatch?.('close', '');
    expect(closedA).toBe(1);

    offA();
    await Promise.resolve();
    expect(postMessage).toHaveBeenLastCalledWith({
      cmd: 'searchBarSync',
      visible: false,
      text: '',
      placeholder: 'Поиск',
      closable: false,
      dockOffset: 0,
      focus: false,
    });
  });

  it('coalesces same-tick search owner replacement without dropping native focus and primes 1-tap focus', async () => {
    const postMessage = vi.fn();
    vi.stubGlobal('window', {
      HomeMusicIOS: {
        versionName: '2026.12.79',
        versionCode: 20261279,
        serverUrl: 'https://music.example.test',
        nativeSearchBar: true,
      },
      webkit: {
        messageHandlers: {
          homemusic: { postMessage },
        },
      },
      matchMedia: () => ({ matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn() }),
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      setTimeout,
      clearTimeout,
    });

    const { registerIosSearchOwner } = await import('../lib/nativeIos');
    const { consumeMobileSearchFocus, primeMobileSearchFocus } = await import('../lib/mobileSearch');

    expect(consumeMobileSearchFocus()).toBe(false);
    primeMobileSearchFocus();
    expect(postMessage).toHaveBeenCalledWith({ cmd: 'searchBarFocus', selectAll: true });
    expect(consumeMobileSearchFocus()).toBe(true);
    expect(consumeMobileSearchFocus()).toBe(false);

    postMessage.mockClear();
    const nop = { onInput: () => {}, onSubmit: () => {}, onClose: () => {}, onFocus: () => {} };
    const offFirst = registerIosSearchOwner(Symbol('loading-dock'), nop);
    offFirst();
    const offSecond = registerIosSearchOwner(Symbol('loaded-dock'), nop);
    await Promise.resolve();
    expect(postMessage).not.toHaveBeenCalledWith(expect.objectContaining({ cmd: 'searchBarSync', visible: false }));

    offSecond();
    await Promise.resolve();
    expect(postMessage).toHaveBeenCalledWith(expect.objectContaining({ cmd: 'searchBarSync', visible: false }));
  });
});
