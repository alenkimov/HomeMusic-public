import { useSyncExternalStore } from 'react';

// Input capabilities stay constant while a desktop window is resized.
function media(query: string) {
  const match = typeof window !== 'undefined' && window.matchMedia ? window.matchMedia(query) : null;
  const subscribe = (fn: () => void) => {
    match?.addEventListener('change', fn);
    return () => match?.removeEventListener('change', fn);
  };
  const get = () => !!match?.matches;
  return { get, useMatch: () => useSyncExternalStore(subscribe, get, () => false) };
}
const finePointer = media('(hover: hover) and (pointer: fine)');
const desktopShell = media('(min-width: 720px) and (hover: hover) and (pointer: fine)');
export const hasFinePointer = finePointer.get;
export const isDesktop = desktopShell.get;
export const useDesktop = desktopShell.useMatch;
export const useWideTable = media('(min-width: 800px) and (hover: hover) and (pointer: fine)').useMatch;
