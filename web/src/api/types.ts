// Mirrors hub/app/api/schemas.py, hub/app/catalog/models.py and hub/app/providers/base.py.
// Dates arrive as ISO strings ("YYYY-MM-DD" for date, ISO 8601 for datetime).

export type ISODate = string;
export type ISODateTime = string;

// --- auth ---------------------------------------------------------------------------------

export interface LoginIn {
  username: string;
  password: string;
}

export interface MeOut {
  id: number;
  username: string;
  is_admin: boolean;
  public_music_url: string;
  public_hub_url?: string;
  email?: string | null;
  /** the server has a Last.fm key: «Карта» of artists is there */
  artist_map?: boolean;
}

export interface RegisterIn {
  code: string;
  username: string;
  password: string;
}

export interface AuthOptionsOut {
  invites: boolean;
  email_signup?: boolean;
  music_url?: string;
}

export interface EmailCodeOut {
  resend_in: number;
}

export interface EmailRegisterIn extends RegisterIn {
  email: string;
}

// --- admin ---------------------------------------------------------------------------------

export interface InviteIn {
  note: string;
  days?: number | null;
}

export interface InviteOut {
  id: number;
  code: string;
  note: string;
  status: 'active' | 'used' | 'expired';
  created_at: string;
  expires_at: string;
  used_at: string | null;
  used_by: string | null;
}

export interface AdminUserOut {
  id: number | null;
  username: string;
  name: string;
  is_admin: boolean;
  in_hub: boolean;
  created_at: string | null;
  last_seen_at: string | null;
  player_seen_at: string | null;
  email?: string | null;
  invite_note: string | null;
  ai_cost_usd: number;
  ai_cost_30d_usd: number;
  ai_requests: number;
  ai_last_at: string | null;
  downloads_done: number;
  downloads_failed: number;
  downloads_active: number;
  tracks_added: number;
  uploads: number;
  starred_songs: number | null;
  playlists: number | null;
}

export interface AdminUsersOut {
  users: AdminUserOut[];
  ai_cost_usd: number;
  ai_cost_30d_usd: number;
  library_tracks: number;
}

export interface AdminUserDetailOut extends AdminUserOut {
  ai_months: Array<{ month: string; cost_usd: number; requests: number }>;
  ai_recent: Array<{ kind: string; tokens_in: number; tokens_out: number; cost_usd: number; created_at: string }>;
  recent_downloads: Array<{ artist: string; title: string; track_id?: number | null; track_ref?: string | null; status: string; created_at: string }>;
}

export interface OkOut {
  ok: boolean;
}

// --- providers ------------------------------------------------------------------------------

export interface Candidate {
  provider: string;
  provider_id: string;
  artist: string;
  title: string;
  duration_s?: number | null;
  bitrate_kbps?: number | null;
  explicit?: boolean | null;
  upload_date?: ISODate | null;
  page_url: string;
  download_url?: string | null;
  cover_url?: string | null;
  album?: string | null;
  year?: number | null;
  score?: number;
  enriched?: boolean;
  extra?: Record<string, unknown>;
}

// --- catalog ----------------------------------------------------------------------------------

/** `nd`: a library-only song; `file`: an exact search file used as a wave seed. */
export type CatalogSource = 'dz' | 'ym' | 'sp' | 'hm' | 'mb' | 'nd' | 'file';
export type RecordType = 'album' | 'single' | 'ep' | 'compile';
export type OwnedStatus = 'full' | 'partial' | 'none';

export interface CatalogCorrection {
  ref: string;
  field: 'edition_date' | 'track_title';
  before: string;
  value: string;
  reason: string;
  source: string;
  url: string;
  by: 'rule' | 'ai' | 'user';
}

export interface ReleaseDate {
  year: number;
  month?: number | null;
  day?: number | null;
}

export interface CatalogArtist {
  hub_artist_id?: number | null;
  ref: string;
  source: CatalogSource;
  id: string;
  name: string;
  picture_url?: string | null;
  /** for lists (Deezer 250 px); the big one only on the artist's own screen */
  picture_small_url?: string | null;
  nb_albums?: number | null;
  nb_fans?: number | null;
}

export interface CatalogTrack {
  album_bonus?: boolean;
  verified_audio_ref?: string | null;
  alternate_titles?: string[];
  ref: string;
  source: CatalogSource;
  id: string;
  title: string;
  artist: string;
  artists?: string[];
  /** the catalog refs of `artists`, in their order (null: unknown) */
  artist_refs?: (string | null)[];
  artist_ref?: string | null;
  album_ref?: string | null;
  album_title?: string | null;
  album_artist?: string | null;
  duration_s?: number | null;
  track_no?: number | null;
  disc_no?: number | null;
  isrc?: string | null;
  explicit?: boolean | null;
  release_date?: ISODate | null;
  cover_url?: string | null;
  /** for lists (Deezer 250 px): the big `cover_url` only on a screen of the track or album itself */
  cover_small_url?: string | null;
  preview_url?: string | null;
  /** how much the track is listened to, as its catalog counts it (Deezer); none: the catalog does not say */
  rank?: number | null;
  spotify_id?: string | null;
  spotify_plays?: number | null;
  corrections?: CatalogCorrection[];
}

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

export interface CatalogAlbum {
  alternate_titles?: string[];
  ref: string;
  source: CatalogSource;
  id: string;
  title: string;
  artist: string;
  artist_ref?: string | null;
  /** everyone the release is credited to, the main one first, and their refs (an album's own page only) */
  artists?: string[];
  artist_refs?: (string | null)[];
  record_type: RecordType;
  release_date?: ISODate | null;
  year?: number | null;
  release_month?: number | null;
  original_release?: ReleaseDate | null;
  corrections?: CatalogCorrection[];
  cover_url?: string | null;
  cover_small_url?: string | null;
  nb_tracks?: number | null;
  explicit?: boolean | null;
  upc?: string | null;
  genre?: string | null;
}

/** The file a track plays from: where it came from (a provider; `upload`), what it is (mp3, flac, opus…), its bitrate,
 * and what it sounds like when that is less than it says. */
export interface FileOut {
  source?: string | null;
  codec?: string | null;
  bitrate_kbps?: number | null;
  sounds_like_kbps?: number | null;
  /** which file it is: a file put in its place (another one picked, an upgrade) has another */
  uid?: string | null;
}

/** A file of a track in the library: the main one plays, the others are kept beside it. */
export interface TrackFileOut extends FileOut {
  id: number;
  main: boolean;
  name: string;
  acquired_at: string;
  source_url?: string | null;
  /** the download that brought it, when it kept the journal of its steps */
  download_id?: number | null;
}

/** A line of the journal of a track's files. */
export interface FileEventOut {
  id: number;
  kind: 'added' | 'main' | 'trashed' | 'restored' | 'lost';
  why: string;
  at: string;
  who?: string | null;
  file: FileOut;
  name?: string | null;
  file_id?: number | null;
  /** «trashed»: the trash folder keeps it still */
  can_restore: boolean;
}

/** A track's files (`/file/<track>`): the main one first, and their journal, the latest first. */
export interface TrackFilesOut {
  track_id: number;
  artist: string;
  title: string;
  files: TrackFileOut[];
  events: FileEventOut[];
  trash_days: number;
}

/** How a file came: the journal of the download that brought it. */
export interface DownloadStepsOut {
  steps: DownloadStep[];
  /** the download itself, when it is one's own */
  download_id?: number | null;
}

export interface TrackOut extends CatalogTrack {
  release_id?: number | null;
  hub_artist_id?: number | null;
  hub_artist_ids?: (number | null)[];
  owned: boolean;
  /** how many recordings the song it is has here, itself among them (0: it is nobody's version) */
  versions?: number;
  /** an owned track: its file */
  file?: FileOut | null;
  library_track_id?: number | null;
  nd_song_id?: string | null;
  /** a download of it is under way (not counting ones queued only for ♥) */
  downloading: boolean;
  /** known by its name alone: no file and no record of the catalog — nothing to play until it is given a file */
  unknown?: boolean;
  /** A completed catalog or source search found no playable recording. */
  unavailable?: boolean;
  /** the user ♥ it and a download that stars it is under way: the ♥ shows filled */
  /** in a list: when the track was added to it; else when it came into the library */
  added_at?: string | null;
}

export interface AlbumOut extends CatalogAlbum {
  edition_count?: number;
  catalog_unlisted?: boolean;
  release_id?: number | null;
  hub_artist_id?: number | null;
  hub_artist_ids?: (number | null)[];
  library_album_id?: number | null;
  owned_status: OwnedStatus;
  owned_count: number;
  tracks?: TrackOut[] | null;
  /** where the release can be opened: its own catalog, and another that has the same release (its own page only) */
  links?: { service: string; url: string }[];
  /** Catalogs whose records were combined into this search or discography result. */
  found_in?: string[];
}

export interface AlbumEditionOut {
  release_id: number;
  title: string;
  artist: string;
  year?: number | null;
  release_date?: string | null;
  record_type?: string | null;
  attached: boolean;
  cover_url?: string | null;
  track_count?: number | null;
  sources: string[];
  links: { service: string; url: string }[];
  tracks: AlbumEditionTrack[];
}

export interface AlbumEditionTrack {
  title: string;
  duration_s?: number | null;
  disc_no?: number | null;
  track_no?: number | null;
  additional: boolean;
}

export interface ArtistPageOut {
  artist: CatalogArtist;
  top_tracks: TrackOut[];
  albums: AlbumOut[];
  singles: AlbumOut[];
  compilations: AlbumOut[];
  /** releases said to be a namesake's: not among these */
  excluded?: number;
  /** the wide picture over the page, kept on the Hub (none: the round photo is the page's head) */
  banner_url?: string | null;
  /** The ranking service for each track in top_tracks. Older cached pages may lack this field. */
  top_track_sources?: string[];
  /** the catalog's records the page is drawn of — one artist may have several; the first is the page's own address */
  profiles?: string[];
  /** each of them, as they show the artist */
  sources?: ArtistSourceOut[];
}

/** A place an artist is known in, as that place shows them: a record of a catalog. */
export interface ArtistSourceOut {
  service: 'deezer' | 'catalog' | string;
  ref?: string | null;
  name: string;
  picture_url?: string | null;
  followers?: number | null;
  listeners?: number | null;
  monthly_listeners?: number | null;
  releases?: number | null;
  url?: string | null;
}

/** A release the catalog files under an artist that is a namesake's — said so by someone here, for everyone. */
export interface NamesakeOut {
  artist_ref: string;
  artist: string;
  album_ref: string;
  title: string;
  record_type?: string | null;
  year?: number | null;
  cover_url?: string | null;
}

// --- library ----------------------------------------------------------------------------------

export type ReleaseType = 'album' | 'single' | 'ep' | 'compilation';

export interface LibTrackOut {
  id: number;
  nd_song_id: string | null;
  album_id: number | null;
  artist: string;
  title: string;
  album: string | null;
  album_artist: string | null;
  track_no: number | null;
  disc_no: number | null;
  year: number | null;
  duration_s: number | null;
  bitrate_kbps: number | null;
  codec: string | null;
  explicit: boolean | null;
  source: string | null;
  locked: boolean;
  warnings: unknown[];
  path: string;
  /** a search found it by these — its other names, its artists' other spellings — not by what the row shows */
  found_by?: string[];
  /** how many recordings the song it is has here (0: it is nobody's version) */
  versions?: number;
}

export interface LibAlbumOut {
  id: number;
  uid: string;
  title: string;
  album_artist: string;
  year: number | null;
  release_type: string | null;
  genre: string | null;
  deezer_album_id: string | null;
  /** the tracks of it the listener sees: their own (an admin: all) */
  track_count: number;
  has_cover: boolean;
  cover_url?: string | null;
  /** the album itself can be changed by the listener: all of its tracks are theirs */
  can_edit: boolean;
  nd_album_id?: string | null;
  tracks?: LibTrackOut[] | null;
}


export interface AlbumCreateIn {
  title: string;
  album_artist: string;
  year?: number | null;
  genre?: string | null;
  release_type?: ReleaseType | null;
}

export interface AlbumMergeIn {
  source_ids: number[];
  target_id: number;
  /** what comes out («Объединение альбомов»): its name, its artist, the part whose picture it takes */
  title?: string;
  album_artist?: string;
  cover_from?: number;
}


export interface TrackPatchIn {
  title?: string | null;
  artist?: string | null;
  track_no?: number | null;
  disc_no?: number | null;
  genre?: string | null;
  explicit?: boolean | null;
}

/** GET /api/starred: own typed decisions plus Navidrome/import snapshot fallbacks. */
export interface StarredOut {
  song_ids: string[];
  album_ids: string[];
  /** Own and imported pending track refs. Own subjects override this snapshot. */
  refs?: string[];
  artist_ids?: string[];
  subjects?: FavoriteSubject[];
}

export type FavoriteType = 'track' | 'album' | 'artist';

export interface FavoriteTarget {
  target_type: FavoriteType;
  /** a track: the Hub's id of it, if the Hub knows it */
  track_id?: number | null;
  ref?: string | null;
  nd_song_id?: string | null;
  nd_album_id?: string | null;
  nd_artist_id?: string | null;
  target_data?: Record<string, unknown> | null;
}

export interface FavoriteSubject {
  target_type: FavoriteType;
  key: string;
  ref?: string | null;
  nd_id?: string | null;
  liked: boolean;
  liked_since?: ISODate | null;
  event_id?: string | null;
  aliases: string[];
  target_data?: Record<string, unknown> | null;
  provenance: 'own' | 'import';
}

export interface StarOut extends OkOut {
  event_ids?: string[];
}

export interface StarIn {
  targets?: FavoriteTarget[];
  event_id?: string;
  ts?: ISODate;
  client?: string;
  context?: string;
  song_ids?: string[];
  album_ids?: string[];
  artist_ids?: string[];
  catalog_album_ref?: string | null;
  /** tracks of `StarredOut.refs`: only with `unstar` */
  refs?: string[];
  unstar?: boolean;
}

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

export interface SearchHistoryOut {
  items: SearchRecent[];
}

export type SearchTrackOut = TrackOut & { found_in: string[] };

export interface SearchOut {
  library: LibTrackOut[];
  /** the ones shown first; after them, kept apart (`hidden`): by hand — «hidden», a page with no music — «empty» */
  artists: SearchArtistOut[];
  albums: AlbumOut[];
  tracks: SearchTrackOut[];
  playlists?: CatalogPlaylist[];
  /** offset of the next page of tracks (`api.searchTracks`); null — that's all */
  tracks_next?: number | null;
  errors: string[];
}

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

export interface CatalogPlaylist {
  id: string;
  title: string;
  owner?: string | null;
  cover_url?: string | null;
  total_tracks?: number | null;
}

export interface CatalogPlaylistOut {
  playlist: CatalogPlaylist;
  tracks: TrackOut[];
  local_tracks: number;
  skipped: number;
}

export interface SearchTracksOut {
  tracks: SearchTrackOut[];
  next_offset?: number | null;
}

export interface ProviderSearchOut {
  candidates: Candidate[];
  errors: string[];
}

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

export interface DownloadTrackIn {
  artist: string;
  title: string;
  album?: string | null;
  duration_s?: number | null;
  isrc?: string | null;
  explicit?: boolean | null;
  version?: string | null;
  catalog_ref?: string | null;
  candidate?: Candidate | null;
}

export interface DownloadIn {
  items?: DownloadTrackIn[];
  track_refs?: string[];
  album_ref?: string | null;
  artist_ref?: string | null;
  record_types?: string[];
  playlist_id?: string | null;
  /** several playlists at once: the songs go into each as they are imported */
  playlist_ids?: string[];
  new_playlist_name?: string | null;
  force?: boolean;
}

/** GET /api/listen: what plays for a catalog track before it is downloaded. */
export interface ListenOut {
  audio_ref?: string | null;
  ref: string;
  /** full: the file a download would take; library: own file */
  kind: 'full' | 'library';
  artist: string;
  title: string;
  duration_s?: number | null;
  provider?: string | null;
  bitrate_kbps?: number | null;
  /** the file that plays: where it came from (a provider; `upload`), what it is (mp3, flac, opus…), and what it sounds
   * like when that is less than it says */
  source?: string | null;
  codec?: string | null;
  sounds_like_kbps?: number | null;
  /** an own file: which one (`FileOut.uid`) */
  file_uid?: string | null;
  page_url?: string | null;
  /** library: the Navidrome song (♥), once Navidrome has scanned the file */
  nd_song_id?: string | null;
  /** the Hub's track, if the Hub knows the song (tags, playlists) */
  track_id?: number | null;
  /** audio with Range support (same session cookie) */
  stream_url: string;
}

export interface DownloadBatchOut {
  batch_id: number;
  queued: number;
  already_owned: number;
  playlist_id?: string | null;
  /** catalog refs are expanded in the background; `queued` counts only explicit items */
  expanding?: boolean;
}

/** A line of a download's journal: what happened, and the file it is about. */
export interface DownloadStep {
  t: ISODateTime;
  kind: 'info' | 'ok' | 'warn' | 'bad';
  text: string;
  failed_provider?: string;
  cand?: { artist: string; title: string; provider: string; bitrate_kbps?: number | null; duration_s?: number | null; page_url: string } | null;
}

export interface DownloadItemOut {
  id: number;
  batch_id: number;
  status: DownloadStatus | string;
  progress: number;
  artist: string;
  title: string;
  album?: string | null;
  duration_s?: number | null;
  provider?: string | null;
  error?: string | null;
  /** what the error is, to tell by (not its words) */
  error_kind?: 'not_found' | 'no_catalog_record' | 'rejected' | 'none_fit' | null;
  warnings: unknown[];
  track_id?: number | null;
  attach_to_track_id?: number | null;
  /** Navidrome song once imported and scanned */
  nd_song_id?: string | null;
  /** target playlist of the batch */
  playlist_id?: string | null;
  /** catalog track the item came from */
  track_ref?: string | null;
  /** queued by an import, a mix or the wave (nobody asked to download it): not shown as a download */
  quiet?: boolean;
  /** queued by this import (`/api/imports`) */
  import_id?: number | null;
  /** who queued a quiet one: a transfer, a mix, the wave, a better file; null: the user's own */
  origin?: 'import' | 'mix' | 'wave' | 'upgrade' | null;
  candidates?: Candidate[] | null;
  /** the journal (the detail view only): the steps of the download in order */
  log?: DownloadStep[] | null;
  chosen?: Candidate | null;
  /** taken off the list by the user (comes with an event: every open page drops it) */
  hidden?: boolean;
  created_at: ISODateTime;
  updated_at: ISODateTime;
}

export interface RetryIn {
  candidate_index?: number | null;
  candidate_ref?: string | null;
  url?: string | null;
}

export interface ClearOut {
  removed: number;
}

// --- uploads ----------------------------------------------------------------------------------

export interface CoverInfo {
  hash?: string;
  w?: number;
  h?: number;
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

export interface CoverSearchOut {
  covers: CoverOption[];
  incomplete: boolean;
}

export interface UploadTags {
  title?: string | null;
  artist?: string | null;
  album?: string | null;
  album_artist?: string | null;
  track_no?: number | null;
  disc_no?: number | null;
  year?: number | null;
  genre?: string | null;
  has_cover?: boolean;
  /** the picture inside the file: the mark of its bytes (one picture in two files is told by it), its size in
   * pixels, its kind and its weight */
  cover_info?: CoverInfo | null;
  duration_s?: number | null;
  [key: string]: unknown;
}

export interface UploadOut {
  id: number;
  orig_name: string;
  size: number;
  status: string;
  tags: UploadTags;
  error?: string | null;
  created_at: ISODateTime;
  /** the artists read out of the file's line of them, the main one first */
  artists?: string[];
  codec?: string | null;
  bitrate_kbps?: number | null;
  /** the library has this recording already */
  twin?: UploadTwin | null;
  /** what song of the catalog the file is */
  match?: UploadMatch | null;
  /** the file is heard to be poor */
  weak?: boolean;
  /** the file's own names: its tags and, where they are empty, its name */
  title: string;
  artist: string;
  /** its «album» is no album: nothing, «Single», the track's own name */
  single?: boolean;
  duration_s?: number | null;
}

/** The library's track an uploaded file is of already. */
export interface UploadTwin {
  track_id: number;
  title: string;
  artist: string;
  album?: string | null;
  codec?: string | null;
  bitrate_kbps?: number | null;
  /** told by the sound of the two files, or by their names and length */
  by: 'sound' | 'name';
  /** the same recording — or (false) only alike by its sound: a version in another language, a cover over the same
   * music */
  sure: boolean;
  /** the uploaded file is the better one */
  better: boolean;
}

/** A file to bring into the library. `catalog`: as the song of the catalog it was told to be (`UploadOut.match`) —
 * the fields below are not read then. Else by them: `album` empty (or the track's own name) makes a single. */
export interface UploadTrackIn {
  upload_id: number;
  catalog: boolean;
  /** another name the song is known by: the one its file had, kept by the listener's word */
  also_title?: string | null;
  /** the file is another recording of the song the catalog took it for: filed under its own names, tied to that
   * record as a version */
  version_of_match?: boolean;
  /** a record only like the file is not to be weighed against it by the sound afterwards */
  no_check?: boolean;
  title?: string;
  artist?: string;
  year?: number | null;
  /** the library's track whose file this one takes the place of */
  replace_track_id?: number | null;
  /** the selected album from `UploadCommitIn.albums` */
  album_key?: string | null;
  /** track artwork: the catalog's or the one embedded in the file */
  cover?: 'catalog' | 'file' | null;
}

/** An album the files of a request go into, as it was chosen among what its files and the catalog say.
 * `release_of`: an upload whose catalog record stands on this release; the cover — the catalog's picture of an
 * upload's record, or the picture inside an uploaded file. */
export interface UploadAlbumIn {
  key: string;
  title: string;
  album_artist: string;
  year?: number | null;
  /** a single: one file, the «album» is the track itself */
  single?: boolean;
  release_of?: number | null;
  cover_of_match?: number | null;
  cover_of_file?: number | null;
}

/** The song of the catalog an uploaded file was told to be: `found` — it is that song; `doubt` — a record is like
 * the file but not surely it (`why`), used only when the listener says so; `none` — the catalog has nothing like it. */
export interface UploadMatch {
  state: 'found' | 'doubt' | 'none';
  why?: string | null;
  by_hand?: boolean;
  ref?: string | null;
  title?: string | null;
  artist?: string | null;
  artists?: string[];
  album?: string | null;
  album_artist?: string | null;
  /** everyone the release is credited to (the main one first) */
  album_artists?: string[];
  /** the release in the catalog: its page shows what it is */
  album_ref?: string | null;
  record_type?: string | null;
  year?: number | null;
  duration_s?: number | null;
  cover_url?: string | null;
  track_no?: number | null;
}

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

export interface UploadCommitIn {
  tracks: UploadTrackIn[];
  albums?: UploadAlbumIn[];
  /** the playlists the imported tracks go into as well */
  playlist_ids?: string[];
  /** the imported tracks go into «Любимое» too */
  star?: boolean;
  /** ... and get these tags of one's own */
  tag_ids?: number[];
  /** the playlist that keeps what was uploaded together: the user's playlist of this name, made when there is none */
  keep_in?: string | null;
}

export interface UploadCommitOut {
  album_ids: number[];
  imported: number;
  /** the tracks they became */
  track_ids: number[];
  /** how many of them have a weak file: «Качество звука» looks for a better one */
  weak: number;
  /** how many were filed under their own names with a record only like them: the sound settles it there */
  unsure: number;
}

/** A track of «Качество звука»: a weak file a better one is looked for in the place of. `state`: queued, searching,
 * found (a file is kept aside for the listener to say), replaced, none (nothing better: `note` says why), kept. */
export interface QualityRow {
  id: number;
  track_id: number;
  title: string;
  artist: string;
  cover_url?: string | null;
  state: 'queued' | 'searching' | 'found' | 'replaced' | 'none' | 'kept';
  /** identify: whether the track is the catalog's record `record`, told by the sound */
  kind: 'better' | 'identify' | 'picked';
  record?: string | null;
  record_title?: string | null;
  record_ref?: string | null;
  progress: number;
  phase?: 'searching' | 'downloading' | 'checking' | null;
  search_sources?: Record<string, SourceStatus['state']>;
  /** the catalog knows the song */
  known: boolean;
  was_codec?: string | null;
  was_kbps?: number | null;
  codec?: string | null;
  bitrate_kbps?: number | null;
  likeness?: number | null;
  /** by the sound it is the same recording (though the two files may differ in length or at places) */
  sure?: boolean;
  /** the file found is the better one of the two */
  better?: boolean;
  provider?: string | null;
  note?: string | null;
  duration_s?: number | null;
  /** the file it had is still kept: both can be heard, the old one brought back */
  can_revert?: boolean;
  updated_at: string;
}

/** A track of the library and the file it plays from, as «Найти другой файл» shows it. */
export interface TrackFileOut {
  track_id: number;
  file_uid: string | null;
  title: string;
  artist: string;
  duration_s?: number | null;
  cover_url?: string | null;
  codec?: string | null;
  bitrate_kbps?: number | null;
  source?: string | null;
}

export interface PickOut {
  ref: string;
  title: string;
  artist: string;
  provider: string;
  cover_url?: string | null;
  page_url?: string | null;
  codec?: string | null;
  bitrate_kbps?: number | null;
  duration_s: number;
}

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

export interface QualityOut {
  rows: QualityRow[];
  /** weak files nothing was looked for yet */
  weak: number;
}

// --- playlists --------------------------------------------------------------------------------

export interface PlaylistOut {
  id: string;
  name: string;
  /** the tracks the library has */
  song_count: number;
  /** the playlist's tracks the library has no file of yet: they play, and are downloaded when listened to */
  pending_count?: number;
  /** the user's own: it can be renamed, given a picture, deleted («Микс дня» is the Hub's: it cannot) */
  editable?: boolean;
  duration_s: number;
  cover_art?: string | null;
  /** the playlist's picture, the user's own or Navidrome's (add `&size=`) */
  cover_url?: string | null;
  /** user: somebody's own; mix: «Микс дня», the Hub's */
  kind?: 'user' | 'mix';
  /** who made it — a list, for a playlist made together; none: the Hub's */
  owners?: { id: number; name: string }[];
}

export interface PlaylistOfSongOut extends PlaylistOut {
  /** the song is in this playlist */
  has: boolean;
}

export interface PlaylistOfSongsOut extends PlaylistOut {
  /** how many of the asked songs are in this playlist */
  count: number;
}

export interface PlaylistPageOut extends PlaylistOut {
  /** every track in its place; one the library has no file of yet has `owned: false` */
  tracks: NdSongOut[];
}

// --- the Navidrome library (the PWA in a browser: /api/nd) ------------------------------------

/** A library song or a catalog-only favorite (/nd/liked, without nd_song_id until downloaded). */
/** A track of «Все файлы»: the track as any list shows it (`added_at` — when its file came), and what the page
 * sorts it out by. */
export interface FileRowOut extends NdSongOut {
  /** who brought it */
  added_by?: string | null;
  mine: boolean;
  /** it is in one's «Любимое» or in a playlist of one's own */
  kept: boolean;
  no_album: boolean;
}

export interface NdSongOut extends TrackOut {
  nd_album_id?: string | null;
  nd_artist_id?: string | null;
  /** the library artists of `artists`, in their order */
  nd_artist_ids?: (string | null)[];
}

export interface NdAlbumOut {
  release_id?: number | null;
  library_album_id?: number | null;
  id: string;
  title: string;
  artist: string;
  artist_id?: string | null;
  year?: number | null;
  song_count: number;
  duration_s: number;
  cover_url?: string | null;
  starred: boolean;
  tracks?: NdSongOut[] | null;
}

export interface NdArtistOut {
  id: string;
  name: string;
  album_count: number;
  cover_url?: string | null;
  starred: boolean;
}

/** Everything an artist released, newest first, each release with its tracks. */
export interface DiscographyOut {
  spotify_partial?: boolean;
  spotify_pending?: boolean;
  refreshing?: boolean;
  observed_at?: string | null;
  artist: CatalogArtist;
  albums: AlbumOut[];
  /** releases said to be a namesake's: not among `albums` */
  excluded?: number;
  /** as `ArtistPageOut.profiles` */
  profiles?: string[];
}

export interface NdArtistPageOut {
  hub_artist_id?: number | null;
  /** the same artist in the catalog: their page is the catalog's then */
  catalog_ref?: string | null;
  /** their tracks in the library: what the page of an artist the catalog does not know is drawn of */
  tracks?: NdSongOut[];
  artist: NdArtistOut;
  albums: NdAlbumOut[];
}

export interface NdLikedOut {
  songs: NdSongOut[];
  albums: NdAlbumOut[];
  artists: NdArtistOut[];
}

export interface LikedArtistOut {
  artist_id: number;
  artist_name: string;
  count: number;
  songs: NdSongOut[];
}

export interface NdHomeOut {
  recent: NdAlbumOut[];
  frequent: NdAlbumOut[];
  newest: NdAlbumOut[];
  starred: NdAlbumOut[];
  /** «Радиостанции»: liked artists first */
  radio: NdArtistOut[];
}

export type NdAlbumList = 'recent' | 'frequent' | 'newest' | 'starred' | 'alphabeticalByName' | 'alphabeticalByArtist' | 'random';

export interface PlaylistAddIn {
  /** the Hub's ids of the tracks */
  track_ids: number[];
}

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

export interface ImportIn {
  source?: ImportSource;
  method: ImportMethod;
  token?: string;
  connection_id?: number;
  url?: string;
  /** method `password` (VK): used for the sign-in only */
  login?: string;
  password?: string;
}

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
export interface ImportAuthOut {
  kind: 'device' | 'code' | 'captcha';
  user_code: string;
  verification_url: string;
  hint?: string | null;
  wrong: boolean;
  expires_at: ISODateTime;
}

export interface ImportStatsOut {
  tracks: number;
  owned: number;
  to_download: number;
  est_bytes: number;
  free_bytes: number | null;
  pending: number;
  exact: number;
  probable: number;
  not_found: number;
  waiting: number;
  downloading: number;
  done: number;
  failed: number;
}

export interface ImportCollectionOut {
  id: number;
  kind: ImportCollectionKind;
  title: string;
  selected: boolean;
  count: number;
  owned: number;
  cover_url?: string | null;
  /** the Hub's playlist made of the collection */
  playlist_id?: string | null;
}

export interface ImportActivityOut {
  items: {
    id: number;
    title: string;
    artist: string;
    cover_url?: string | null;
    status: 'searching' | 'downloading' | 'tagging' | 'importing';
    progress: number;
    provider?: string | null;
    searching: string[];
    file_saved: boolean;
  }[];
  more: number;
}

/** How the reading of a collection goes (`status` «fetching»). */
export interface ImportFetchOut {
  state: 'queued' | 'running' | 'retrying';
  attempt: number;
  max_attempts: number;
  since: string;
  last_error: string | null;
  next_at: string | null;
}

export interface ImportOut {
  id: number;
  fetch?: ImportFetchOut | null;
  source: ImportSource;
  title: string | null;
  status: ImportStatus | string;
  mode: ImportMode;
  account?: string | null;
  has_token: boolean;
  keep_token: boolean;
  can_sync: boolean;
  download_albums: boolean;
  /** sign-in in progress */
  auth?: ImportAuthOut | null;
  error?: string | null;
  stats: ImportStatsOut;
  collections: ImportCollectionOut[];
  destinations: { playlist_id?: string | null; name: string }[];
  created_at: ISODateTime;
  started_at?: ISODateTime | null;
  finished_at?: ISODateTime | null;
}

export interface ImportStartIn {
  collection_ids: number[];
  mode: ImportMode;
  download_albums?: boolean;
  keep_token?: boolean;
  copy_likes?: boolean;
  /** «После переноса»: every transferred track, once the library has it, also gets a ♥ … */
  star?: boolean;
  /** … a place in these playlists … */
  playlist_ids?: string[];
  /** … and these tags */
  tag_ids?: number[];
}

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
export interface TrackAlbumOut {
  album_id: number | null;
  title: string | null;
  can_change: boolean;
}

export interface TrackAlbumChoice {
  album_id: number | null;
  release_id: number | null;
  title: string;
  artist: string;
  year: number | null;
  cover_url: string | null;
  cover_match: boolean;
  in_tracklist: boolean;
}

export interface TrackEditOut {
  track_id: number;
  title: string;
  artist: string;
  catalog_title?: string | null;
  catalog_artist?: string | null;
  renamed: boolean;
  /** a song of a catalog: its artists are the catalog's (renamed on an artist's page); else «Исполнители» changes them */
  from_catalog: boolean;
  last_by?: string | null;
  last_at?: string | null;
  own_cover: boolean;
  cover_url?: string | null;
  /** its album of the library, whose cover can be changed too */
  album_id?: number | null;
  album_title?: string | null;
  has_file: boolean;
  /** who made the beat, where the track's name said so («(prod. by X)»): taken out of the name */
  producer?: string | null;
  /** the other names it is known by — the search reads them (`id` null: the catalog's, which cannot be dropped) */
  names?: AlternateNameOut[];
}

/** A recording of a song: a track of its own, and what it is among the others (`components/Versions.tsx`). */
export interface VersionOut {
  catalog_link?: boolean;
  verified_audio_ref?: string | null;
  track_id: number;
  title: string;
  artist: string;
  album?: string | null;
  duration_s?: number | null;
  /** what it is, in a word: «старая версия», «Deluxe» */
  label?: string | null;
  preferred: boolean;
  cover_url?: string | null;
  ref?: string | null;
  nd_song_id?: string | null;
  codec?: string | null;
  bitrate_kbps?: number | null;
  has_file: boolean;
}

/** The song a track is: every version of it, the preferred one first (one alone: the track is nobody's version). */
export interface VersionLabelOut {
  track_id: number;
  ref?: string | null;
  nd_song_ids: string[];
  source_urls: string[];
  label: string;
}

export interface VersionsOut {
  track_id: number;
  song_id?: number | null;
  title: string;
  versions: VersionOut[];
}

export interface AlternateNameOut {
  id?: number | null;
  name: string;
  source: 'renamed' | 'file' | 'manual' | 'catalog' | string;
}

export type AlbumEditTarget = { album_id: number } | { ref: string };

export interface AlbumEditOut {
  album_id: number | null;
  title: string;
  album_artist: string;
  names: AlternateNameOut[];
  can_edit: boolean;
  /** a release of a catalog: its names are the catalog's (one is chosen, more may be added), its artists too; else
   * every name is put right here and «Исполнители» changes who it is by */
  from_catalog: boolean;
}

/** An artist as the Hub knows them: the one name, the other spellings, the projects linked, and who looks like the
 * same artist under another spelling. `rewriting`: the library is being written in the name just now. */
export interface ArtistCardOut {
  id: number;
  name: string;
  /** `id` null: the name of a namesake — not a spelling of theirs to change */
  names: { id: number | null; name: string; source: string; main: boolean }[];
  /** a namesake: bare text of this name is taken for that artist */
  held_by?: string | null;
  /** the catalog's records of the artist */
  profiles?: string[];
  projects: (ArtistBriefOut & { also: string[] })[];
  suggestions: ArtistBriefOut[];
  /** the name «Наведение порядка» proposes, not answered yet: decided as its proposal is */
  proposed_name?: { proposal_id: number; name: string; why: string; by: 'rule' | 'ai' } | null;
  rewriting?: boolean;
}

export interface ArtistProfileOut {
  ref: string;
  service: string;
  name: string;
  picture_url?: string | null;
  followers?: number | null;
  url?: string | null;
}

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
export interface ArtistBriefOut extends ArtistPickOut {
  ref?: string | null;
  nb_fans?: number | null;
  picture_url?: string | null;
}

export interface ArtistPickOut {
  id: number;
  name: string;
}

export interface ArtistFindOut extends ArtistPickOut {
  picture_url?: string | null;
  sources: ArtistSourceOut[];
  library_tracks: number;
  discography_releases: number;
  discography_tracks?: number | null;
  discography_partial: boolean;
}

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

export interface HealthOut {
  capabilities?: string[];
  ok: boolean;
  navidrome: boolean;
  providers: Record<string, unknown>;
  version: string;
  today?: ISODate | null;
}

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

export interface PlayEventsOut {
  accepted: number;
  duplicates: number;
  rejected: { index: number; event_id?: string | null; detail: string }[];
}

export interface DislikeIn {
  track_id?: number | null;
  ref?: string | null;
  nd_song_id?: string | null;
  artist_ref?: string | null;
  artist?: string | null;
  title?: string | null;
  context?: string | null;
  client?: string;
}

export interface DislikeOut {
  id: number;
  /** the Hub's track, if the Hub knows the song */
  track_id?: number | null;
  ref: string | null;
  nd_song_id: string | null;
  artist_ref: string | null;
  artist: string | null;
  title: string | null;
  source: 'app' | 'pwa' | 'yandex_import' | string;
  created_at: string;
  /** of an artist's mark: everything the artist is known by — every record a catalog keeps of them and every
   * spelling of the name. The mark is of all of it */
  artist_refs?: string[];
  artist_names?: string[];
}

// --- «Микс дня» and the taste ----------------------------------------------------------

export type MixMode = 'normal' | 'favorites' | 'discover';

export interface MixTrackOut extends TrackOut {
  position: number;
  /** the strongest source of the song: favorites, stash, ytm_radio, lastfm_similar… */
  generator: string;
  generator_title: string;
  generators: string[];
  /** familiar to the user or new */
  familiar: boolean;
  score: number;
  /** closeness to the taste by sound; null — not known */
  sim?: number | null;
}

export interface MixOut {
  id: number;
  title: string;
  description: string;
  mode: MixMode;
  mode_title: string;
  created_at: ISODateTime;
  nd_playlist_id?: string | null;
  /** songs in the library already; the rest download quietly */
  ready: number;
  total: number;
  tracks: MixTrackOut[];
  generators: Record<string, unknown>;
}

export interface MixSettingsOut {
  mode: MixMode;
  mix_hour: number;
  timezone: string;
  /** local time */
  next_build_at: ISODateTime;
  nd_playlist_id?: string | null;
  artists: Array<{ ref: string; name: string }>;
}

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
export interface ForYouItem {
  kind: string;
  title: string;
  /** tracks it has now; null: nothing was made yet */
  count: number | null;
  /** a mix or an issue made since the user last opened the list */
  fresh?: boolean;
}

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
export interface ForYouOut {
  kind: string;
  title: string;
  /** the player's context of a list started from here */
  context: string;
  tracks: TrackOut[];
  /** one more thing to say under the name: «скачано 32», «прежний микс» */
  note?: string | null;
  /** the list is being made: ask again this soon (seconds) */
  refresh_s?: number | null;
  /** a top: Navidrome song id -> the listens its rule counted */
  plays?: Record<string, number> | null;
  plays_label?: string | null;
  mix?: { id: number | null; current: boolean; building: boolean; settings: MixSettingsOut; onboarding: boolean } | null;
  weekly?: { issue: number | null; week: string | null; latest: boolean; building: boolean; issues: { id: number; week: string; count: number }[] } | null;
}

export interface MixTodayOut {
  mix: MixOut | null;
  /** a build is queued or running */
  building: boolean;
  settings: MixSettingsOut;
  /** no history, no picked artists and no mix: show «Что вы слушаете?» */
  onboarding: boolean;
}

export interface MixSettingsIn {
  mode?: MixMode;
  mix_hour?: number;
}

/** «Карта»: an artist and those Last.fm holds to be near them, nearest first; `match` 0…1 */
export interface ArtistMapOut {
  center: CatalogArtist;
  around: Array<{ artist: CatalogArtist; match: number }>;
  /** asking for more may give more */
  more?: boolean;
}

export interface TasteOnboardingOut {
  needed: boolean;
  selected: Array<{ ref: string; name: string }>;
  suggestions: CatalogArtist[];
  /** what the suggestions are: those this server listens to, the catalog's chart (a server without music), the search */
  source: 'server' | 'chart' | 'search';
}

// «Моя волна» (hub/API.md «Моя волна»)

/** What a wave starts from («Волна по треку»): one of them. */
export interface WaveSeedIn {
  ref?: string | null;
  nd_song_id?: string | null;
  artist_ref?: string | null;
  nd_artist_id?: string | null;
  by_artist?: boolean;
}

export interface WaveStartIn {
  seed?: WaveSeedIn | null;
  mode?: MixMode | null;
  /** analytics only: where it was started (`home_card`, `catalog_card`, `track_menu`, `artist_menu`, `player`,
   * `artist_page`, `radio`, `search_file`), the client (`pwa`) */
  origin?: WaveOrigin | null;
  client?: string | null;
  restart_of?: string | null;
}

export type WaveOrigin = 'home_card' | 'catalog_card' | 'track_menu' | 'artist_menu' | 'player' | 'artist_page' | 'radio'
  | 'search_file' | 'restart';

export interface WaveNextIn {
  /** the events since the previous call (the same ones go to /api/plays/events: one event_id is stored once) */
  played: PlayEventIn[];
  /** refs of the wave's tracks still ahead in the player, not started: the answer replaces them */
  queued: string[];
}

export interface WaveTrackOut extends TrackOut {
  generator: string;
  generator_title: string;
  familiar: boolean;
  sim?: number | null;
}

// «Умное перемешивание» (hub/API.md «Умное перемешивание»)

export interface SmartStartIn {
  /** `liked` or `playlist:<Navidrome id>` */
  context: string;
  /** the context's songs in its order (a playlist: new ones at the end; «Любимое»: the newest first): a Navidrome
   * song id, or a catalog ref for a ♥ not downloaded yet */
  songs: string[];
  /** the song tapped or playing now: it plays first */
  current?: string | null;
  title?: string | null;
  origin?: string | null;
  client?: string | null;
}

export interface SmartNextIn {
  played: PlayEventIn[];
  /** the own song the player is at */
  at?: string | null;
}

/** A recommendation: it goes right after the own song `after` (an id from `SmartOut.own`). */
export interface SmartRecOut extends WaveTrackOut {
  after: string;
  slot: number;
}

export interface SmartOut {
  session_id: string;
  context: string;
  title?: string | null;
  /** the own songs in the order to play (start only) */
  own: string[];
  recs: SmartRecOut[];
  pending: boolean;
  own_per_rec: number;
  recorded?: PlayEventsOut | null;
}

export interface SmartAddOut {
  ok: boolean;
  /** added to the playlist / downloading and will be added / «Любимое»: the client likes it itself */
  status: 'added' | 'downloading' | 'liked';
  playlist_id?: string | null;
}

export interface WaveOut {
  session_id: string;
  title: string;
  mode: MixMode;
  seed?: { ref?: string; artist_ref?: string; nd_artist_id?: string; artist?: string; title?: string } | null;
  /** up to 5: they replace `queued` */
  tracks: WaveTrackOut[];
  /** sources still answer: an empty `tracks` — ask again in a few seconds */
  pending: boolean;
  recorded?: PlayEventsOut | null;
}

/** A group of «Загрузки» (`GET /api/downloads/overview`): a transfer's downloads, a mix's, the wave's, the better
 * files' — or the user's own («own»). */
export interface DownloadGroupOut {
  key: string;
  origin: 'import' | 'mix' | 'wave' | 'upgrade' | null;
  import_id: number | null;
  source: ImportSource | null;
  title: string | null;
  import_status: string | null;
  now: number;
  review: number;
  done: number;
}

export interface DownloadsOverviewOut {
  now: number;
  review: number;
  done: number;
  groups: DownloadGroupOut[];
}

// --- «Наведение порядка» (hub/app/api/tidy.py) ------------------------------------------------------------------

/** What a proposal may not be asked of its subject twice at a time with (`hub/app/tidy/kinds.py` `section`). */
export type TidyProposalSection = 'names' | 'twins' | 'versions' | 'artists' | 'albums' | 'lyrics' | 'imports';
/** A tab of the page: what the questions are about. */
export type TidyTab = 'artists' | 'albums' | 'tracks' | 'lyrics';

/** What is to be done, within a tab (`kinds.FIXES`): «Названия», «Дубли», «Импорт»… */
export interface TidyFixOut {
  id: string;
  title: string;
  count: number;
  sure: number;
}

export interface TidySectionOut {
  id: TidyTab;
  title: string;
  /** waiting for an answer */
  count: number;
  /** of them, found by a rule or by a sure AI: «Принять уверенные» */
  sure: number;
  fixes: TidyFixOut[];
}

/** How far the look-through going on has got: its step, how much of it is done, what it did by itself so far. */
export interface TidyProgressOut {
  run_id: number;
  started_at: string;
  /** of `steps`, from 1 */
  step: number;
  steps: number;
  key: string;
  title: string;
  step_started_at: string | null;
  done: number;
  /** null: not known */
  total: number | null;
  did: { id: string; title: string; count: number }[];
}

export interface TidyOverviewOut {
  checked_at: string | null;
  running: boolean;
  /** «Проверить сейчас»: the admins */
  can_scan: boolean;
  ai: { state: 'ok' | 'limit' | 'off'; spent_usd: number; limit_usd: number };
  sections: TidySectionOut[];
  /** waiting for an answer */
  total: number;
  /** done by itself in the last seven days, and of it by area */
  done_week: number;
  done_areas: { id: string; title: string; count: number }[];
  /** while a look-through goes */
  progress: TidyProgressOut | null;
  /** texts waiting to be laid against their other sources, in the background */
  reading_texts: number;
}

export type TidyLevel = 'auto' | 'ask' | 'off';

/** «Доверие» of «Наведение порядка». */
export interface TidyTrustOut {
  areas: { id: string; title: string; level: TidyLevel }[];
  can_edit: boolean;
}

/** A look-through and what it did by itself (by kind, still standing). */
export interface TidyRunOut {
  id: number;
  started_at: string;
  finished_at: string | null;
  found: number;
  done: number;
  kinds: Record<string, number>;
}

/** What a page draws of a proposal's subject; which of the keys there are depends on the kind. */
/** A clue of a twin case: an alias in the name, recordings that sound the same, an album of one name. */
export interface TwinClue {
  kind: 'alias' | 'sound' | 'album';
  text: string;
  /** how much it says the two are one: the clues' sum against the bands decides */
  weight: number;
}

/** An album of a twin case as it is now. */
export interface TwinAlbum {
  id: number;
  title: string;
  artist: string;
  tracks: number;
  cover: string | null;
}

/** A track of a twin case: its name, artist and the file that plays. */
export interface TwinTrack {
  id: number;
  title: string;
  artist: string;
  file: string;
}

/** What joining a twin case does to the library as it is now: each album of the one that goes into the album of
 * that name of the one that stays, each recording of both into one track. */
export interface TwinCase {
  albums: { source: TwinAlbum; target: TwinAlbum }[];
  tracks: { gone: TwinTrack; keep: TwinTrack; moves: { liked: boolean; playlists: number; plays: number } }[];
}

export interface TidyShow {
  source_edition?: TidyEdition;
  target_edition?: TidyEdition;
  edition_warning?: string | null;
  attachment?: boolean;
  /** The choice made on a card that offered several ways to resolve a pair. */
  answer?: 'project' | 'duplicate' | 'different_song';
  /** a transfer's match: the service it came from, the song as it named it, the transfer's row */
  source?: string;
  title?: string;
  artist?: string;
  duration_s?: number | null;
  item_id?: number;
  separated_track_id?: number;
  what?: string;
  line?: string | null;
  cover?: string | null;
  album_id?: number | null;
  artist_id?: number | null;
  title_now?: string;
  /** a version: the song's track it is a version of */
  of_title?: string;
  of_artist?: string;
  label?: string;
  /** a double: its file, the one that stays; its album and the other's */
  file?: string;
  album?: string | null;
  keep_title?: string;
  keep_file?: string;
  keep_album?: string | null;
  /** a double: the library track that stays */
  keep_id?: number | null;
  /** «Послушайте»: how alike the two sound, in per cent */
  likeness?: number;
  /** a twin: what tells the two are one person */
  clues?: TwinClue[];
  /** a twin, still open: its albums and tracks as they are now */
  case?: TwinCase;
  /** a double, still open: what of the copy's goes to the track that stays — whether it is in the asker's
   * «Любимое», in how many other playlists it stands, how many times it was listened to */
  moves?: { liked: boolean; playlists: number; plays: number };
  /** a version: the library track it is a version of */
  of_id?: number | null;
  /** an artist joined: who into */
  name?: string;
  into_name?: string;
  into_line?: string;
  /** a text: the lines to drop */
  lines?: string[];
  /** a text: its censored lines and what they become */
  pairs?: { was: string; to: string; source?: string }[];
  coverage?: { fixed: number; total: number };
  evidence?: { line: number; sources: { source: string; variant_id?: number | null }[] }[];
  /** a text: the places of the lines to drop (`lines`), of the censored ones (`pairs`), in the text as it is */
  drop_at?: number[];
  fix_at?: number[];
  /** an artist joined: who into */
  into_id?: number | null;
  /** an artist joined: the small photos of the one that joins and of the one it joins */
  picture?: string | null;
  into_picture?: string | null;
}

interface TidyEdition {
  id: number;
  title: string;
  artist: string;
  source: CatalogSource;
  sources?: string[];
  links?: AlbumEditionOut['links'];
  cover?: string | null;
  tracks: number;
  date?: string | null;
}

export interface TidyProposalOut {
  id: number;
  kind: 'title' | 'cyrillic' | 'version' | 'double' | 'listen' | 'artist' | 'twin' | 'profile' | 'vtail' | 'lyrics' | 'uncensor' | 'import_match' | 'album_edition';
  section: TidyProposalSection;
  /** what it is about: its tab of the page */
  tab: TidyTab;
  /** what is to be done of it: its chip in the tab */
  fix: string;
  subject_type: 'track' | 'album' | 'artist' | 'release';
  subject_id: number;
  was: string;
  to: string;
  show: TidyShow;
  by: 'rule' | 'ai';
  sure: boolean;
  why: string;
  state: 'open' | 'accepted' | 'rejected' | 'reverted';
  decided_at: string | null;
  /** who answered; none with `auto` — it was done by itself */
  decided_by: string | null;
  auto: boolean;
  /** the look-through that did it by itself */
  run_id: number | null;
}

export interface TidyWaitingOut {
  /** spotify: the codes of recordings wanted from it — a line over the releases that wait for them; lyrics: how many
   * texts wait to be read against the other sources of their songs */
  kind: 'artist' | 'track' | 'release' | 'spotify' | 'lyrics';
  id: number;
  title: string;
  artist?: string | null;
  cover?: string | null;
  reason: string;
}

export interface TidyAlbumEvidence {
  id: number;
  title: string;
  artist: string;
  cover?: string | null;
  track_count: number | null;
  editions: (Omit<TidyEdition, 'source' | 'tracks'> & { tracks: number | null })[];
  corrections: (CatalogCorrection & { title: string })[];
}

// --- «Резервные копии» (hub/app/api/backup.py) -----------------------------------------------------------------

export interface BackupOut {
  /** GOOGLE_DRIVE_CLIENT_ID and _SECRET are in the server's .env */
  configured: boolean;
  connected: boolean;
  email: string | null;
  running: boolean;
  last_ok: string | null;
  last_try: string | null;
  error: string | null;
  /** connected, and nothing sent for two days */
  stale: boolean;
  copies: { day: string; size: number }[];
  files_count: number;
  files_size: number;
  drive_used: number | null;
  drive_limit: number | null;
  /** a sign-in waiting for its code to be typed at google.com/device */
  pending: { user_code: string; url: string } | null;
}

// --- the Hub's outside requests (admins: «Прокси и запросы», `hub/app/outbound.py`) ---------------------------

export interface ProxyOut {
  id: number;
  name: string | null;
  protocol: 'http' | 'https' | 'socks5' | 'socks5h';
  host: string;
  port: number;
  login: string | null;
  has_password: boolean;
  ip: string | null;
  country_code: string | null;
  checked_at: string | null;
  check_ok: boolean | null;
  check_error: string | null;
}

export interface ProxiesOut {
  proxies: ProxyOut[];
  services: { service: string; name: string; proxy_id: number | null }[];
  accounts: { id: number; provider: string; account: string | null; owner: string | null; plan: string | null; proxy_id: number | null }[];
}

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

export interface HubVersionOut {
  version: string;
  releases: ReleaseOut[];
}

export interface AboutOut {
  version: string;
  commit: string | null;
  built_at: string | null;
  role: string;
  components: { name: string; version: string | null }[];
}

/** What is behind of what the Hub is built of: the libraries and the Hub itself (`app.updates`). */
export interface UpdatesOut {
  checked_at: string | null;
  outdated: { name: string; installed: string; latest: string; why: string }[];
}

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
export interface ServiceStateOut {
  key: string;
  name: string;
  state: CheckState;
  /** the last 14 days, the oldest first */
  nights: ('ok' | 'flaky' | 'broken' | 'none')[];
  checks: ServiceCheckOut[];
}
export interface ServiceChecksOut {
  checked_at: string | null;
  took_s: number | null;
  running: boolean;
  /** services broken or answering otherwise: the count by the menu's line */
  attention: number;
  services: ServiceStateOut[];
}

export type SearchArtistOut = CatalogArtist & { found_in: string[]; hidden?: 'hidden' | 'empty' | null };

/** An artist profile hidden from the search by hand («Скрытое»). */
export interface HiddenArtistOut {
  ref: string;
  name: string;
  picture_url?: string | null;
  hidden_at: string;
}

/** An artist picked in «Исполнители»: one the Hub has (`id`), or a new name. */
export interface ArtistPick {
  id?: number | null;
  name: string;
}

export interface AlbumArtistsOut {
  album_id: number;
  title: string;
  artists: { id: number; name: string }[];
  /** of its tracks, those by the album's artists: they follow when «И у треков альбома» */
  tracks: number;
}

export interface TrackArtistsOut {
  track_id: number;
  title: string;
  album_title?: string | null;
  artists: { id: number; name: string }[];
  /** the guests: after «feat.» */
  feat: { id: number; name: string }[];
  /** a song of a catalog: the catalog's artists — kept, first; others may be added beside them */
  fixed: number[];
}

/** A picture an album or a track has been met with: where (the places of one picture), how large; ★ the main one. */
export interface CoverVariantOut {
  id: number;
  url: string;
  width: number;
  height: number;
  size: number;
  sources: { source: string; release?: string | null }[];
  main: boolean;
}

export interface CoversOut {
  variants: CoverVariantOut[];
  /** of a track: its album, whose picture it shows with no main one of its own («Как у альбома») */
  album_id?: number | null;
  album_cover_url?: string | null;
  follows_album: boolean;
}
