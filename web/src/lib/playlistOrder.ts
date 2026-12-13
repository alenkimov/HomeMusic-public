/** The destination is a gap in the original order, before removing selected rows. */
export function moveRows<T>(
  rows: T[], selected: ReadonlySet<T>, gap: number,
): T[] {
  const before: T[] = [];
  const group: T[] = [];
  const after: T[] = [];
  rows.forEach((row, i) => {
    const picked = selected.has(row);
    (picked ? group : i < gap ? before : after).push(row);
  });
  const result = before.concat(group, after);
  return result.every((row, i) => row === rows[i]) ? rows : result;
}

/** Each selected run swaps with one neighbour. Disjoint selections stay disjoint where possible. */
export function stepRows<T>(rows: T[], selected: ReadonlySet<T>, direction: -1 | 1): T[] {
  const result = rows.slice();
  let changed = false;
  for (let i = direction < 0 ? 1 : rows.length - 2; i >= 0 && i < rows.length; i -= direction) {
    const j = i + direction;
    if (selected.has(result[i]) && !selected.has(result[j])) {
      [result[i], result[j]] = [result[j], result[i]];
      changed = true;
    }
  }
  return changed ? result : rows;
}

export function selectRange<T>(rows: readonly T[], anchor: T | undefined, to: T) {
  const a = anchor === undefined ? -1 : rows.indexOf(anchor);
  const b = rows.indexOf(to);
  return new Set(a < 0 || b < 0 ? [to] : rows.slice(Math.min(a, b), Math.max(a, b) + 1));
}

// Velocity in CSS pixels per millisecond, increasing towards the viewport edge.
export function edgeSpeed(y: number, top: number, bottom: number) {
  const zone = Math.min(64, (bottom - top) / 3);
  if (zone <= 0) return 0;
  const distance = Math.min(y - top, bottom - y);
  const strength = Math.min(1, Math.max(0, 1 - distance / zone));
  return strength ? (y < (top + bottom) / 2 ? -1 : 1) * strength ** 2 : 0;
}

export function recordOrder<T>(history: T[][], cursor: number, next: T[]) {
  if (next === history[cursor]) return { history, cursor };
  const branch = history.slice(Math.max(0, cursor - 29), cursor + 1);
  return { history: [...branch, next], cursor: branch.length };
}
