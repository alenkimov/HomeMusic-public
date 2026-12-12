/** The destination is a gap in the original order, before removing selected rows. */
export function moveTracks<T extends { library_track_id?: number | null }>(
  rows: T[], selected: ReadonlySet<number>, gap: number,
): T[] {
  const before: T[] = [];
  const group: T[] = [];
  const after: T[] = [];
  rows.forEach((row, i) => {
    const picked = row.library_track_id != null && selected.has(row.library_track_id);
    (picked ? group : i < gap ? before : after).push(row);
  });
  const result = before.concat(group, after);
  return result.every((row, i) => row === rows[i]) ? rows : result;
}
