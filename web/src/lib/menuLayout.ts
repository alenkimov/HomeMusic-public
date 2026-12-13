import type { MenuAt, MenuEntry, MenuItemSpec } from '../components/ContextMenu';
import type { IconName } from '../components/Icon';

export function menuGroup(icon: IconName, label: string, entries: MenuEntry[]): MenuItemSpec {
  return { icon, label, children: lines(entries), onSelect: () => {} };
}

/** The groups as they are drawn: no line at the ends or twice in a row. */
function lines(entries: readonly MenuEntry[]): (MenuItemSpec | 'sep')[] {
  const out: (MenuItemSpec | 'sep')[] = [];
  for (const e of entries) {
    if (!e) continue;
    if (e === 'sep' && (!out.length || out[out.length - 1] === 'sep')) continue;
    out.push(e);
  }
  while (out[out.length - 1] === 'sep') out.pop();
  return out;
}

// Keep each action in exactly one place, even when promoted out of a group.
export function menuLayout(entries: readonly MenuEntry[], focus?: MenuAt['focus']) {
  const first: MenuItemSpec[] = [];
  const rest: MenuEntry[] = [];
  const commands: MenuItemSpec[] = [];
  function keep(item: MenuItemSpec | 'sep') {
    if (item === 'sep') return true;
    commands.push(item);
    if (!focus || item.priority !== focus) return true;
    first.push(item);
    return false;
  }
  for (const item of lines(entries)) {
    if (item === 'sep' || !item.children) {
      if (keep(item)) rest.push(item);
      continue;
    }
    const children = lines(item.children.filter(keep));
    if (children.length === 1) rest.push(children[0]);
    else if (children.length) rest.push({
      ...item, children, dot: children.some((c) => c !== 'sep' && c.dot),
    });
  }
  return { items: lines([...first, 'sep', ...rest]), commands };
}
