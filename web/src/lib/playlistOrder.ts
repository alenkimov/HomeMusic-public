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
