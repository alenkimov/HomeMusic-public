import { openDB, type DBSchema, type IDBPDatabase, type OpenDBCallbacks } from 'idb';

/** Reusable cached IndexedDB wrapper backed by `idb`.
 *
 * Keeps a single open connection per database (avoiding thousands of `indexedDB.open` + `close` cycles on iOS
 * during bulk offline downloads) and automatically drops + reopens the connection once if WebKit terminates
 * or closes it (`InvalidStateError`, `UnknownError`, `AbortError`, or `terminated`). */

export interface CachedDb<TDb> {
  open(): Promise<TDb>;
  run<T>(fn: (db: TDb) => Promise<T>): Promise<T>;
  reset(): void;
}

export type DbOpener<S extends DBSchema, TDb> = (
  name: string,
  version: number,
  callbacks: OpenDBCallbacks<S>,
) => Promise<TDb>;

const RECOVERABLE_IDB_ERRORS = new Set(['InvalidStateError', 'UnknownError', 'AbortError', 'TransactionInactiveError']);

function isRecoverableIdbError(e: unknown): boolean {
  return e instanceof DOMException && RECOVERABLE_IDB_ERRORS.has(e.name);
}

export function createCachedDb<S extends DBSchema = DBSchema, TDb = IDBPDatabase<S>>(
  name: string,
  version: number,
  upgrade: (db: IDBPDatabase<S>) => void,
  opener?: DbOpener<S, TDb>,
): CachedDb<TDb> {
  let pending: Promise<TDb> | null = null;

  const reset = () => {
    pending = null;
  };

  const open = (): Promise<TDb> => {
    if (!pending) {
      const callbacks: OpenDBCallbacks<S> = {
        upgrade(db) {
          upgrade(db);
        },
        blocking(_cur, _blocked, event) {
          (event.target as IDBDatabase | null)?.close();
          reset();
        },
        terminated() {
          reset();
        },
      };
      const opened: Promise<TDb> = opener
        ? opener(name, version, callbacks)
        : (openDB<S>(name, version, callbacks) as Promise<TDb>);
      pending = opened.catch((e: unknown) => {
        reset();
        throw e;
      });
    }
    return pending;
  };

  const run = async <T>(fn: (db: TDb) => Promise<T>): Promise<T> => {
    try {
      return await fn(await open());
    } catch (e) {
      if (!isRecoverableIdbError(e)) throw e;
      reset();
      return await fn(await open());
    }
  };

  return { open, run, reset };
}
