import { useBackDismiss } from '../lib/backDismiss';
import { useListen } from '../lib/listen';
import { dismissToast, inlineNotice, useDialog, useToasts } from '../lib/ui';
import { TrackEdit } from './TrackEdit';
import { CoverPicker } from './CoverPicker';
import { navigate } from '../lib/router';
import { Button, cx } from './ui';
import { Icon } from './Icon';
import { ServiceText } from './ServiceBadge';
import { useDragAction, type DragKind } from '../lib/dragAction';
import { tracksWord } from '../lib/format';
import { closePlaylistsSheet, usePlaylistsSheet } from '../lib/playlistsSheet';
import { BulkPlaylists } from './PlaylistsButton';
import { FindFile } from './FindFile';
import { Versions } from './Versions';
import { ShareSheet } from './ShareSheet';
import { PlaylistMenu } from './PlaylistMenu';
import { TrackMenuHost } from './TrackMenu';
import { TagsSheet } from './Tags';
import { TelegramSetup } from './TelegramSetup';
import { closeAndroidUpdate } from '../lib/androidUpdate';
import { closeCoverPicker } from '../lib/coverPicker';
import { closeFindFile } from '../lib/findFile';
import { closePlaylistMenu } from '../lib/playlistMenu';
import { closeTrackMenu } from '../lib/trackMenu';
import { closeShare } from '../lib/shareTrack';
import { closeTagsSheet } from '../lib/tags';
import { closeTelegramSetup } from '../lib/telegram';
import { closeTrackEdit } from '../lib/trackEdit';
import { closeVersions } from '../lib/versions';

export function closeAccountOverlays() {
  closeAndroidUpdate();
  closeCoverPicker();
  closeFindFile();
  closePlaylistMenu();
  closeTrackMenu();
  closePlaylistsSheet();
  closeShare();
  closeTagsSheet();
  closeTelegramSetup();
  closeTrackEdit();
  closeVersions();
}

/** Short confirmations use the player's existing status line when available. */
export function Overlays({ playerVisible = false }: { playerVisible?: boolean }) {
  const hasTrack = useListen((s) => !!s.track);
  const toasts = useToasts().filter((t) => !(playerVisible && hasTrack && inlineNotice(t)));
  const dialog = useDialog();
  useBackDismiss(!!dialog, () => dialog?.resolve(false));  // «назад» is «Отмена»
  return (
    <>
      <div className="pointer-events-none fixed inset-x-0 bottom-[calc(var(--tabbar-h)+var(--player-h,0px)+12px+env(safe-area-inset-bottom))] z-[60] flex flex-col items-center gap-2 px-3" aria-live="polite">
        {toasts.map((t) => (
          <div
            key={t.id}
            className={cx(
              'anim-up flex items-center gap-2 rounded-lg px-3 text-sm bg-raised text-fg',
              inlineNotice(t) ? 'max-w-sm py-2' : 'pointer-events-auto w-full max-w-sm',
              t.kind === 'error' && 'border-l-2 border-danger',
            )}
            role={t.kind === 'error' ? 'alert' : 'status'}
          >
            <Icon name={t.kind === 'error' ? 'alert' : t.kind === 'success' ? 'check' : 'bell'} size={18} className="shrink-0" />
            <span className="max-h-24 min-w-0 flex-1 overflow-y-auto">{t.kind === 'error' || t.services ? <ServiceText text={t.text} /> : t.text}</span>
            {t.link && (
              <button
                type="button"
                className="min-h-11 shrink-0 font-semibold text-accent"
                onClick={() => {
                  dismissToast(t.id);
                  if (t.link!.run) t.link!.run();
                  else if (t.link!.to) navigate(t.link!.to);
                }}
              >
                {t.link.label}
              </button>
            )}
            {!inlineNotice(t) && <button type="button" aria-label="Скрыть" className="grid size-11 shrink-0 place-items-center text-muted" onClick={() => dismissToast(t.id)}>
              <Icon name="x" size={16} />
            </button>}
          </div>
        ))}
      </div>

      <DragActionHint />
      <TagsSheet />
      <PlaylistMenu />
      <TrackMenuHost />
      <TrackEdit />
      <CoverPicker />
      <FindFile />
      <Versions />
      <TelegramSetup />
      <ShareSheet />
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
  return <BulkPlaylists key={tracks.map((t) => t.ref).join('|')} tracks={tracks} onClose={closePlaylistsSheet} />;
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
