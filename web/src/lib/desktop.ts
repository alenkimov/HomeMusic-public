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
const pointer = media('(hover: hover) and (pointer: fine)');
export const isDesktop = pointer.get;
export const useDesktop = pointer.useMatch;
export const useWideTable = media('(min-width: 800px) and (hover: hover) and (pointer: fine)').useMatch;
