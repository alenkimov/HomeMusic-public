import type { DBSchema } from 'idb';
import { createCachedDb } from './idb';

// Reads what the service worker stored on POST /share-target (see public/sw.js — same DB layout).
interface SharedPayload {
  files: File[];
  title: string;
  text: string;
  url: string;
  ts: number;
}

interface ShareSchema extends DBSchema {
  shares: { key: string; value: SharedPayload };
}

const KEY = 'pending';

const shareDb = createCachedDb<ShareSchema>('homemusic-share', 1, (db) => {
  db.createObjectStore('shares');
});

export async function readShare(): Promise<SharedPayload | null> {
  const v = await shareDb.run((db) => db.get('shares', KEY));
  return v ?? null;
}

export async function clearShare(): Promise<void> {
  await shareDb.run((db) => db.delete('shares', KEY));
}
