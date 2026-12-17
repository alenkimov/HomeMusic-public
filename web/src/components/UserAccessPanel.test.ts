import { describe, expect, it } from 'vitest';
import { parseFloatQuota, parseIntQuota } from './UserAccessPanel';

describe('quota override parsing', () => {
  it('parses integer quotas and rejects decimals or negatives', () => {
    expect(parseIntQuota('', 500_000)).toEqual({ ok: true, value: null });
    expect(parseIntQuota('   ', 500_000)).toEqual({ ok: true, value: null });
    expect(parseIntQuota('0', 500_000)).toEqual({ ok: true, value: 0 });
    expect(parseIntQuota('15000', 500_000)).toEqual({ ok: true, value: 15000 });
    expect(parseIntQuota('1.5', 500_000)).toEqual({ ok: false });
    expect(parseIntQuota('-10', 500_000)).toEqual({ ok: false });
    expect(parseIntQuota('600000', 500_000)).toEqual({ ok: false });
    expect(parseIntQuota('abc', 500_000)).toEqual({ ok: false });
  });

  it('preserves fractional GB values without flooring 0.5 to 0 (unlimited)', () => {
    expect(parseFloatQuota('', 5000)).toEqual({ ok: true, value: null });
    expect(parseFloatQuota('0', 5000)).toEqual({ ok: true, value: 0 });
    expect(parseFloatQuota('0.5', 5000)).toEqual({ ok: true, value: 0.5 });
    expect(parseFloatQuota('1,5', 5000)).toEqual({ ok: true, value: 1.5 });
    expect(parseFloatQuota('12.345', 5000)).toEqual({ ok: true, value: 12.35 });
    expect(parseFloatQuota('-1', 5000)).toEqual({ ok: false });
    expect(parseFloatQuota('5001', 5000)).toEqual({ ok: false });
    expect(parseFloatQuota('1.2.3', 5000)).toEqual({ ok: false });
  });
});
