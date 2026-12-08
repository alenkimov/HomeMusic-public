import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { readFile, resetHandles } from '../lib/deviceFiles';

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
});
