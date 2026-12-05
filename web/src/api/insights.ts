// Admin insights (hub/API.md «Admin insights»): read-only, admin only. Times are naive UTC.
import { request, withQuery } from './client';
import type { Answer, Schemas } from './types';

export type TasteModel = Schemas['InsightsTasteOut']['model'];
export type OverviewRow = Schemas['InsightsOverviewRow'];
export type ListeningOut = Schemas['InsightsListeningOut'];
export type GeneratorStats = Schemas['InsightsGeneratorStats'];
export type TasteOut = Schemas['InsightsTasteOut'];
export type TasteTrackRow = Schemas['InsightsTasteTrackRow'];
export type Contribution = Schemas['InsightsContribution'];
export type TasteTrackOut = Schemas['InsightsTasteTrackOut'];
export type MapOut = Schemas['InsightsMapOut'];
export type MapPoint = Schemas['InsightsMapPoint'];
export type MapLayer = MapPoint['layers'][number];
export type MatrixOut = Schemas['InsightsMatrixOut'];
export type MixItem = Schemas['InsightsMixItem'];
export type MixOut = Schemas['InsightsMixOut'];
export type WaveRow = Schemas['InsightsWaveRow'];
export type WaveOut = Schemas['InsightsWaveOut'];

interface Range {
  from?: string;
  to?: string;
}

const get = <T,>(path: string, signal?: AbortSignal) => request<T>('GET', path, { signal });

export const insightsApi = {
  overview: (r: Range, signal?: AbortSignal) => get<Answer<'/api/admin/insights/overview', 'get'>>(withQuery('/api/admin/insights/overview', { ...r }), signal),
  listening: (id: number, r: Range, signal?: AbortSignal) =>
    get<ListeningOut>(withQuery(`/api/admin/users/${id}/listening`, { ...r }), signal),
  taste: (id: number, model: TasteModel | undefined, signal?: AbortSignal) =>
    get<TasteOut>(withQuery(`/api/admin/users/${id}/taste`, { model }), signal),
  tracks: (id: number, q: { model?: TasteModel; filter?: string; q?: string; sort?: string; limit?: number; offset?: number }, signal?: AbortSignal) =>
    get<Answer<'/api/admin/users/{user_id}/taste/tracks', 'get'>>(withQuery(`/api/admin/users/${id}/taste/tracks`, q), signal),
  track: (id: number, key: string, model: TasteModel | undefined, signal?: AbortSignal) =>
    get<TasteTrackOut>(withQuery(`/api/admin/users/${id}/taste/track`, { key, model }), signal),
  map: (id: number, q: { model?: TasteModel; basis?: string; mix?: string; wave?: string }, signal?: AbortSignal) =>
    get<MapOut>(withQuery(`/api/admin/users/${id}/taste/map`, q), signal),
  matrix: (q: { by?: string; filter?: string; q?: string; sort?: string; limit?: number; offset?: number; model?: TasteModel }, signal?: AbortSignal) =>
    get<MatrixOut>(withQuery('/api/admin/taste/matrix', q), signal),
  mixes: (id: number, signal?: AbortSignal) => get<Answer<'/api/admin/users/{user_id}/mixes', 'get'>>(withQuery(`/api/admin/users/${id}/mixes`, { limit: 30 }), signal),
  mix: (id: number, signal?: AbortSignal) => get<MixOut>(`/api/admin/mixes/${id}`, signal),
  waves: (id: number, q: Range & { origin?: string; seed_kind?: string; limit?: number; offset?: number }, signal?: AbortSignal) =>
    get<Answer<'/api/admin/users/{user_id}/waves', 'get'>>(withQuery(`/api/admin/users/${id}/waves`, { ...q }), signal),
  wave: (sid: string, signal?: AbortSignal) => get<WaveOut>(`/api/admin/waves/${encodeURIComponent(sid)}`, signal),
};
