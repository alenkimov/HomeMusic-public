import { describe, expect, it } from 'vitest';
import { chatInitials } from '../components/ShareSheet';

describe('ChatTile initials fallback', () => {
  it('strips parentheses, punctuation, and @handles before taking initials', () => {
    expect(chatInitials('Даниил (alenkimov)')).toBe('ДA');
    expect(chatInitials('Даниил (Аленкимов)')).toBe('ДА');
    expect(chatInitials('Даниил (@alenkimov)')).toBe('Д');
    expect(chatInitials('(Test) User!')).toBe('TU');
    expect(chatInitials('@@@')).toBe('?');
    expect(chatInitials('Даниил (alenkimov)')).not.toContain('(');
  });
});
