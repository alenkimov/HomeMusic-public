import { expect, it } from 'vitest';
import { menuGroup, menuLayout } from '../lib/menuLayout';
import type { MenuItemSpec } from '../components/ContextMenu';

const action = (label: string, extra?: Partial<MenuItemSpec>): MenuItemSpec =>
  ({ label, onSelect: () => {}, ...extra });
const copy = action('Copy', { priority: 'title' });
const rename = action('Rename', { priority: 'title', shortcut: 'F2' });
const art = action('Cover', { priority: 'cover' });
const remove = action('Remove', { danger: true, shortcut: 'Del' });
const edit = menuGroup('edit', 'Edit', [rename, 'sep', art, remove]);

it('promotes both title actions exactly once and cleans group separators', () => {
  const { items, commands } = menuLayout([copy, 'sep', edit], 'title');
  expect(items).toEqual([copy, rename, 'sep', { ...edit, children: [art, remove], dot: false }]);
  expect(commands).toEqual([copy, rename, art, remove]);
});

it('keeps keyboard commands in closed groups and preserves destructive flags', () => {
  const { items, commands } = menuLayout([copy, edit], 'cover');
  expect(items).toEqual([art, 'sep', copy, { ...edit, children: [rename, 'sep', remove], dot: false }]);
  expect(commands.find((c) => c.shortcut === 'F2')).toBe(rename);
  expect(commands.find((c) => c.shortcut === 'Del')?.danger).toBe(true);
});

it('drops empty groups and collapses single actions without stray dividers', () => {
  const empty = menuGroup('edit', 'Empty', [false, 'sep', null]);
  const pair = menuGroup('edit', 'Pair', [art, 'sep', false, rename]);
  expect(menuLayout(['sep', empty, 'sep', pair, 'sep'], 'cover').items).toEqual([art, 'sep', rename]);
  expect(menuLayout([empty, 'sep']).items).toEqual([]);
});
