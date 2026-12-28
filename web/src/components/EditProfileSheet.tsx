import { useRef, useState, type ChangeEvent, type FormEvent } from 'react';
import { api } from '../api/client';
import type { UserProfileOut } from '../api/types';
import { attempt } from '../lib/ui';
import { Button, IconButton, Sheet, cx } from './ui';

export function EditProfileSheet({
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

  const hasCustomAvatar = Boolean(u.avatar_url && !u.avatar_url.includes('v=tg_'));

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
      const fresh = await api.userProfile('me').catch((e) => {
        console.debug('profile reload after image delete failed', e);
        return null;
      });
      onSaved(
        fresh ?? {
          ...u,
          avatar_url: kind === 'avatar' ? null : u.avatar_url,
          banner_url: kind === 'banner' ? null : u.banner_url,
        },
      );
    }
  };

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    const updated = await attempt(
      () =>
        api.updateProfile({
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
              {hasCustomAvatar && (
                <IconButton icon="trash" size={16} label="Удалить свой аватар" onClick={() => void removeImage('avatar')} />
              )}
            </div>
            {!hasCustomAvatar && u.avatar_url && (
              <div className="text-[11px] text-muted">По умолчанию из Telegram</div>
            )}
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

        <div className="divide-y divide-line/40 rounded-2xl bg-raised px-3.5 py-1">
          <PrivacySwitch
            label="Показывать статистику"
            sub="Прослушивания, часы и любимые артисты"
            checked={showStats}
            onChange={setShowStats}
          />
          <PrivacySwitch
            label="Показывать плейлисты"
            sub="Публичные плейлисты видны другим в профиле"
            checked={showPlaylists}
            onChange={setShowPlaylists}
          />
          <PrivacySwitch
            label="Показывать статус «в сети»"
            sub="Когда вы последний раз заходили"
            checked={showOnline}
            onChange={setShowOnline}
          />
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

function PrivacySwitch({
  label,
  sub,
  checked,
  onChange,
}: {
  label: string;
  sub: string;
  checked: boolean;
  onChange: (v: boolean) => void;
}) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      onClick={() => onChange(!checked)}
      className="flex w-full items-center gap-3 py-2.5 text-left"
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
