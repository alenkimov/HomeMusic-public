import { Suspense } from 'react';
import { lazyNamed } from './ErrorBoundary';
import { useBackDismiss } from '../lib/backDismiss';
import { Notices } from './Notices';
import { useDialog } from '../lib/ui';
import { Button } from './ui';
import { ServiceText } from './ServiceBadge';
import { useDragAction, type DragKind } from '../lib/dragAction';
import { tracksWord } from '../lib/format';
import { closePlaylistsSheet, usePlaylistsSheet } from '../lib/playlistsSheet';
import { TrackMenuHost } from './TrackMenu';
import { closeAndroidUpdate } from '../lib/androidUpdate';
import { closeCoverPicker, useCoverPicker } from '../lib/coverPicker';
import { closeEqualizer, useEqualizerOpen } from '../lib/equalizer';
import { closeFindFile, useFindFile } from '../lib/findFile';
import { closeMusicVideo, useMusicVideoTarget } from '../lib/musicVideo';
import { closePlaylistMenu, usePlaylistMenu } from '../lib/playlistMenu';
import { closeReportTrack, useReportTrack } from '../lib/reportTrack';
import { closeTrackMenu } from '../lib/trackMenu';
import { closeShare, useShare } from '../lib/shareTrack';
import { closePlaylistShare, usePlaylistShare } from '../lib/sharePlaylist';
import { closeTagsSheet, useTagsSheet } from '../lib/tags';
import { closeTelegramSetup, useTelegramSetup } from '../lib/telegram';
import { closeTrackEdit, useTrackEdit } from '../lib/trackEdit';
import { closeVersions, useVersions } from '../lib/versions';

// Modal editors and rare sheets are code-split and only loaded/mounted when opened.
const LazyTrackEdit = lazyNamed(() => import('./TrackEdit'), 'TrackEdit');
const LazyCoverPicker = lazyNamed(() => import('./CoverPicker'), 'CoverPicker');
const LazyFindFile = lazyNamed(() => import('./FindFile'), 'FindFile');
const LazyVersions = lazyNamed(() => import('./Versions'), 'Versions');
const LazyShareSheet = lazyNamed(() => import('./ShareSheet'), 'ShareSheet');
const LazySharePlaylistSheet = lazyNamed(() => import('./SharePlaylistSheet'), 'SharePlaylistSheet');
const LazyTagsSheet = lazyNamed(() => import('./Tags'), 'TagsSheet');
const LazyTelegramSetup = lazyNamed(() => import('./TelegramSetup'), 'TelegramSetup');
const LazyBulkPlaylists = lazyNamed(() => import('./PlaylistsButton'), 'BulkPlaylists');
const LazyPlaylistMenu = lazyNamed(() => import('./PlaylistMenu'), 'PlaylistMenu');
const LazyEqualizerSheet = lazyNamed(() => import('./EqualizerSheet'), 'EqualizerSheet');
const LazyReportModal = lazyNamed(() => import('./ReportModal'), 'ReportModal');
const LazyMusicVideoModal = lazyNamed(() => import('./MusicVideoModal'), 'MusicVideoModal');

export function closeAccountOverlays() {
  closeAndroidUpdate();
  closeCoverPicker();
  closeEqualizer();
  closeFindFile();
  closeMusicVideo();
  closePlaylistMenu();
  closeReportTrack();
  closeTrackMenu();
  closePlaylistsSheet();
  closeShare();
  closePlaylistShare();
  closeTagsSheet();
  closeTelegramSetup();
  closeTrackEdit();
  closeVersions();
}

function PlaylistMenuHost() {
  return usePlaylistMenu() ? <Suspense fallback={null}><LazyPlaylistMenu /></Suspense> : null;
}

function TagsSheetHost() {
  return useTagsSheet() ? <Suspense fallback={null}><LazyTagsSheet /></Suspense> : null;
}

function TrackEditHost() {
  return useTrackEdit() ? <Suspense fallback={null}><LazyTrackEdit /></Suspense> : null;
}

function CoverPickerHost() {
  return useCoverPicker() ? <Suspense fallback={null}><LazyCoverPicker /></Suspense> : null;
}

function FindFileHost() {
  return useFindFile() ? <Suspense fallback={null}><LazyFindFile /></Suspense> : null;
}

function VersionsHost() {
  return useVersions() ? <Suspense fallback={null}><LazyVersions /></Suspense> : null;
}

function TelegramSetupHost() {
  return useTelegramSetup().open ? <Suspense fallback={null}><LazyTelegramSetup /></Suspense> : null;
}

function ShareSheetHost() {
  return useShare().length > 0 ? <Suspense fallback={null}><LazyShareSheet /></Suspense> : null;
}

function SharePlaylistSheetHost() {
  return usePlaylistShare() ? <Suspense fallback={null}><LazySharePlaylistSheet /></Suspense> : null;
}

function EqualizerSheetHost() {
  return useEqualizerOpen() ? <Suspense fallback={null}><LazyEqualizerSheet /></Suspense> : null;
}

function ReportModalHost() {
  const target = useReportTrack();
  return target ? <Suspense fallback={null}><LazyReportModal key={`${target.track_id}:${target.defaultReason ?? ''}`} /></Suspense> : null;
}

function MusicVideoModalHost() {
  const target = useMusicVideoTarget();
  return target ? <Suspense fallback={null}><LazyMusicVideoModal /></Suspense> : null;
}

export function Overlays() {
  const dialog = useDialog();
  useBackDismiss(!!dialog, () => dialog?.resolve(false));  // «назад» is «Отмена»
  return (
    <>
      <Notices />
      <DragActionHint />
      <TagsSheetHost />
      <PlaylistMenuHost />
      <TrackMenuHost />
      <TrackEditHost />
      <CoverPickerHost />
      <FindFileHost />
      <VersionsHost />
      <TelegramSetupHost />
      <ShareSheetHost />
      <SharePlaylistSheetHost />
      <EqualizerSheetHost />
      <ReportModalHost />
      <MusicVideoModalHost />
      <PlaylistsSheet />

      {dialog && (
        <div className="fixed inset-0 z-[70] flex items-center justify-center p-5" role="alertdialog" aria-modal="true" aria-labelledby="hm-dialog-title">
          <button type="button" aria-label="Отмена" className="absolute inset-0 bg-black/70" onClick={() => dialog.resolve(false)} />
          <div className="anim-up relative w-full max-w-sm rounded-2xl bg-surface p-5">
            <h2 id="hm-dialog-title" className="text-lg font-bold">
              {dialog.services ? <ServiceText text={dialog.title} /> : dialog.title}
            </h2>
            {dialog.body && <p className="mt-2 whitespace-pre-line text-sm text-muted">{dialog.services ? <ServiceText text={dialog.body} /> : dialog.body}</p>}
            <div className="mt-5 flex justify-end gap-2">
              <Button variant="ghost" onClick={() => dialog.resolve(false)}>
                {dialog.cancelLabel}
              </Button>
              <Button variant={dialog.danger === 'solid' ? 'danger-solid' : dialog.danger ? 'danger' : 'primary'} onClick={() => dialog.resolve(true)} autoFocus>
                {dialog.okLabel}
              </Button>
            </div>
          </div>
        </div>
      )}
    </>
  );
}

/** «В плейлисты» of the rows a drag passed (`lib/playlistsSheet.ts`). */
function PlaylistsSheet() {
  const tracks = usePlaylistsSheet();
  if (!tracks.length) return null;
  return (
    <Suspense fallback={null}>
      <LazyBulkPlaylists key={tracks.map((t) => t.ref).join('|')} tracks={tracks} onClose={closePlaylistsSheet} />
    </Suspense>
  );
}

const DRAG_VERB: Record<DragKind, string> = { like: 'добавить в «Любимое»', lists: 'открыть плейлисты', queue: 'добавить в очередь', unqueue: 'убрать из очереди', share: 'поделиться', tags: 'поставить теги' };

/** While a row's button is dragged over other rows: what letting go will do, and how to call it off. */
function DragActionHint() {
  const drag = useDragAction();
  if (!drag) return null;
  return (
    <div className="pointer-events-none fixed inset-x-0 bottom-[calc(var(--tabbar-h)+var(--player-h,0px)+16px+env(safe-area-inset-bottom))] z-50 flex justify-center px-3" role="status">
      <div className="rounded-full border border-line bg-raised px-4 py-2 text-sm shadow-2xl">
        Отпустите, чтобы {DRAG_VERB[drag.kind]}: <span className="font-semibold">{tracksWord(drag.count)}</span>
        <span className="text-muted"> · Esc — отмена</span>
      </div>
    </div>
  );
}
