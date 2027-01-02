export type VersionTuple = [number, number, number];

/** Parse a `YYYY.M.N` release version string into a numeric `[year, month, patch]` tuple. */
export function parseVersionTuple(name: string | null | undefined): VersionTuple | null {
  const match = (name ?? '').trim().match(/^v?(\d{4})\.(\d{1,2})\.(\d+)/i);
  if (!match) return null;
  return [Number(match[1]), Number(match[2]), Number(match[3])];
}

export function compareVersionTuples(a: VersionTuple, b: VersionTuple): number {
  if (a[0] !== b[0]) return a[0] - b[0];
  if (a[1] !== b[1]) return a[1] - b[1];
  return a[2] - b[2];
}

/**
 * Compare installed vs latest native app versions.
 * When both version names parse as `YYYY.M.N`, compare their numeric tuples strictly and never
 * fall back to `version_code` (different packagers use incompatible integer strides).
 */
export function isNewerVersion(
  currentName: string | null | undefined,
  currentCode: number | null | undefined,
  latestName: string | null | undefined,
  latestCode: number | null | undefined,
): boolean {
  const curTuple = parseVersionTuple(currentName);
  const latTuple = parseVersionTuple(latestName);
  if (curTuple && latTuple) {
    return compareVersionTuples(latTuple, curTuple) > 0;
  }
  return (latestCode ?? 0) > (currentCode ?? 0);
}
