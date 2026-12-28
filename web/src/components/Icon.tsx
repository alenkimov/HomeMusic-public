// Inline stroke icons (24x24, currentColor) — no icon font, no extra requests.
const PATHS = {
  search: 'M11 4a7 7 0 1 0 0 14 7 7 0 0 0 0-14Zm9 16-4.35-4.35',
  download: 'M12 4v11m0 0-4.5-4.5M12 15l4.5-4.5M5 19h14',
  library: 'M5 4v16M10 4v16M15 5l4 14.5',
  wave: 'M3 12c2.25-4.5 3.75-4.5 6 0s3.75 4.5 6 0 3.75-4.5 6 0',
  minus: 'M5 12h14',
  nodes: 'M6 8a2 2 0 1 0 0-4 2 2 0 0 0 0 4ZM18.5 10.5a2 2 0 1 0 0-4 2 2 0 0 0 0 4ZM10.5 20a2 2 0 1 0 0-4 2 2 0 0 0 0 4ZM8 6.4l8.5 1.7M6.8 7.9 9.8 16.1M17.2 10.1l-5.4 6.3',
  target: 'M12 6a6 6 0 1 0 0 12 6 6 0 0 0 0-12Zm0-4v4m0 12v4M2 12h4m12 0h4',
  shuffleSmart: 'M3 7h3.5c2 0 3.2 1 4.3 2.6l2.4 4.8C14.3 16 15.5 17 17.5 17H21m0 0-3-3m3 3-3 3M3 17h3.5c1.3 0 2.2-.4 3-1.2M18.5 2.5l.9 2.1 2.1.9-2.1.9-.9 2.1-.9-2.1-2.1-.9 2.1-.9z',
  sparkle: 'M12 3l1.8 5.2L19 10l-5.2 1.8L12 17l-1.8-5.2L5 10l5.2-1.8L12 3Zm6 12 .8 2.2L21 18l-2.2.8L18 21l-.8-2.2L15 18l2.2-.8L18 15Z',
  more: 'M5 12h.01M12 12h.01M19 12h.01',
  check: 'M5 12.5 10 17.5 19 7',
  x: 'M6 6l12 12M18 6 6 18',
  back: 'M15 5l-7 7 7 7',
  chevron: 'M9 5l7 7-7 7',
  down: 'M5 9l7 7 7-7',
  arrowsUpDown: 'M7 16V4m0 0-3 3m3-3 3 3M17 8v12m0 0-3-3m3 3 3-3',
  home: 'M4 11 12 4l8 7v8.5a.5.5 0 0 1-.5.5H15v-6H9v6H4.5a.5.5 0 0 1-.5-.5V11Z',
  shuffle: 'M3 7h3.5c2 0 3.2 1 4.3 2.6l2.4 4.8C14.3 16 15.5 17 17.5 17H21m0 0-3-3m3 3-3 3M3 17h3.5c1.3 0 2.2-.4 3-1.2M21 7h-3.5c-1.3 0-2.2.4-3 1.2M21 7l-3-3m3 3-3 3',
  repeat: 'M17 3l3 3-3 3M4 11V9.5A3.5 3.5 0 0 1 7.5 6H20M7 21l-3-3 3-3m13-2v1.5a3.5 3.5 0 0 1-3.5 3.5H4',
  repeat1: 'M17 3l3 3-3 3M4 11V9.5A3.5 3.5 0 0 1 7.5 6H20M7 21l-3-3 3-3m13-2v1.5a3.5 3.5 0 0 1-3.5 3.5H4M11.5 10.5 13 9.5v5',
  queue: 'M4 4.5h16M4 9.5h16M4 13.5v6l5-3-5-3ZM12 16.5h8',
  queueNext: 'M4 4.5v6l5-3-5-3ZM12 7.5h8M4 14.5h16M4 19.5h16',
  devices: 'M12 17H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2v2M8 21h4m-2-4v4m6-11h4a2 2 0 0 1 2 2v7a2 2 0 0 1-2 2h-4a2 2 0 0 1-2-2v-7a2 2 0 0 1 2-2Zm2 8h.01',
  phone: 'M8 3h8a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2Zm3 15h2',
  radio: 'M4.9 19.1a10 10 0 0 1 0-14.2m14.2 0a10 10 0 0 1 0 14.2M7.8 16.2a6 6 0 0 1 0-8.4m8.4 0a6 6 0 0 1 0 8.4M12 13a1 1 0 1 0 0-2 1 1 0 0 0 0 2Z',
  plus: 'M12 5v14M5 12h14',
  upload: 'M12 20V9m0 0-4.5 4.5M12 9l4.5 4.5M5 5h14',
  lyrics: 'M6 4h12a3 3 0 0 1 3 3v7a3 3 0 0 1-3 3h-6l-5 4v-4H6a3 3 0 0 1-3-3V7a3 3 0 0 1 3-3ZM10 8.5v2.5c0 1-.5 1.7-1.5 2M15 8.5v2.5c0 1-.5 1.7-1.5 2',
  mic: 'M12 3a3 3 0 0 0-3 3v6a3 3 0 0 0 6 0V6a3 3 0 0 0-3-3ZM5 11a7 7 0 0 0 14 0M12 18v3M9 21h6',
  note: 'M9 18V6l10-2v12M9 18a3 3 0 1 1-6 0 3 3 0 0 1 6 0Zm10-2a3 3 0 1 1-6 0 3 3 0 0 1 6 0Z',
  volume: 'M4 9v6h4l5 4V5L8 9H4Zm12-1a6 6 0 0 1 0 8m3-11a10 10 0 0 1 0 14',
  volumeLow: 'M4 9v6h4l5 4V5L8 9H4Zm12-1a6 6 0 0 1 0 8',
  volumeOff: 'M4 9v6h4l5 4V5L8 9H4Zm12 1 5 5m0-5-5 5',
  headphones: 'M3 14v-3a9 9 0 0 1 18 0v3M3 14a2 2 0 0 1 2-2h1a2 2 0 0 1 2 2v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4Zm13 0a2 2 0 0 1 2-2h1a2 2 0 0 1 2 2v4a2 2 0 0 1-2 2h-1a2 2 0 0 1-2-2v-4Z',
  play: 'M7 5v14l12-7L7 5Z',
  pause: 'M8 5v14M16 5v14',
  next: 'M6 5v14l9-7-9-7Zm12 0v14',
  prev: 'M18 5v14l-9-7 9-7ZM6 5v14',
  ban: 'M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18ZM5.6 5.6l12.8 12.8',
  pin: 'M8 3h8l-1 7 3 3v2H6v-2l3-3-1-7ZM12 15v6',
  heart: 'M12 20s-7.5-4.6-9.3-9.4C1.6 7.6 3.6 4.5 6.8 4.5c2.1 0 3.6 1.2 5.2 3 1.6-1.8 3.1-3 5.2-3 3.2 0 5.2 3.1 4.1 6.1C19.5 15.4 12 20 12 20Z',
  star: 'M12 3.5l2.6 5.4 5.9.8-4.3 4.1 1 5.8L12 16.9l-5.2 2.7 1-5.8L3.5 9.7l5.9-.8L12 3.5Z',
  playlist: 'M4 6h12M4 11h12M4 16h7M17 14v6m-3-3h6',
  edit: 'M4 20h4L19 9l-4-4L4 16v4Zm9-13 4 4',
  trash: 'M5 7h14M10 7V4h4v3m-7 0 1 13h8l1-13',
  history: 'M4 12a8 8 0 1 0 2.3-5.7M4 4v5h5M12 8v4l3 2',
  bell: 'M6 16V11a6 6 0 1 1 12 0v5l1.5 2h-15L6 16Zm4 4h4',
  logout: 'M15 4h4v16h-4M10 8l-4 4 4 4M6 12h10',
  link: 'M10 14a4 4 0 0 0 5.7 0l3-3a4 4 0 0 0-5.7-5.7l-1 1M14 10a4 4 0 0 0-5.7 0l-3 3a4 4 0 0 0 5.7 5.7l1-1',
  image: 'M4 5h16v14H4V5Zm0 11 4.5-4.5 4 4L15 13l5 5M15 9.5h.01',
  refresh: 'M20 11a8 8 0 1 0-2.3 5.7M20 4v7h-7',
  alert: 'M12 4 2.5 20h19L12 4Zm0 6v4m0 3h.01',
  help: 'M8.5 9a3.5 3.5 0 1 1 5 3.1c-1 .6-1.5 1.3-1.5 2.4M12 18.5h.01',
  disc: 'M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18Zm0 6.5a2.5 2.5 0 1 0 0 5 2.5 2.5 0 0 0 0-5Z',
  external: 'M14 4h6v6M20 4l-9 9M18 14v6H4V6h6',
  unlink: 'M17 22v-2M11 6l.46-.54a5 5 0 0 1 7.07 7.07l-.53.47M13 18l-.4.53a5.07 5.07 0 0 1-7.13 0 4.97 4.97 0 0 1 0-7.07l.53-.46M20 17h2M2 7h2M7 2v2',
  move: 'M5 12h14m0 0-4-4m4 4-4 4M5 5v14',
  merge: 'M6 4v5a5 5 0 0 0 5 5h7m0 0-3-3m3 3-3 3M6 20v-4',
  user: 'M12 12a4 4 0 1 0 0-8 4 4 0 0 0 0 8Zm-7 8a7 7 0 0 1 14 0',
  install: 'M12 3v12m0 0-4-4m4 4 4-4M4 17v3h16v-3',
  lock: 'M7 11V8a5 5 0 0 1 10 0v3M5 11h14v9H5v-9Z',
  key: 'M15.5 7.5a4 4 0 1 0-5.7 5.7L3 20v1h3v-2h2v-2h2l1.8-1.8a4 4 0 0 0 3.7-7.7Zm-1.5 2h.01',
  eye: 'M2 12s3.6-7 10-7 10 7 10 7-3.6 7-10 7-10-7-10-7Zm10 3a3 3 0 1 0 0-6 3 3 0 0 0 0 6Z',
  eyeOff: 'M3 3l18 18M10.6 10.6a2 2 0 0 0 2.8 2.8M9.9 5.2A10.7 10.7 0 0 1 12 5c6.4 0 10 7 10 7a17.2 17.2 0 0 1-4.2 5.1M6.3 6.3C3.8 8.1 2 12 2 12s3.6 7 10 7c1.8 0 3.4-.5 4.8-1.3',
  clear: 'M4 7h16M7 12h10M10 17h4',
  smile: 'M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18ZM9 10h.01M15 10h.01M8.5 14.5a4 4 0 0 0 7 0',
  copy: 'M8 4H6a2 2 0 0 0-2 2v10m7-8h7a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2h-7a2 2 0 0 1-2-2v-8a2 2 0 0 1 2-2Z',
  paste: 'M9 4h6v3H9V4ZM7 5H5v15h14V5h-2',
  send: 'M4 12 20 4l-5 16-3.5-6.5L4 12Zm7.5 1.5L20 4',
  filter: 'M4 5h16l-6 7.5V19l-4 1.5v-8L4 5Z',
  sliders: 'M4 7h9M17 7h3M4 17h3M11 17h9M15 4.5v5M9 14.5v5',
  mix: 'M12 13c-1.8-2.4-3.5-3.5-5.2-3.5a3.5 3.5 0 1 0 0 7c1.7 0 3.4-1.1 5.2-3.5Zm0 0c1.8 2.4 3.5 3.5 5.2 3.5a3.5 3.5 0 1 0 0-7c-1.7 0-3.4 1.1-5.2 3.5ZM18.5 2.5l.7 1.8 1.8.7-1.8.7-.7 1.8-.7-1.8-1.8-.7 1.8-.7Z',
  tag: 'M3 11.5V5a2 2 0 0 1 2-2h6.5l9 9a1.5 1.5 0 0 1 0 2.1l-6.4 6.4a1.5 1.5 0 0 1-2.1 0l-9-9ZM7.5 7.5h.01',
  share: 'M12 15V3m0 0L8 7m4-4 4 4M8 10H6.5A1.5 1.5 0 0 0 5 11.5v8A1.5 1.5 0 0 0 6.5 21h11a1.5 1.5 0 0 0 1.5-1.5v-8a1.5 1.5 0 0 0-1.5-1.5H16',
  transfer: 'M4 8h13m0 0-4-4m4 4-4 4M20 16H7m0 0 4-4m-4 4 4 4',
  chart: 'M5 20v-8M12 20V4M19 20v-11',
  moveUp: 'M12 20V5m-6 6 6-6 6 6',
  moveTop: 'M5 4h14M12 21V9m-6 6 6-6 6 6',
  undo: 'M9 5 4 10l5 5M4 10h10a6 6 0 0 1 6 6v3',
  grip: 'M5 9h14M5 15h14',
  menu: 'M4 6h16M4 12h16M4 18h16',
  folder: 'M3 7a2 2 0 0 1 2-2h4l2 2.5h8a2 2 0 0 1 2 2V17a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7Z',
  expand: 'M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5',
  shrink: 'M9 4v5H4M15 4v5h5M9 20v-5H4M15 20v-5h5',
  changelog: 'M6 4h12a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2Zm2.5 5h7m-7 3.5h7m-7 3.5h4.5',
  wifiOff: 'M2 2l20 20M8.5 16.5a5 5 0 0 1 7 0M5 12.8a10 10 0 0 1 5.2-2.7M19 12.8a10 10 0 0 0-2.4-1.8M12 20h.01',
  users: 'M9 11a3.5 3.5 0 1 0 0-7 3.5 3.5 0 0 0 0 7Zm-6 9a6 6 0 0 1 12 0M16.5 4.3a3.5 3.5 0 0 1 0 6.4M21 20a5.5 5.5 0 0 0-4-5.3',
  panelLeft: 'M4 5a2 2 0 0 1 2-2h12a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V5Zm5-2v18',
  winMax: 'M5.5 5.5h13v13h-13Z',
  winRestore: 'M5 8.5h10.5V19H5Zm3.5-3.5H19v10.5',
  // a domra, lying aslant: its round body with the sound hole and the bridge, the neck, the head with its pegs —
  // a track without words
  domra: 'M12.08 13.9A5.5 5.5 0 1 1 10.1 11.92M8.96 13.06L10.94 15.04L18.86 7.12M8.96 13.06L16.88 5.14M16.88 5.14L18.86 7.12L21.4 4.58L19.42 2.6ZM20.13 5.85L21.26 6.98M18.15 3.87L17.02 2.74M3.94 17.24L6.76 20.06M7.97 16.03h.01',
} as const;

export type IconName = keyof typeof PATHS;

export function Icon({
  name,
  size = 24,
  className = '',
  stroke = 2,
  filled = false,
}: {
  name: IconName;
  size?: number;
  className?: string;
  stroke?: number;
  /** solid shape (♥ that is on) */
  filled?: boolean;
}) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill={filled ? 'currentColor' : 'none'}
      stroke="currentColor"
      strokeWidth={stroke}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      className={className}
    >
      <path d={PATHS[name]} />
    </svg>
  );
}
