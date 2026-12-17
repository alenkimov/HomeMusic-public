import { useRef, useState, type ChangeEvent, type FormEvent } from 'react';
import { api } from '../api/client';
import type { PlaylistOut, UserProfileOut } from '../api/types';
import { TasteEuler } from '../components/TasteEuler';
import { Badge, Button, Cover, ErrorState, IconButton, PageHeader, ProgressBar, Sheet, SkeletonRows, cx } from '../components/ui';
import { tracksWord } from '../lib/format';
import { imageUrl } from '../lib/img';
import { ROLE_LABELS } from '../lib/permissions';
import { useHubQuery } from '../lib/query';
import { qk } from '../lib/queryKeys';
import { Link, navigate } from '../lib/router';
import { useSession } from '../lib/session';
import { attempt } from '../lib/ui';

function bannerGradient(username: string): string {
  let h = 0;
  for (let i = 0; i < username.length; i++) h = (h * 31 + username.charCodeAt(i)) % 360;
  const h2 = (h + 48) % 360;
  return `linear-gradient(135deg, hsl(${h} 45% 24%) 0%, hsl(${h2} 50% 15%) 100%)`;
}

export function UserProfilePage({ id }: { id: number | 'me' }) {
  const { me, refresh: refreshSession } = useSession();
  const res = useHubQuery({
    queryKey: qk.social.profile(id),
    queryFn: (s) => api.userProfile(id, s),
  });
  const [editing, setEditing] = useState(false);
  const [savingPl, setSavingPl] = useState<string | null>(null);
  const u = res.data;

  const toggleSavePlaylist = async (p: PlaylistOut) => {
    setSavingPl(p.id);
    const wasSaved = Boolean(p.saved);
    const ok = await attempt(
      () => (wasSaved ? api.playlistUnsave(p.id) : api.playlistSave(p.id)),
      wasSaved ? 'Убрано из вашей медиатеки' : 'Плейлист сохранён в медиатеку',
    );
    setSavingPl(null);
    if (ok) {
      res.setData((prev) =>
        prev
          ? {
              ...prev,
              playlists: prev.playlists.map((item) => (item.id === p.id ? { ...item, saved: !wasSaved } : item)),
            }
          : prev,
      );
    }
  };

  return (
    <div className="mx-auto max-w-3xl pb-10">
      <PageHeader
        title={u?.username ?? 'Профиль'}
        back="/users"
        right={
          u?.is_me ? (
            <Button small variant="outline" icon="edit" onClick={() => setEditing(true)} className="mr-2">
              Редактировать
            </Button>
          ) : u ? (
            <Button small variant="ghost" icon="nodes" onClick={() => navigate('/community/map')} className="mr-2">
              Карта
            </Button>
          ) : undefined
        }
      />

      {res.loading && !u ? (
        <SkeletonRows n={5} />
      ) : res.error || !u ? (
        <ErrorState text={res.error ?? 'Профиль не найден'} onRetry={() => res.reload()} />
      ) : (
        <div className="space-y-6 px-4 pt-2">
          {/* Discord + Spotify inspired Profile Hero */}
          <section className="overflow-hidden rounded-3xl bg-surface">
            <div
              className="relative h-36 w-full bg-cover bg-center sm:h-44"
              style={u.banner_url ? { backgroundImage: `url(${imageUrl(u.banner_url)})` } : { background: bannerGradient(u.username) }}
            >
              <div className="absolute inset-0 bg-gradient-to-t from-black/50 via-transparent to-transparent" />
            </div>

            <div className="relative px-5 pb-5">
              <div className="-mt-11 flex items-end justify-between gap-3">
                <div className="relative">
                  {u.avatar_url ? (
                    <img
                      src={imageUrl(u.avatar_url)}
                      alt={u.username}
                      className="h-[88px] w-[88px] rounded-full border-4 border-surface bg-raised object-cover shadow-lg"
                    />
                  ) : (
                    <span className="flex h-[88px] w-[88px] items-center justify-center rounded-full border-4 border-surface bg-accent text-3xl font-bold uppercase text-on-accent shadow-lg">
                      {u.username.slice(0, 1)}
                    </span>
                  )}
                  {u.online && (
                    <span
                      className="absolute bottom-1 right-1 h-4 w-4 rounded-full border-[3px] border-surface bg-accent"
                      aria-label="в сети"
                    />
                  )}
                </div>

                {u.is_me && (
                  <Button small variant="ghost" icon="sliders" onClick={() => setEditing(true)}>
                    Настроить профиль
                  </Button>
                )}
              </div>

              <div className="mt-3">
                <div className="flex flex-wrap items-center gap-2">
                  <h1 className="text-xl font-bold tracking-tight">{u.username}</h1>
                  {u.role !== 'user' && (
                    <Badge solid={u.role === 'admin'} tone={u.role === 'admin' ? 'accent' : 'muted'}>
                      {ROLE_LABELS[u.role]}
                    </Badge>
                  )}
                </div>
                <p className={cx('mt-0.5 text-xs', u.online ? 'font-medium text-accent' : 'text-muted')}>
                  {u.last_seen_label}
                </p>
                {u.bio && <p className="mt-2.5 whitespace-pre-line text-sm text-fg/90">{u.bio}</p>}
              </div>
            </div>
          </section>

          {/* Euler / Venn Compatibility when viewing another user */}
          {!u.is_me && u.compatibility && (
            <TasteEuler
              compat={u.compatibility}
              myName={me.username}
              myAvatar={me.avatar_url}
              theirName={u.username}
              theirAvatar={u.avatar_url}
            />
          )}

          {/* Listening stats */}
          {u.stats ? (
            <section className="rounded-3xl bg-surface p-4 sm:p-5">
              <div className="flex items-center justify-between">
                <h2 className="text-base font-bold tracking-tight">Музыкальная статистика</h2>
                {u.is_me && (
                  <Link to="/stats" className="text-xs font-semibold text-accent hover:underline">
                    Подробная →
                  </Link>
                )}
              </div>
              <div className="mt-3 grid grid-cols-3 gap-2 text-center">
                <div className="rounded-2xl bg-raised px-2 py-3">
                  <div className="text-lg font-bold tabular-nums">{u.stats.plays_count.toLocaleString('ru-RU')}</div>
                  <div className="text-[11px] text-muted">прослушиваний</div>
                </div>
                <div className="rounded-2xl bg-raised px-2 py-3">
                  <div className="text-lg font-bold tabular-nums">{u.stats.hours_listened} ч</div>
                  <div className="text-[11px] text-muted">за год</div>
                </div>
                <div className="rounded-2xl bg-raised px-2 py-3">
                  <div className="text-lg font-bold tabular-nums">{u.stats.liked_count.toLocaleString('ru-RU')}</div>
                  <div className="text-[11px] text-muted">♥ любимых</div>
                </div>
              </div>

              {u.stats.top_genres.length > 0 && (
                <div className="mt-3.5 flex flex-wrap gap-1.5">
                  {u.stats.top_genres.map((g) => (
                    <span key={g} className="rounded-full bg-raised px-2.5 py-1 text-xs text-muted">
                      {g}
                    </span>
                  ))}
                </div>
              )}

              {u.stats.top_artists.length > 0 && (
                <div className="mt-4">
                  <div className="mb-2 text-xs font-semibold uppercase tracking-wider text-muted">Любимые исполнители</div>
                  <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
                    {u.stats.top_artists.map((a) => (
                      <button
                        key={a.id}
                        type="button"
                        onClick={() => navigate(`/artist-named/${encodeURIComponent(a.name)}`)}
                        className="flex items-center gap-2 rounded-xl bg-raised/70 p-2 text-left transition hover:bg-raised"
                      >
                        {a.photo_url ? (
                          <img src={imageUrl(a.photo_url)} alt="" className="h-9 w-9 shrink-0 rounded-full object-cover" />
                        ) : (
                          <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-full bg-fg/10 text-xs font-bold">
                            {a.name.slice(0, 1)}
                          </span>
                        )}
                        <span className="min-w-0 truncate text-xs font-medium">{a.name}</span>
                      </button>
                    ))}
                  </div>
                </div>
              )}
            </section>
          ) : !u.is_me ? (
            <div className="rounded-2xl bg-surface px-4 py-3 text-xs text-muted">
              Пользователь скрыл свою статистику.
            </div>
          ) : null}

          {/* Playlists shelf */}
          {(u.is_me || u.show_playlists) && (
            <section className="rounded-3xl bg-surface p-4 sm:p-5">
              <div className="mb-3 flex items-center justify-between">
                <h2 className="text-base font-bold tracking-tight">
                  {u.is_me ? 'Мои плейлисты' : 'Публичные плейлисты'}
                </h2>
                <span className="text-xs text-muted">{u.playlists.length}</span>
              </div>
              {u.playlists.length === 0 ? (
                <p className="text-sm text-muted">
                  {u.is_me ? 'У вас пока нет плейлистов.' : 'У пользователя пока нет публичных плейлистов.'}
                </p>
              ) : (
                <ul className="grid gap-2.5 sm:grid-cols-2">
                  {u.playlists.map((p) => (
                    <li
                      key={p.id}
                      className="flex items-center gap-3 rounded-2xl bg-raised/70 p-2.5 transition hover:bg-raised"
                    >
                      <Link to={`/playlist/${p.id}`} className="flex min-w-0 flex-1 items-center gap-3">
                        <Cover src={p.cover_url ?? null} size={52} icon="playlist" />
                        <span className="min-w-0 flex-1">
                          <span className="flex items-center gap-1.5">
                            <span className="truncate text-sm font-semibold">{p.name}</span>
                            {u.is_me && p.is_public === false && (
                              <span className="shrink-0 rounded bg-fg/10 px-1.5 py-0.5 text-[10px] text-muted">скрыт</span>
                            )}
                          </span>
                          <span className="block truncate text-xs text-muted">
                            {tracksWord(p.song_count + (p.pending_count ?? 0))}
                          </span>
                        </span>
                      </Link>
                      {!u.is_me && (
                        <IconButton
                          icon="heart"
                          size={18}
                          filled={Boolean(p.saved)}
                          busy={savingPl === p.id}
                          label={p.saved ? 'Убрать плейлист из медиатеки' : 'Сохранить плейлист в медиатеку'}
                          onClick={() => void toggleSavePlaylist(p)}
                          className={p.saved ? '!text-accent' : 'text-muted hover:text-fg'}
                        />
                      )}
                    </li>
                  ))}
                </ul>
              )}
            </section>
          )}

          {/* Own quota card */}
          {u.is_me && u.quotas && (
            <section className="rounded-3xl bg-surface p-4 sm:p-5">
              <h2 className="text-base font-bold tracking-tight">Мои лимиты</h2>
              <p className="mt-0.5 text-xs text-muted">
                Треки, которые уже есть на сервере, не тратят ваш лимит скачиваний.
              </p>
              <div className="mt-3 space-y-2.5 text-xs">
                <QuotaLine label="Треков в коллекции" used={u.quotas.tracks_used} limit={u.quotas.tracks_limit} unit="треков" />
                <QuotaLine label="Скачано новых файлов" used={u.quotas.download_gb_used} limit={u.quotas.download_gb_limit} unit="ГБ" />
                <QuotaLine label="Загружено своих файлов" used={u.quotas.upload_gb_used} limit={u.quotas.upload_gb_limit} unit="ГБ" />
              </div>
            </section>
          )}
        </div>
      )}

      {editing && u && (
        <EditProfileSheet
          u={u}
          onClose={() => setEditing(false)}
          onSaved={(next) => {
            res.setData(next);
            void refreshSession();
          }}
        />
      )}
    </div>
  );
}

function QuotaLine({ label, used, limit, unit }: { label: string; used: number; limit: number; unit: string }) {
  const ratio = limit > 0 ? Math.min(1, used / limit) : 0;
  return (
    <div>
      <div className="flex justify-between gap-2">
        <span className="text-muted">{label}</span>
        <span className="tabular-nums font-medium">
          {used} {limit > 0 ? `/ ${limit} ${unit}` : `${unit} · безлимит`}
        </span>
      </div>
      {limit > 0 && <ProgressBar value={ratio} className="mt-1" label={label} />}
    </div>
  );
}

function EditProfileSheet({
  u,
  onClose,
  onSaved,
}: {
  u: UserProfileOut;
  onClose: () => void;
  onSaved: (next: UserProfileOut) => void;
}) {
  const [bio, setBio] = useState(u.bio ?? '');
  const [showStats, setShowStats] = useState(u.privacy?.show_stats ?? true);
  const [showPlaylists, setShowPlaylists] = useState(u.privacy?.show_playlists ?? true);
  const [showOnline, setShowOnline] = useState(u.privacy?.show_online ?? true);
  const [busy, setBusy] = useState(false);
  const [imgBusy, setImgBusy] = useState<'avatar' | 'banner' | null>(null);
  const avatarInput = useRef<HTMLInputElement>(null);
  const bannerInput = useRef<HTMLInputElement>(null);

  const onFile = async (kind: 'avatar' | 'banner', e: ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    e.target.value = '';
    if (!file) return;
    setImgBusy(kind);
    const updated = await attempt(
      () => (kind === 'avatar' ? api.uploadAvatar(file) : api.uploadBanner(file)),
      kind === 'avatar' ? 'Аватар обновлён' : 'Баннер обновлён',
    );
    setImgBusy(null);
    if (updated) onSaved(updated);
  };

  const removeImage = async (kind: 'avatar' | 'banner') => {
    setImgBusy(kind);
    const ok = await attempt(
      () => (kind === 'avatar' ? api.deleteAvatar() : api.deleteBanner()),
      kind === 'avatar' ? 'Аватар удалён' : 'Баннер удалён',
    );
    setImgBusy(null);
    if (ok) {
      onSaved({
        ...u,
        avatar_url: kind === 'avatar' ? null : u.avatar_url,
        banner_url: kind === 'banner' ? null : u.banner_url,
      });
    }
  };

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    const updated = await attempt(
      () => api.updateProfile({
        bio: bio.trim(),
        show_stats: showStats,
        show_playlists: showPlaylists,
        show_online: showOnline,
      }),
      'Профиль сохранён',
    );
    setBusy(false);
    if (updated) {
      onSaved(updated);
      onClose();
    }
  };

  return (
    <Sheet open onClose={onClose} title="Настройки профиля">
      <form onSubmit={submit} className="space-y-4 pb-2">
        <div className="grid grid-cols-2 gap-2.5">
          <div className="space-y-1.5 rounded-2xl bg-raised p-3">
            <div className="text-xs font-semibold">Аватар</div>
            <div className="flex items-center gap-2">
              <Button small variant="outline" busy={imgBusy === 'avatar'} onClick={() => avatarInput.current?.click()}>
                Загрузить
              </Button>
              {u.avatar_url && (
                <IconButton icon="trash" size={16} label="Удалить аватар" onClick={() => void removeImage('avatar')} />
              )}
            </div>
            <input ref={avatarInput} type="file" accept="image/*" className="hidden" onChange={(e) => void onFile('avatar', e)} />
          </div>
          <div className="space-y-1.5 rounded-2xl bg-raised p-3">
            <div className="text-xs font-semibold">Баннер</div>
            <div className="flex items-center gap-2">
              <Button small variant="outline" busy={imgBusy === 'banner'} onClick={() => bannerInput.current?.click()}>
                Загрузить
              </Button>
              {u.banner_url && (
                <IconButton icon="trash" size={16} label="Удалить баннер" onClick={() => void removeImage('banner')} />
              )}
            </div>
            <input ref={bannerInput} type="file" accept="image/*" className="hidden" onChange={(e) => void onFile('banner', e)} />
          </div>
        </div>

        <div>
          <label className="label" htmlFor="hm-profile-bio">
            О себе
          </label>
          <textarea
            id="hm-profile-bio"
            className="input min-h-[76px] resize-none py-2.5"
            placeholder="Любимые жанры, настроение, пара слов…"
            maxLength={280}
            value={bio}
            onChange={(e) => setBio(e.target.value)}
          />
          <div className="mt-1 text-right text-[11px] text-dim">{bio.length}/280</div>
        </div>

        <div className="space-y-1 rounded-2xl bg-raised px-3.5 py-1.5">
          <PrivacySwitch label="Показывать статистику" sub="Прослушивания, часы и любимые артисты" checked={showStats} onChange={setShowStats} />
          <PrivacySwitch label="Показывать плейлисты" sub="Публичные плейлисты видны другим в профиле" checked={showPlaylists} onChange={setShowPlaylists} />
          <PrivacySwitch label="Показывать статус «в сети»" sub="Когда вы последний раз заходили" checked={showOnline} onChange={setShowOnline} />
        </div>

        <div className="flex justify-end gap-2">
          <Button type="button" variant="ghost" onClick={onClose}>
            Отмена
          </Button>
          <Button type="submit" variant="primary" busy={busy}>
            Сохранить
          </Button>
        </div>
      </form>
    </Sheet>
  );
}

function PrivacySwitch({ label, sub, checked, onChange }: { label: string; sub: string; checked: boolean; onChange: (v: boolean) => void }) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      onClick={() => onChange(!checked)}
      className="flex w-full items-center gap-3 border-b border-line/40 py-2.5 text-left last:border-0"
    >
      <span className="min-w-0 flex-1">
        <span className="block text-sm font-medium">{label}</span>
        <span className="block text-xs text-muted">{sub}</span>
      </span>
      <span className={cx('relative h-6 w-10 shrink-0 rounded-full transition-colors', checked ? 'bg-accent' : 'bg-fg/20')}>
        <span className={cx('absolute top-0.5 h-5 w-5 rounded-full bg-bg transition-[left]', checked ? 'left-[18px]' : 'left-0.5')} />
      </span>
    </button>
  );
}
