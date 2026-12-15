import { hubFetch } from './reach';

export interface BackgroundPolicyOut {
  mode: 'gentle_24_7' | 'scheduled';
  start_hour: number;
  end_hour: number;
  active_now: boolean;
  timezone: string;
  note?: string | null;
}

export async function getBackgroundPolicy(signal?: AbortSignal): Promise<BackgroundPolicyOut> {
  const r = await hubFetch('/api/system/background-policy', { signal });
  if (!r.ok) throw new Error(`HTTP ${r.status}`);
  return (await r.json()) as BackgroundPolicyOut;
}

export async function saveBackgroundPolicy(body: {
  mode: 'gentle_24_7' | 'scheduled';
  start_hour: number;
  end_hour: number;
}): Promise<BackgroundPolicyOut> {
  const r = await hubFetch('/api/system/background-policy', {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!r.ok) throw new Error(`HTTP ${r.status}`);
  return (await r.json()) as BackgroundPolicyOut;
}
