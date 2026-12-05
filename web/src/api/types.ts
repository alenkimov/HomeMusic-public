// Mirrors hub/app/api/schemas.py, hub/app/catalog/models.py and hub/app/providers/base.py.
// Dates arrive as ISO strings ("YYYY-MM-DD" for date, ISO 8601 for datetime).

import type { components } from './schema.gen';

type Schemas = components['schemas'];

export type ISODate = string;
export type ISODateTime = string;

// --- auth ---------------------------------------------------------------------------------

export type LoginIn = Schemas['LoginIn'];

export type MeOut = Schemas['MeOut'];

export type RegisterIn = Schemas['RegisterIn'];

export type AuthOptionsOut = Schemas['AuthOptionsOut'];

export type EmailCodeOut = Schemas['EmailCodeOut'];

export type EmailRegisterIn = Schemas['EmailRegisterIn'];

// --- admin ---------------------------------------------------------------------------------

export type InviteIn = Schemas['InviteIn'];

export type InviteOut = Schemas['InviteOut'];

export type AdminUserOut = Schemas['AdminUserOut'];

export type AdminUsersOut = Schemas['AdminUsersOut'];

export type AdminUserDetailOut = Schemas['AdminUserDetailOut'];

export interface OkOut {
  ok: boolean;
}

// --- providers ------------------------------------------------------------------------------

export type Candidate = Schemas['Candidate-Output'];

// --- catalog ----------------------------------------------------------------------------------

/** `nd`: a library-only song; `file`: an exact search file used as a wave seed. */
export type CatalogSource = Schemas['TrackOut']['source'];
export type OwnedStatus = 'full' | 'partial' | 'none';

export type CatalogCorrection = Schemas['CatalogCorrectionOut'];

export type ReleaseDate = Schemas['ReleaseDate'];

export type CatalogArtist = Schemas['CatalogArtist'];

export interface TrackAudience {
  spotify_plays?: number | null;
}

export interface TrackAudienceRequest {
  ref: string;
  nd_song_id?: string | null;
  library_track_id?: number | null;
  spotify_id?: string | null;
  artist: string;
  title: string;
}

/** The file a track plays from: where it came from (a provider; `upload`), what it is (mp3, flac, opus…), its bitrate,
 * and what it sounds like when that is less than it says. */
export type FileOut = Schemas['FileOut'];

/** A file of a track in the library: the main one plays, the others are kept beside it. */
export type TrackFileOut = Schemas['TrackFileOut'];

/** A line of the journal of a track's files. */
export type FileEventOut = Schemas['FileEventOut'];

/** A track's files (`/file/<track>`): the main one first, and their journal, the latest first. */
export type TrackFilesOut = Schemas['TrackFilesOut'];

/** How a file came: the journal of the download that brought it. */
export type DownloadStepsOut = Schemas['DownloadStepsOut'];

export type TrackOut = Schemas['TrackOut'];

export type AlbumOut = Schemas['AlbumOut'];

export type AlbumEditionOut = Schemas['AlbumEditionOut'];

export interface AlbumEditionTrack {
  title: string;
  duration_s?: number | null;
  disc_no?: number | null;
  track_no?: number | null;
  additional: boolean;
}

export type ArtistPageOut = Schemas['ArtistPageOut'];

/** A place an artist is known in, as that place shows them: a record of a catalog. */
export type ArtistSourceOut = Schemas['ArtistSourceOut'];

/** A release the catalog files under an artist that is a namesake's — said so by someone here, for everyone. */
export type NamesakeOut = Schemas['NamesakeOut'];

// --- library ----------------------------------------------------------------------------------

export type ReleaseType = 'album' | 'single' | 'ep' | 'compilation';

export type LibTrackOut = Schemas['LibTrackOut'];

export type LibAlbumOut = Schemas['LibAlbumOut'];

export type AlbumCreateIn = Schemas['AlbumCreateIn'];

export type AlbumMergeIn = Schemas['AlbumMergeIn'];

export type TrackPatchIn = Schemas['TrackPatchIn'];

/** GET /api/starred: own typed decisions plus Navidrome/import snapshot fallbacks. */
export type StarredOut = Schemas['StarredOut'];

export type FavoriteType = 'track' | 'album' | 'artist';

export type FavoriteTarget = Schemas['FavoriteTarget'];

export type FavoriteSubject = Schemas['FavoriteSubjectOut'];

export interface StarOut extends OkOut {
  event_ids?: string[];
}

export type StarIn = Schemas['StarIn'];

// --- search -----------------------------------------------------------------------------------

/** A line of «Недавнее» of the search: a result that was opened, or a query asked for with Enter. */
export interface SearchRecent {
  /** what the line is known by (to take it out) */
  key: string;
  kind: 'query' | 'track' | 'album' | 'artist';
  /** the query itself, or the name of what was opened */
  title: string;
  /** whose it is: the artist of a track or an album */
  subtitle?: string | null;
  ref?: string | null;
  cover_url?: string | null;
  /** the page a tap opens; none: the title is searched for */
  link?: string | null;
}

export type SearchHistoryOut = Schemas['SearchHistoryOut'];

export type SearchTrackOut = Schemas['SearchTrackOut'];

export type SearchOut = Schemas['SearchOut'];

export type SearchScope = 'catalog' | 'sources' | 'reuploads';
export type SourceStatus = {
  service: string;
  state: 'searching' | 'ready' | 'empty' | 'error';
};
export type LiveSearchResult = SearchOut | ProviderSearchOut;
export type SearchSnapshot = { sources: SourceStatus[]; data?: LiveSearchResult };
export type ProgressEvent<T> =
  | { type: 'sources'; data: SourceStatus[] }
  | { type: 'source'; data: SourceStatus }
  | { type: 'partial'; data: T }
  | { type: 'done'; data: T }
  | { type: 'error'; data: string };

export type CatalogPlaylist = Schemas['CatalogPlaylist'];

export type CatalogPlaylistOut = Schemas['CatalogPlaylistOut'];

export type SearchTracksOut = Schemas['SearchTracksOut'];

export type ProviderSearchOut = Schemas['ProviderSearchOut'];

// --- downloads --------------------------------------------------------------------------------

export type DownloadStatus =
  | 'queued'
  | 'searching'
  | 'downloading'
  | 'tagging'
  | 'importing'
  | 'done'
  | 'failed'
  | 'needs_review'
  | 'cancelled';

export type DownloadTrackIn = Schemas['DownloadTrackIn'];

export type DownloadIn = Schemas['DownloadIn'];

/** GET /api/listen: what plays for a catalog track before it is downloaded. */
export type ListenOut = Schemas['ListenOut'];

export type DownloadBatchOut = Schemas['DownloadBatchOut'];

/** A line of a download's journal: what happened, and the file it is about. */
export type DownloadStep = Schemas['DownloadStepOut'];

export type DownloadItemOut = Schemas['DownloadItemOut'];

export type RetryIn = Schemas['RetryIn'];

export interface ClearOut {
  removed: number;
}

// --- uploads ----------------------------------------------------------------------------------

/** A picture's size and kind: of one inside a file (`CoverInfoOut`, with the mark of its bytes) or of one the browser
 * measured itself. */
export interface CoverInfo {
  hash?: string;
  w?: number | null;
  h?: number | null;
  format?: string | null;
  size?: number;
}

export interface CoverOption {
  key: string;
  title: string;
  artist: string;
  source: string;
  track_id?: number | null;
}

export type CoverSearchOut = Schemas['CoverSearchOut'];

export type UploadTags = Schemas['UploadTagsOut'];

export type UploadOut = Schemas['UploadOut'];

/** The library's track an uploaded file is of already. */
export type UploadTwin = Schemas['UploadTwin'];

/** A file to bring into the library. `catalog`: as the song of the catalog it was told to be (`UploadOut.match`) —
 * the fields below are not read then. Else by them: `album` empty (or the track's own name) makes a single. */
export type UploadTrackIn = Schemas['UploadTrackIn'];

/** An album the files of a request go into, as it was chosen among what its files and the catalog say.
 * `release_of`: an upload whose catalog record stands on this release; the cover — the catalog's picture of an
 * upload's record, or the picture inside an uploaded file. */
export type UploadAlbumIn = Schemas['UploadAlbumIn'];

/** The song of the catalog an uploaded file was told to be: `found` — it is that song; `doubt` — a record is like
 * the file but not surely it (`why`), used only when the listener says so; `none` — the catalog has nothing like it. */
export type UploadMatch = Schemas['UploadMatch'];

/** Albums that are one album in pieces («Объединение альбомов»): `target_id` — the one the rest are joined into by
 * default; `dismissed` — someone said they are separate releases. Each album's tracks in order (`track_ids`: their
 * cards are `api.trackCards`). */
export interface SplitAlbums {
  title: string;
  target_id: number;
  key: string;
  dismissed: boolean;
  albums: { id: number; title: string; album_artist: string; year?: number | null; track_count: number; track_ids: number[]; has_cover: boolean;
    /** the part's credits, each with its page (id: the Hub's artist; null: nobody known) */
    artists?: { name: string; id: number | null }[];
    /** where the part came from: a transfer of a service, the sources its files were downloaded from */
    sources?: { kind: 'import' | 'file'; service: string; count: number }[] }[];
}

export type UploadCommitIn = Schemas['UploadCommitIn'];

export type UploadCommitOut = Schemas['UploadCommitOut'];

/** A track of «Качество звука»: a weak file a better one is looked for in the place of. `state`: queued, searching,
 * found (a file is kept aside for the listener to say), replaced, none (nothing better: `note` says why), kept. */
export type QualityRow = Schemas['QualityRow'];

/** A track of the library and the file it plays from, as «Найти другой файл» shows it. */
export type FindFileTrackOut = Schemas['FindFileTrackOut'];

export type PickOut = Schemas['PickOut'];

export interface FileComparisonOut {
  likeness: number | null;
  verdict: 'same' | 'alike' | 'other' | 'unknown';
  gaps: FileGap[];
  peaks: { mine: number[]; other: number[] };
  length: { mine: number; other: number };
}

/** A place where two files of one recording part — what a censor's cut shows as: `at`…`to` in the first file (the
 * track's own, the upper lane), `other_at`…`other_to` in the second; `quieter` — which of them falls quiet there. */
export interface FileGap {
  at: number;
  to: number;
  other_at: number;
  other_to: number;
  depth: number;
  quieter?: 'mine' | 'other' | 'upper' | 'lower' | null;
}

export interface QualityPeaks {
  current: number[];
  found: number[];
  was: number[];
  gaps: FileGap[];
  length: Record<string, number | null>;
}

export type QualityOut = Schemas['QualityOut'];

// --- playlists --------------------------------------------------------------------------------

export type PlaylistOut = Schemas['PlaylistOut'];

export type PlaylistOfSongOut = Schemas['PlaylistOfSongOut'];

export type PlaylistOfSongsOut = Schemas['PlaylistOfSongsOut'];

export type PlaylistPageOut = Schemas['PlaylistPageOut'];

// --- the Navidrome library (the PWA in a browser: /api/nd) ------------------------------------

/** A library song or a catalog-only favorite (/nd/liked, without nd_song_id until downloaded). */
/** A track of «Все файлы»: the track as any list shows it (`added_at` — when its file came), and what the page
 * sorts it out by. */
export type FileRowOut = Schemas['FileRowOut'];

export type NdSongOut = Schemas['NdSongOut'];

export type NdAlbumOut = Schemas['NdAlbumOut'];

export type NdArtistOut = Schemas['NdArtistOut'];

/** Everything an artist released, newest first, each release with its tracks. */
export type DiscographyOut = Schemas['DiscographyOut'];

export type NdArtistPageOut = Schemas['NdArtistPageOut'];

export type NdLikedOut = Schemas['NdLikedOut'];

export type LikedArtistOut = Schemas['LikedArtistOut'];

export type NdAlbumList = 'recent' | 'frequent' | 'newest' | 'starred' | 'alphabeticalByName' | 'alphabeticalByArtist' | 'random';

export type PlaylistAddIn = Schemas['PlaylistAddIn'];

// --- imports from music services ------------------------------------------------------------

export type ImportSource = 'yandex' | 'spotify' | 'vk';
/** A transfer's song matched with a library track not surely: the question of «Наведение порядка» («Импорт») a file
 * is picked for (`lib/findFile.ts`). `id`: the transfer's row. */
export interface ImportDoubt {
  id: number;
  source: ImportSource;
  title: string;
  artist: string;
  duration_s?: number | null;
  cover_url?: string | null;
}
export type ImportMethod = 'device' | 'token' | 'profile' | 'password' | 'link' | 'saved';
export type ImportMode = 'economy' | 'full';
export type ImportStatus = 'auth' | 'fetching' | 'preview' | 'running' | 'paused' | 'done' | 'failed' | 'cancelled';
export type ImportCollectionKind = 'likes' | 'playlist' | 'albums' | 'artists' | 'dislikes';

export type ImportIn = Schemas['ImportIn'];

export type IntegrationProvider = 'spotify' | 'yandex' | 'lastfm' | 'listenbrainz';

export interface IntegrationConnection {
  id: number;
  provider: IntegrationProvider;
  owner: string | null;
  account: string | null;
  plan: 'free' | 'premium' | 'plus' | null;
  shared: boolean;
  can_manage: boolean;
  state: 'connected' | 'unavailable' | 'reauth';
  connected_at: ISODateTime | null;
  checked_at: ISODateTime | null;
}

export interface BuiltInIntegration {
  service: string;
  available: boolean;
}

export interface IntegrationsOut {
  connections: IntegrationConnection[];
  catalogs: BuiltInIntegration[];
  sources: BuiltInIntegration[];
}

export interface IntegrationGrant {
  ticket: string;
  expires_at: ISODateTime;
  interval: number;
  user_code: string | null;
  verification_url: string | null;
  authorization_url: string | null;
}

/** A sign-in in progress. `device` (Yandex): `user_code` is entered at `verification_url`. `code` (VK): the service
 * sent the user a code, it is typed in the Hub (`hint`: where it went; `wrong`: the last one did not fit). `captcha`
 * (VK): the page at `verification_url` has to be passed, what it answers with is given to the Hub. */
export type ImportAuthOut = Schemas['ImportAuthOut'];

export type ImportStatsOut = Schemas['ImportStatsOut'];

export type ImportCollectionOut = Schemas['ImportCollectionOut'];

export type ImportActivityOut = Schemas['ImportActivityOut'];

/** How the reading of a collection goes (`status` «fetching»). */
export type ImportFetchOut = Schemas['ImportFetchOut'];

export type ImportOut = Schemas['ImportOut'];

export type ImportStartIn = Schemas['ImportStartIn'];

export interface ImportEvent {
  id: number;
  status: string;
}

// --- events (SSE) -------------------------------------------------------------------------------

/** The user's ListenBrainz account (pages/ListenBrainz.tsx). */
export interface ListenBrainzOut {
  connected: boolean;
  user?: string | null;
  /** the last listen that went there, UTC */
  sent_until?: string | null;
  /** `send`: how many listens went this time */
  sent?: number;
}

/** A track's names as they are, what the catalog calls it and who changed it last (`components/TrackEdit.tsx`). */
export type TrackAlbumOut = Schemas['TrackAlbumOut'];

export type TrackAlbumChoice = Schemas['TrackAlbumChoice'];

export type TrackEditOut = Schemas['TrackEditOut'];

/** A recording of a song: a track of its own, and what it is among the others (`components/Versions.tsx`). */
export type VersionOut = Schemas['VersionOut'];

/** The song a track is: every version of it, the preferred one first (one alone: the track is nobody's version). */
export type VersionLabelOut = Schemas['VersionLabelOut'];

export type VersionsOut = Schemas['VersionsOut'];

export type AlternateNameOut = Schemas['AlternateNameOut'];

export type AlbumEditTarget = { album_id: number } | { ref: string };

export type AlbumEditOut = Schemas['AlbumEditOut'];

/** An artist as the Hub knows them: the one name, the other spellings, the projects linked, and who looks like the
 * same artist under another spelling. `rewriting`: the library is being written in the name just now. */
export type ArtistCardOut = Schemas['ArtistCardOut'];

export type ArtistProfileOut = Schemas['ArtistProfileOut'];

/** The photos and the wide pictures an artist may be shown with, and which is chosen (none: as by itself — the
 * photo of the catalog's record the page is of, the wide picture the Hub finds). */
export interface ArtistLooksOut {
  id: number;
  name: string;
  photo?: string | null;
  banner?: string | null;
  photos: ArtistLookOption[];
  banners: ArtistLookOption[];
}

export interface ArtistLookOption {
  /** what is sent back to choose it */
  choice: string;
  label: string;
  note: string;
  url: string;
}

/** Another artist, as a page names them: the catalog's record that leads to their page, and a picture. */
export type ArtistBriefOut = Schemas['ArtistBriefOut'];

export type ArtistFindOut = Schemas['ArtistFindOut'];

/** Another artist: one the Hub knows, or a name. */
export interface ArtistOtherIn {
  other_id?: number;
  name?: string;
}

/** A list the user played from lately («Продолжить» of the home): where it leads and how it is drawn. */
export interface RecentPlaceOut {
  /** the address of its page */
  to: string;
  kind: 'liked' | 'playlist' | 'album' | 'artist' | 'for-you' | 'selection';
  title: string;
  cover_url?: string | null;
  /** the mark drawn where it has no picture */
  icon: string;
  /** an artist: the picture is a circle */
  round?: boolean;
}

/** A release of a followed artist («Подписки», pages/Subscriptions.tsx). */
export interface ReleaseOut {
  album_ref: string;
  title: string;
  artist: string;
  artist_ref: string;
  record_type: string;
  /** YYYY-MM-DD */
  release_date: string;
  cover_url?: string | null;
  nb_tracks?: number | null;
  /** not seen before this opening of the feed */
  new: boolean;
  /** its tracks; null: the catalog has not been asked for them yet */
  tracks?: TrackOut[] | null;
}

/** An artist the user follows. */
export interface FollowOut {
  /** the artist in the catalog */
  ref: string;
  name: string;
  /** what the follow itself is kept by: to unfollow by */
  like_ref?: string | null;
  nd_id?: string | null;
  picture_url?: string | null;
  /** the latest thing they released, however long ago (YYYY-MM-DD) */
  last_release_date?: string | null;
  last_release_title?: string | null;
  /** how many of their releases the user has not seen */
  new: number;
}

export interface ReleasesOut {
  /** how many artists are followed */
  artists: number;
  unseen: number;
  /** the ones with something new first, then by their latest release */
  following: FollowOut[];
  items: ReleaseOut[];
}

export interface LibraryEvent {
  kind: 'imported' | 'changed' | 'starred' | 'unstarred' | 'playlist' | 'releases' | 'discoveries';
  playlist_id?: string | null;
  album_id?: number | null;
  track_id?: number | null;
  /** starred / unstarred: songs the Hub (an import, a download queued with ♥) starred or unstarred */
  song_ids?: string[];
}

export interface BatchEvent {
  batch_id: number;
  queued: number;
}

export interface HubEventMap {
  download: DownloadItemOut;
  library: LibraryEvent;
  recording: { ref: string; unavailable: boolean };
  /** the cards of these tracks changed (a file came, a name, a cover…): a list showing them takes them anew
   * (`lib/cards.ts`) — sent to everybody, the cards are the same for all */
  cards: { ids: number[] };
  batch: BatchEvent;
  import: ImportEvent;
  search_history: Record<string, never>;
  genres: Record<string, never>;
  playback_queue: Record<string, never>;
  playback_devices: Record<string, never>;
  ping: Record<string, never>;
  /** «Наведение порядка» looked through the library, or somebody answered it: its counts are new */
  tidy: { kind: 'checked' | 'decided' | 'answered' };
  /** the look-through's progress; `{}` when it is over */
  tidy_progress: TidyProgressOut | Record<string, never>;
  /** an artist's page was put together anew (`hub/app/artist_pages.py`): a page of theirs open takes it, quietly —
   * `id` the Hub's artist, `refs` their records in the catalogs */
  artist: { id: number; refs: string[] };
  /** Pseudo event: the stream (re)connected after a drop; refetch state. */
  reconnect: Record<string, never>;
}

// --- misc ---------------------------------------------------------------------------------------

export type HealthOut = Schemas['HealthOut'];

// --- listening data -----------------------------------------------------------------

export type PlayKind = 'start' | 'progress' | 'interrupted' | 'error' | 'skip' | 'finish' | 'like' | 'unlike' | 'dislike' | 'undislike';

export interface PlayEventIn {
  target_type?: FavoriteType;
  /** a track: the Hub's id of it, if the Hub knows it */
  track_id?: number | null;
  nd_album_id?: string | null;
  nd_artist_id?: string | null;
  target_data?: Record<string, unknown> | null;
  reverts_event_id?: string | null;
  event_id: string;
  /** ISO 8601, UTC */
  ts: string;
  kind: PlayKind;
  ref?: string | null;
  nd_song_id?: string | null;
  playback_id?: string | null;
  device_id?: string | null;
  queue_entry_id?: number;
  queue_claim?: string;
  listened_ms?: number | null;
  track_metadata?: { title?: string; album?: string; artist_credit?: string; artists?: { name: string; ref?: string }[]; duration_s?: number | null; isrc?: string; year?: number } | null;
  position_s?: number | null;
  duration_s?: number | null;
  /** where the list was started from: album, playlist, search, liked, queue, other (mix:<id>, wave:<id> later) */
  context?: string | null;
  /** the page the list was started on (`/playlist/12`): «История» names the list by it */
  page?: string | null;
  client: string;
  /** analytics only: one id for every event of a launched list (`wave:<id>` for a wave) */
  launch_id?: string | null;
  /** where the list was launched: `mix_page`, `mix_page_track`, `album`, `search`, `wave`… */
  launch_origin?: LaunchOrigin | null;
}

/** Where in the interface a list or a wave was launched: `^[a-z][a-z0-9_]*$`, ≤ 32. */
export type LaunchOrigin = string;

export type PlayEventsOut = Schemas['PlayEventsOut'];

export type DislikeIn = Schemas['DislikeIn'];

export type DislikeOut = Schemas['DislikeOut'];

// --- «Микс дня» and the taste ----------------------------------------------------------

export type MixMode = 'normal' | 'favorites' | 'discover';

export type MixOut = Schemas['MixOut'];

export type MixSettingsOut = Schemas['MixSettingsOut'];

/** A listen of «История» (`/api/plays/history`). */
export interface HistoryItem {
  /** names the listen: what «убрать из истории» is told */
  uid: string;
  ts: ISODateTime;
  /** the day it is of, in the Hub's time zone (YYYY-MM-DD) */
  day: string;
  /** listened */
  ms: number;
  duration_ms?: number | null;
  /** played long enough to count; false: left early */
  finished: boolean;
  title: string;
  artist: string;
  /** where it was played from, and the page of that list when the Hub knows which */
  from?: string | null;
  from_to?: string | null;
  origin: string;
  /** the library's track, when it has one */
  track?: TrackOut | null;
  /** a catalog track the library has not got: it plays by this */
  ref?: string | null;
}

export interface HistoryOut {
  items: HistoryItem[];
  /** the totals of the days the items are of */
  days: Record<string, { count: number; ms: number }>;
  total: number;
  next_offset?: number | null;
}

/** A list of «Для вас» (`/api/for-you`): `mix`, `weekly` or a kind of the lists of a rule. */
export type ForYouItem = Schemas['ForYouItem'];

/** A change somebody made to a track (`components/TrackEdit.tsx`): each field as it was and as it became. */
export interface TrackEditEntry {
  id: number;
  by?: string | null;
  at: string;
  changes: Record<string, [unknown, unknown]>;
}

/** A track whose file was deleted lately and is still kept («Корзина», pages/Trash.tsx). */
export interface TrashedOut {
  id: number;
  title: string;
  version_label?: string | null;
  artist: string;
  album?: string | null;
  deleted_by?: string | null;
  deleted_at: string;
  days_left: number;
  /** how many playlists it stood in */
  playlists: number;
}

/** A list of «Для вас» as its page shows it: the tracks, and what is the list's own beside them. */
export type ForYouOut = Schemas['ForYouOut'];

export type MixTodayOut = Schemas['MixTodayOut'];

export type MixSettingsIn = Schemas['MixSettingsIn'];

/** «Карта»: an artist and those Last.fm holds to be near them, nearest first; `match` 0…1 */
export type ArtistMapOut = Schemas['ArtistMapOut'];

export type TasteOnboardingOut = Schemas['TasteOnboardingOut'];

// «Моя волна» (hub/API.md «Моя волна»)

/** What a wave starts from («Волна по треку»): one of them. */
export type WaveSeedIn = Schemas['WaveSeedIn'];

export type WaveStartIn = Schemas['WaveStartIn'];

export type WaveOrigin = 'home_card' | 'catalog_card' | 'track_menu' | 'artist_menu' | 'player' | 'artist_page' | 'radio'
  | 'search_file' | 'restart';

export type WaveNextIn = Schemas['WaveNextIn'];

export type WaveTrackOut = Schemas['WaveTrackOut'];

// «Умное перемешивание» (hub/API.md «Умное перемешивание»)

export type SmartStartIn = Schemas['SmartStartIn'];

export type SmartNextIn = Schemas['SmartNextIn'];

/** A recommendation: it goes right after the own song `after` (an id from `SmartOut.own`). */
export type SmartRecOut = Schemas['SmartRecOut'];

export type SmartOut = Schemas['SmartOut'];

export type SmartAddOut = Schemas['SmartAddOut'];

export type WaveOut = Schemas['WaveOut'];

/** A group of «Загрузки» (`GET /api/downloads/overview`): a transfer's downloads, a mix's, the wave's, the better
 * files' — or the user's own («own»). */
export type DownloadGroupOut = Schemas['DownloadGroupOut'];

export type DownloadsOverviewOut = Schemas['DownloadsOverviewOut'];

// --- «Наведение порядка» (hub/app/api/tidy.py) ------------------------------------------------------------------

/** What a proposal may not be asked of its subject twice at a time with (`hub/app/tidy/kinds.py` `section`). */
export type TidyProposalSection = Schemas['TidyProposalOut']['section'];
/** A tab of the page: what the questions are about. */
export type TidyTab = Schemas['TidyProposalOut']['tab'];

export type TidySectionOut = Schemas['TidySectionOut'];

/** How far the look-through going on has got: its step, how much of it is done, what it did by itself so far. */
export type TidyProgressOut = Schemas['TidyProgressOut'];

export type TidyOverviewOut = Schemas['TidyOverviewOut'];

export type TidyLevel = Schemas['TidyTrustIn']['levels'][string];

/** «Доверие» of «Наведение порядка». */
export type TidyTrustOut = Schemas['TidyTrustOut'];

/** A look-through and what it did by itself (by kind, still standing). */
export type TidyRunOut = Schemas['TidyRunOut'];

/** What a page draws of a proposal's subject; which of the keys there are depends on the kind. */
/** A clue of a twin case: an alias in the name, recordings that sound the same, an album of one name. */
export type TwinClue = Schemas['TwinClueOut'];

/** An album of a twin case as it is now. */
export type TwinAlbum = Schemas['TwinAlbumOut'];

/** A track of a twin case: its name, artist and the file that plays. */
export type TwinTrack = Schemas['TwinTrackOut'];

/** What joining a twin case does to the library as it is now: each album of the one that goes into the album of
 * that name of the one that stays, each recording of both into one track. */

export type TidyShow = Schemas['TidyShowOut'];

export type TidyProposalOut = Schemas['TidyProposalOut'];

export type TidyWaitingOut = Schemas['WaitingOut'];

export type TidyAlbumEvidence = Schemas['AlbumEvidenceOut'];

// --- «Резервные копии» (hub/app/api/backup.py) -----------------------------------------------------------------

export type BackupOut = Schemas['BackupOut'];

// --- the Hub's outside requests (admins: «Прокси и запросы», `hub/app/outbound.py`) ---------------------------

export type ProxyOut = Schemas['ProxyOut'];

export type ProxiesOut = Schemas['ProxiesOut'];

export interface OutboundSummaryRow {
  key: string;
  requests: number;
  errors: number;
  limited: number;
  avg_ms: number;
  p95_ms: number;
  last_at: string | null;
}

export interface OutboundSummaryOut {
  hours: number;
  services: OutboundSummaryRow[];
  proxies: OutboundSummaryRow[];
  purposes: OutboundSummaryRow[];
}

export interface OutboundRequestOut {
  id: number;
  started_at: string;
  service: string;
  method: string;
  host: string;
  path: string;
  purpose: string | null;
  auth: 'account' | 'key' | null;
  connection_id: number | null;
  proxy_id: number | null;
  status: number | null;
  error: string | null;
  elapsed_ms: number;
  bytes: number | null;
  process: string | null;
}

export interface OutboundFilter {
  service?: string;
  outcome?: 'ok' | 'error' | 'limited';
  proxy_id?: number;
  connection_id?: number;
  purpose?: string;
  before?: number;
}

// --- the version and «Что нового» (`hub/app/version.py`) ----------------------------------------------------------

export interface ReleaseOut {
  version: string;
  date: string | null;
  intro: string;
  sections: { title: string; items: string[] }[];
}

export type HubVersionOut = Schemas['HubVersionOut'];

export type AboutOut = Schemas['AboutOut'];

/** What is behind of what the Hub is built of: the libraries and the Hub itself (`app.updates`). */
export type UpdatesOut = Schemas['UpdatesOut'];

/** «Проверка сервисов» (admins, `hub/app/checks`): is each outside service working, and answering as it used to. */
export type CheckState = 'ok' | 'flaky' | 'changed' | 'broken' | 'off' | 'none';
export interface ServiceCheckOut {
  key: string;
  title: string;
  state: CheckState;
  /** how its last result is known: the real work, or the nightly check */
  source: 'live' | 'probe' | null;
  at: string | null;
  detail: string | null;
  elapsed_ms: number | null;
  /** fields its answers stopped coming with */
  missing: string[];
  /** why it is not checked here */
  off: string | null;
}
export type ServiceStateOut = Schemas['ServiceStateOut'];
export interface ServiceChecksOut {
  checked_at: string | null;
  took_s: number | null;
  running: boolean;
  /** services broken or answering otherwise: the count by the menu's line */
  attention: number;
  services: ServiceStateOut[];
}

export type SearchArtistOut = Schemas['SearchArtistOut'];

/** An artist profile hidden from the search by hand («Скрытое»). */
export type HiddenArtistOut = Schemas['HiddenArtistOut'];

/** An artist picked in «Исполнители»: one the Hub has (`id`), or a new name. */
export interface ArtistPick {
  id?: number | null;
  name: string;
}

export type AlbumArtistsOut = Schemas['AlbumArtistsOut'];

export type TrackArtistsOut = Schemas['TrackArtistsOut'];

/** A picture an album or a track has been met with: where (the places of one picture), how large; ★ the main one. */
export type CoverVariantOut = Schemas['CoverVariantOut'];

export type CoversOut = Schemas['CoversOut'];
