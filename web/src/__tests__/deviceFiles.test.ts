import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  _keptImagesVersion,
  clearKeptImages,
  ensureKeptImage,
  holdImage,
  readFile,
  registerCoverAlias,
  resetHandles,
} from '../lib/deviceFiles';

describe('deviceFiles OPFS handle recovery', () => {
  const originalStorage = navigator.storage;

  beforeEach(() => {
    resetHandles();
  });

  afterEach(() => {
    resetHandles();
    Object.defineProperty(navigator, 'storage', { value: originalStorage, configurable: true });
    vi.restoreAllMocks();
  });

  it('resets cached OPFS handles and retries once after UnknownError Connection is lost', async () => {
    const fakeFile = new File(['abc'], 'track.mp3', { type: 'audio/mpeg' });
    let rootCalls = 0;
    let firstRead = true;

    const getDirectory = vi.fn(async () => {
      rootCalls += 1;
      const attempt = rootCalls;
      return {
        getDirectoryHandle: async () => ({
          getFileHandle: async () => ({
            getFile: async () => {
              if (attempt === 1 && firstRead) {
                firstRead = false;
                throw new DOMException('Connection is lost', 'UnknownError');
              }
              return fakeFile;
            },
          }),
        }),
      };
    });

    Object.defineProperty(navigator, 'storage', { value: { getDirectory }, configurable: true });

    const file = await readFile('audio', 'lib:42');
    expect(file).toBe(fakeFile);
    expect(getDirectory).toHaveBeenCalledTimes(2);
  });

  it('returns null without resetting handles on NotFoundError', async () => {
    const getDirectory = vi.fn(async () => ({
      getDirectoryHandle: async () => ({
        getFileHandle: async () => {
          throw new DOMException('Missing', 'NotFoundError');
        },
      }),
    }));

    Object.defineProperty(navigator, 'storage', { value: { getDirectory }, configurable: true });

    expect(await readFile('audio', 'lib:missing')).toBeNull();
    expect(await readFile('audio', 'lib:still-missing')).toBeNull();
    expect(getDirectory).toHaveBeenCalledTimes(1);
  });

  it('does not loop notifying subscribers when ensureKeptImage resolves an aliased cover already in standIns', () => {
    vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:cover/small');
    vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {});
    Object.defineProperty(navigator, 'storage', { value: { getDirectory: vi.fn() }, configurable: true });
    vi.stubGlobal('Worker', class {});
    clearKeptImages();

    const small = '/api/library/albums/1/cover?v=1&size=300';
    const large = '/api/library/albums/1/cover?v=1';
    holdImage(small, new Blob(['img'], { type: 'image/jpeg' }));
    registerCoverAlias(large, small);

    const before = _keptImagesVersion();
    ensureKeptImage(large);
    const afterFirst = _keptImagesVersion();
    expect(afterFirst).toBe(before + 1);

    // Calling again (e.g. re-render in Player while online) must be a no-op, never causing React error #185.
    ensureKeptImage(large);
    ensureKeptImage(large);
    expect(_keptImagesVersion()).toBe(afterFirst);

    clearKeptImages();
    vi.unstubAllGlobals();
  });
});
