import { describe, expect, it } from 'vitest';
import {
  BUILTIN_PRESETS,
  activeEqLabel,
  deleteCustomEqPreset,
  getEqualizerState,
  resetEqFlat,
  saveCustomEqPreset,
  selectEqPreset,
  setEqBand,
  setEqEnabled,
  setPerOutputEq,
} from '../lib/equalizer';

describe('10-band graphic equalizer store', () => {
  it('applies built-in presets, custom band edits, and custom saved presets', () => {
    resetEqFlat();
    setEqEnabled(false);
    expect(activeEqLabel()).toBe('Выкл');

    selectEqPreset('bass');
    let s = getEqualizerState();
    expect(s.enabled).toBe(true);
    expect(s.presetId).toBe('bass');
    expect(s.gains[0]).toBe(BUILTIN_PRESETS[1].gains[0]);
    expect(activeEqLabel(s)).toBe('Бас');

    // Editing a band switches to custom profile and clamps to ±12 dB
    setEqBand(0, 20);
    s = getEqualizerState();
    expect(s.gains[0]).toBe(12);
    expect(s.presetId).toBeNull();
    expect(activeEqLabel(s)).toBe('Свой');

    const saved = saveCustomEqPreset('Наушники');
    expect(saved).not.toBeNull();
    s = getEqualizerState();
    expect(activeEqLabel(s)).toBe('Наушники');
    expect(s.presets.some((p) => p.id === saved!.id)).toBe(true);

    deleteCustomEqPreset(saved!.id);
    s = getEqualizerState();
    expect(s.presets.some((p) => p.id === saved!.id)).toBe(false);
    expect(s.presetId).toBeNull();

    setPerOutputEq(true);
    expect(getEqualizerState().perOutput).toBe(true);
    setPerOutputEq(false);
    expect(getEqualizerState().perOutput).toBe(false);
  });
});
