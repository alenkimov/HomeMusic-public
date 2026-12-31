import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const putAppearanceMock = vi.fn<
  (patch: { icon?: string; accent?: string }, uid?: number) => Promise<void>
>(() => Promise.resolve());

vi.mock('../lib/appearance', async () => {
  const actual = await vi.importActual<typeof import('../lib/appearance')>('../lib/appearance');
  return {
    ...actual,
    putAppearance: putAppearanceMock,
  };
});

interface TestBridgeWindow {
  __hmNativeAction?: (action: string, arg?: string) => void;
  addEventListener: EventTarget['addEventListener'];
  removeEventListener: EventTarget['removeEventListener'];
  dispatchEvent: EventTarget['dispatchEvent'];
}

function installTestWindow(): TestBridgeWindow {
  const bus = new EventTarget();
  const win: TestBridgeWindow = {
    addEventListener: bus.addEventListener.bind(bus),
    removeEventListener: bus.removeEventListener.bind(bus),
    dispatchEvent: bus.dispatchEvent.bind(bus),
  };
  vi.stubGlobal('window', win);
  return win;
}

describe('native tray appearance actions in __hmNativeAction', () => {
  beforeEach(() => {
    vi.resetModules();
    putAppearanceMock.mockClear();
    putAppearanceMock.mockImplementation(() => Promise.resolve());
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('dispatches setIcon and setAccent to putAppearance and ignores missing args', async () => {
    const win = installTestWindow();
    const { initNativeAndroidBridge } = await import('../lib/nativeAndroid');
    initNativeAndroidBridge({
      getCurrentLiked: () => false,
      onToggleLike: vi.fn(),
      onBack: () => false,
      onOpenRoute: vi.fn(),
    });

    win.__hmNativeAction?.('setIcon', 'spirit');
    expect(putAppearanceMock).toHaveBeenCalledTimes(1);
    expect(putAppearanceMock).toHaveBeenCalledWith({ icon: 'spirit' });

    win.__hmNativeAction?.('setAccent', 'lavender');
    expect(putAppearanceMock).toHaveBeenCalledTimes(2);
    expect(putAppearanceMock).toHaveBeenCalledWith({ accent: 'lavender' });

    win.__hmNativeAction?.('setIcon');
    win.__hmNativeAction?.('setAccent', '');
    expect(putAppearanceMock).toHaveBeenCalledTimes(2);
  });

  it('handles openCustomIconDialog and openCustomAccentDialog with listener prevention vs route fallback', async () => {
    const win = installTestWindow();
    const onOpenRoute = vi.fn();
    const { initNativeAndroidBridge } = await import('../lib/nativeAndroid');
    initNativeAndroidBridge({
      getCurrentLiked: () => false,
      onToggleLike: vi.fn(),
      onBack: () => false,
      onOpenRoute,
    });

    // Without a mounted LogoAppearanceMenu listener, falls back to appearance route.
    win.__hmNativeAction?.('openCustomIconDialog');
    win.__hmNativeAction?.('openCustomAccentDialog');
    expect(onOpenRoute).toHaveBeenCalledTimes(2);
    expect(onOpenRoute).toHaveBeenNthCalledWith(1, '/settings?tab=appearance');
    expect(onOpenRoute).toHaveBeenNthCalledWith(2, '/settings?tab=appearance');

    // When LogoAppearanceMenu handles and cancels the custom event, skips route navigation.
    onOpenRoute.mockClear();
    const iconHandler = vi.fn((e: Event) => {
      e.preventDefault();
    });
    const accentHandler = vi.fn((e: Event) => {
      e.preventDefault();
    });
    win.addEventListener('hm:open-custom-icon', iconHandler);
    win.addEventListener('hm:open-custom-accent', accentHandler);

    win.__hmNativeAction?.('openCustomIconDialog');
    win.__hmNativeAction?.('openCustomAccentDialog');

    expect(iconHandler).toHaveBeenCalledTimes(1);
    expect(accentHandler).toHaveBeenCalledTimes(1);
    expect(onOpenRoute).not.toHaveBeenCalled();

    win.removeEventListener('hm:open-custom-icon', iconHandler);
    win.removeEventListener('hm:open-custom-accent', accentHandler);
  });

  it('logs and swallows putAppearance errors from tray actions without unhandled rejection', async () => {
    const win = installTestWindow();
    const debugSpy = vi.spyOn(console, 'debug').mockImplementation(() => {});
    putAppearanceMock.mockRejectedValueOnce(new Error('network down'));

    const { initNativeAndroidBridge } = await import('../lib/nativeAndroid');
    initNativeAndroidBridge({
      getCurrentLiked: () => false,
      onToggleLike: vi.fn(),
      onBack: () => false,
      onOpenRoute: vi.fn(),
    });

    win.__hmNativeAction?.('setIcon', 'crystal');
    await Promise.resolve();
    await Promise.resolve();

    expect(debugSpy).toHaveBeenCalledWith('tray setIcon failed', expect.any(Error));
    debugSpy.mockRestore();
  });
});
