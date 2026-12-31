import { cloneElement, isValidElement, type ReactElement } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { renderToStaticMarkup } from 'react-dom/server';
import type { ApiTokenCreatedOut, ApiTokenOut } from '../../api/types';

const state = vi.hoisted(() => ({
  tokens: [] as ApiTokenOut[],
  loading: false,
  error: undefined as string | undefined,
  reload: vi.fn(),
  createApiToken: vi.fn(),
  revokeApiToken: vi.fn(),
  copyText: vi.fn(async () => true),
  confirmDialog: vi.fn(async () => true),
  toast: vi.fn(),
  toastError: vi.fn(),
}));

const reactHarness = vi.hoisted(() => ({
  active: false,
  slots: [] as unknown[],
  cursor: 0,
  idCounter: 0,
}));

vi.mock('react', async () => {
  const actual = await vi.importActual<typeof import('react')>('react');
  return {
    ...actual,
    useState: <T,>(initial: T | (() => T)) => {
      if (!reactHarness.active) return actual.useState(initial);
      const idx = reactHarness.cursor++;
      if (!(idx in reactHarness.slots)) {
        reactHarness.slots[idx] = typeof initial === 'function' ? (initial as () => T)() : initial;
      }
      const setter = (next: T | ((prev: T) => T)) => {
        const prev = reactHarness.slots[idx] as T;
        reactHarness.slots[idx] = typeof next === 'function' ? (next as (p: T) => T)(prev) : next;
      };
      return [reactHarness.slots[idx] as T, setter] as const;
    },
    useId: () => {
      if (!reactHarness.active) return actual.useId();
      const idx = reactHarness.cursor++;
      if (!(idx in reactHarness.slots)) reactHarness.slots[idx] = `:r${++reactHarness.idCounter}:`;
      return reactHarness.slots[idx] as string;
    },
    useEffect: () => {},
  };
});

vi.mock('../../api/client', () => ({
  api: {
    apiTokens: vi.fn(),
    createApiToken: state.createApiToken,
    revokeApiToken: state.revokeApiToken,
  },
  errorMessage: (err: unknown) => (err instanceof Error ? err.message : String(err)),
}));

vi.mock('../../lib/query', () => ({
  useHubQuery: () => ({
    data: state.tokens,
    loading: state.loading,
    error: state.error,
    reload: state.reload,
    setData: vi.fn(),
  }),
}));

vi.mock('../../lib/share', () => ({
  copyText: state.copyText,
}));

vi.mock('../../lib/ui', () => ({
  confirmDialog: state.confirmDialog,
  toast: state.toast,
  toastError: state.toastError,
}));

import { ApiTokensCard, formatTokenDate } from '../ApiTokensCard';

type TreeNode = ReactElement | string | number | boolean | null | undefined | TreeNode[];

function expandNode(node: TreeNode): TreeNode {
  if (node == null || typeof node === 'boolean' || typeof node === 'string' || typeof node === 'number') {
    return node;
  }
  if (Array.isArray(node)) {
    return node.map(expandNode);
  }
  if (typeof node.type === 'function') {
    const fn = node.type as (props: Record<string, unknown>) => TreeNode;
    return expandNode(fn(node.props as Record<string, unknown>));
  }
  const props = node.props as { children?: TreeNode };
  if (props.children !== undefined) {
    return cloneElement(node, undefined, expandNode(props.children));
  }
  return node;
}

function renderWithHarness(renderFn: () => TreeNode): TreeNode {
  reactHarness.active = true;
  reactHarness.cursor = 0;
  try {
    return expandNode(renderFn());
  } finally {
    reactHarness.active = false;
  }
}

function findElements(node: TreeNode, match: (el: ReactElement) => boolean): ReactElement[] {
  const out: ReactElement[] = [];
  const visit = (cur: TreeNode) => {
    if (cur == null || typeof cur === 'boolean' || typeof cur === 'string' || typeof cur === 'number') return;
    if (Array.isArray(cur)) {
      for (const child of cur) visit(child);
      return;
    }
    if (isValidElement(cur)) {
      if (match(cur)) out.push(cur);
      const props = cur.props as { children?: TreeNode };
      if (props.children !== undefined) visit(props.children);
    }
  };
  visit(node);
  return out;
}

const SAMPLE_TOKEN: ApiTokenOut = {
  id: 7,
  name: 'Telegram-бот',
  token_prefix: 'hm_pat_a1b2c3',
  scopes: ['ext:audio'],
  created_at: '2026-12-01T10:00:00Z',
  last_used_at: null,
  expires_at: null,
};

beforeEach(() => {
  reactHarness.slots = [];
  reactHarness.cursor = 0;
  reactHarness.idCounter = 0;
  state.tokens = [];
  state.loading = false;
  state.error = undefined;
  state.reload.mockReset();
  state.createApiToken.mockReset();
  state.revokeApiToken.mockReset();
  state.copyText.mockReset();
  state.copyText.mockResolvedValue(true);
  state.confirmDialog.mockReset();
  state.confirmDialog.mockResolvedValue(true);
  state.toast.mockReset();
  state.toastError.mockReset();
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('ApiTokensCard', () => {
  it('renders collapsed empty state with Russian heading and on-demand trigger', () => {
    const html = renderToStaticMarkup(<ApiTokensCard />);
    expect(html).toContain('Ключи доступа для приложений и ботов');
    expect(html).toContain('Выпустить ключ');
    expect(html).not.toContain('token_name');
    expect(formatTokenDate(null)).toBe('не использовался');
    expect(formatTokenDate('invalid')).toBe('—');
  });

  it('lists active keys with prefix and handles confirmed revoke', async () => {
    state.tokens = [SAMPLE_TOKEN];
    state.revokeApiToken.mockResolvedValue({ ok: true });

    const html = renderToStaticMarkup(<ApiTokensCard />);
    expect(html).toContain('Telegram-бот');
    expect(html).toContain('hm_pat_a1b2c3…');
    expect(html).toContain('не использовался');
    expect(html).toContain('Отозвать');

    const tree = renderWithHarness(() => <ApiTokensCard />);
    const revokeBtn = findElements(
      tree,
      (el) => el.type === 'button' && JSON.stringify(el.props).includes('Отозвать'),
    )[0];
    expect(revokeBtn).toBeDefined();
    (revokeBtn.props as { onClick: () => void }).onClick();
    await new Promise((resolve) => setTimeout(resolve, 0));

    expect(state.confirmDialog).toHaveBeenCalledTimes(1);
    expect(state.revokeApiToken).toHaveBeenCalledWith(7);
    expect(state.reload).toHaveBeenCalledTimes(1);
    expect(state.toast).toHaveBeenCalledWith('Ключ отозван', 'success');
  });

  it('creates a key, shows one-time reveal banner with select-all, and copies token', async () => {
    const created: ApiTokenCreatedOut = {
      ...SAMPLE_TOKEN,
      id: 8,
      token: 'hm_pat_secret_once_value',
    };
    state.createApiToken.mockResolvedValue(created);

    let tree = renderWithHarness(() => <ApiTokensCard />);
    expect(findElements(tree, (el) => el.type === 'input')).toHaveLength(0);
    const openFormBtn = findElements(
      tree,
      (el) => el.type === 'button' && JSON.stringify(el.props).includes('Выпустить ключ'),
    )[0];
    expect(openFormBtn).toBeDefined();
    (openFormBtn.props as { onClick: () => void }).onClick();

    tree = renderWithHarness(() => <ApiTokensCard />);
    expect(JSON.stringify(tree)).toContain('Активных ключей пока нет.');
    const input = findElements(tree, (el) => el.type === 'input')[0];
    expect(input).toBeDefined();
    (input.props as { onChange: (e: { target: { value: string } }) => void }).onChange({
      target: { value: '  Домашний бот  ' },
    });

    tree = renderWithHarness(() => <ApiTokensCard />);
    const form = findElements(tree, (el) => el.type === 'form')[0];
    await (form.props as { onSubmit: (e: { preventDefault: () => void }) => Promise<void> }).onSubmit({
      preventDefault: () => {},
    });

    expect(state.createApiToken).toHaveBeenCalledWith({
      name: 'Домашний бот',
      scopes: ['ext:audio'],
    });
    expect(state.reload).toHaveBeenCalledTimes(1);

    tree = renderWithHarness(() => <ApiTokensCard />);
    const copyBtn = findElements(
      tree,
      (el) => el.type === 'button' && JSON.stringify(el.props).includes('Скопировать ключ'),
    )[0];
    expect(copyBtn).toBeDefined();
    const banner = findElements(
      tree,
      (el) => el.type === 'div' && String((el.props as { className?: string }).className).includes('select-all'),
    )[0];
    expect(banner).toBeDefined();
    expect((banner.props as { children: string }).children).toBe('hm_pat_secret_once_value');

    await (copyBtn.props as { onClick: () => Promise<void> }).onClick();
    expect(state.copyText).toHaveBeenCalledWith('hm_pat_secret_once_value');
    expect(state.toast).toHaveBeenCalledWith('Ключ скопирован', 'success');
  });

  it('allows opting into ext:social scope and displays badge on social tokens', async () => {
    const socialToken: ApiTokenCreatedOut = {
      ...SAMPLE_TOKEN,
      id: 9,
      name: 'Рин — общий чат',
      scopes: ['ext:audio', 'ext:social'],
      token: 'hm_pat_social_secret_value',
    };
    state.tokens = [
      {
        ...SAMPLE_TOKEN,
        id: 10,
        name: 'Бот чата',
        scopes: ['ext:audio', 'ext:social'],
      },
    ];
    state.createApiToken.mockResolvedValue(socialToken);

    const html = renderToStaticMarkup(<ApiTokensCard />);
    expect(html).toContain('Вкусы чата');

    let tree = renderWithHarness(() => <ApiTokensCard />);
    const input = findElements(tree, (el) => el.type === 'input')[0];
    (input.props as { onChange: (e: { target: { value: string } }) => void }).onChange({
      target: { value: 'Рин — общий чат' },
    });

    const checkbox = findElements(
      tree,
      (el) => el.type === 'button' && (el.props as { role?: string }).role === 'checkbox',
    )[0];
    expect(checkbox).toBeDefined();
    (checkbox.props as { onClick: () => void }).onClick();

    tree = renderWithHarness(() => <ApiTokensCard />);
    const form = findElements(tree, (el) => el.type === 'form')[0];
    await (form.props as { onSubmit: (e: { preventDefault: () => void }) => Promise<void> }).onSubmit({
      preventDefault: () => {},
    });

    expect(state.createApiToken).toHaveBeenCalledWith({
      name: 'Рин — общий чат',
      scopes: ['ext:audio', 'ext:social'],
    });
  });
});
