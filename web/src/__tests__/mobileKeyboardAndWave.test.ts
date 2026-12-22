import { describe, expect, it, vi } from 'vitest';
import { audioBlobId, isAudioBlobPinned, pinAudioBlob } from '../lib/audioBlobs';
import { isTextEntryElement } from '../lib/mobileSearch';

describe('audioBlob pinning', () => {
  it('reports whether the given OPFS audio blob is pinned', () => {
    pinAudioBlob(null);
    expect(isAudioBlobPinned('wave', '1:dz:42')).toBe(false);
    pinAudioBlob(audioBlobId('wave', '1:dz:42'));
    expect(isAudioBlobPinned('wave', '1:dz:42')).toBe(true);
    expect(isAudioBlobPinned('wave', '1:dz:99')).toBe(false);
    pinAudioBlob(null);
  });
});

describe('mobile keyboard text-entry detection', () => {
  it('recognizes editable text inputs and ignores non-text controls', () => {
    class FakeElement extends EventTarget {}
    class FakeInput extends FakeElement {
      type: string;
      readOnly = false;
      disabled = false;
      constructor(type: string) {
        super();
        this.type = type;
      }
    }
    class FakeTextArea extends FakeElement {
      readOnly = false;
      disabled = false;
    }
    class FakeHtmlElement extends FakeElement {
      isContentEditable = false;
    }
    vi.stubGlobal('Element', FakeElement);
    vi.stubGlobal('HTMLInputElement', FakeInput);
    vi.stubGlobal('HTMLTextAreaElement', FakeTextArea);
    vi.stubGlobal('HTMLElement', FakeHtmlElement);
    try {
      expect(isTextEntryElement(new FakeInput('search'))).toBe(true);
      expect(isTextEntryElement(new FakeInput('text'))).toBe(true);
      expect(isTextEntryElement(new FakeInput('checkbox'))).toBe(false);
      expect(isTextEntryElement(new FakeTextArea())).toBe(true);
      const ro = new FakeInput('search');
      ro.readOnly = true;
      expect(isTextEntryElement(ro)).toBe(false);
      const ed = new FakeHtmlElement();
      ed.isContentEditable = true;
      expect(isTextEntryElement(ed)).toBe(true);
      expect(isTextEntryElement(null)).toBe(false);
    } finally {
      vi.unstubAllGlobals();
    }
  });
});
