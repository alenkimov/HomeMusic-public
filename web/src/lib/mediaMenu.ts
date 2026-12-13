import { menuPressProps, type MenuAt } from '../components/ContextMenu';

export type MediaTarget = {
  path: string; title: string; artist?: string | null; cover?: string | null;
};

const requests = new EventTarget();

export function mediaMenuProps(target: MediaTarget) {
  return menuPressProps((at) => {
    requests.dispatchEvent(new CustomEvent('open', { detail: { ...target, at } }));
  });
}

export function listenMediaMenu(open: (target: MediaTarget & { at: MenuAt }) => void) {
  const receive = (e: Event) => open((e as CustomEvent).detail);
  requests.addEventListener('open', receive);
  return () => requests.removeEventListener('open', receive);
}
