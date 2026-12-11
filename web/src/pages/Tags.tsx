import { useMemo, useState } from 'react';
import { api } from '../api/client';
import { Icon } from '../components/Icon';
import { GenreSourceFilter } from '../components/GenreSources';
import { EditTagSheet, TagEmojiPicker, usedEmojiMap } from '../components/TagEditor';
import { Button, ErrorState, IconButton, Loading, PageHeader } from '../components/ui';
import { tracksWord } from '../lib/format';
import { useHubQuery } from '../lib/query';
import { qk } from '../lib/queryKeys';
import { Link } from '../lib/router';
import { UNTAGGED, filterWords, genreSourcesFor, selectionsChanged, setTagsData, tagEmojiKey, useGenreSources, useTags, type GenreSource, type Tag } from '../lib/tags';
import { attempt, confirmDialog } from '../lib/ui';

const GROUP_NOTE: Record<string, string> = {
  lang: 'ставит Хаб автоматически — по тексту и анализу вокала',
  genre: 'канонические жанры из музыкальных сервисов',
  context: 'саундтреки, аниме, игры, регионы, акустика, концерты — из сервисов и анализа звучания',
  mood: 'настроение трека — по тегам слушателей и анализу звучания на GPU',
  own: 'ваши личные теги — видны только вам',
};
const SCOPE: Record<string, string> = { liked: 'Любимое', library: 'Вся библиотека' };

/** «Теги» (`/tags`): every tag by group with the number of its tracks — a click opens those tracks; one's own tags
 * are renamed, merged and deleted here, and new ones are made. Above them, the saved selections. */
export function TagsPage() {
  const tags = useTags();
  const sels = useHubQuery({ queryKey: qk.library.selections(), queryFn: (s) => api.tagSelections(s) });
  const [name, setName] = useState('');
  const [emoji, setEmoji] = useState('');
  const [pickEmoji, setPickEmoji] = useState(false);
  const [editing, setEditing] = useState<Tag | null>(null);
  const [busy, setBusy] = useState(false);
  const [genreSource, setGenreSource] = useState<GenreSource | ''>('');
  const genreSources = useGenreSources();
  const genreIds = useMemo(() => new Set(tags.groups.find((g) => g.id === 'genre')?.tags.map((t) => t.id) ?? []), [tags.groups]);
  const origins = useMemo(() => genreSourcesFor(genreSources, undefined, genreIds), [genreSources, genreIds]);
  const own = useMemo(() => tags.groups.find((g) => g.id === 'own')?.tags ?? [], [tags.groups]);
  const usedBy = useMemo(() => usedEmojiMap(own), [own]);
  const emojiConflict = emoji ? usedBy.get(tagEmojiKey(emoji)) : undefined;

  const create = async () => {
    if (!name.trim() || emojiConflict) return;
    setBusy(true);
    if (await attempt(() => api.tagCreate(name.trim(), emoji || null), 'Тег создан')) {
      const data = await attempt(() => api.tags());
      if (data) setTagsData(data);
      setName('');
      setEmoji('');
      setPickEmoji(false);
    }
    setBusy(false);
  };
  const drop = async (t: Tag) => {
    if (!(await confirmDialog({ title: `Удалить тег «${t.name}»?`, body: t.count ? `Он снимется с ${tracksWord(t.count)}. Сами треки останутся.` : 'На треках его нет.', okLabel: 'Удалить', danger: true }))) return;
    const data = await attempt(() => api.tagDelete(t.id), 'Тег удалён');
    if (data) {
      setTagsData(data);
      selectionsChanged();
      sels.reload(true);
    }
  };

  return (
    <div className="mx-auto max-w-3xl pb-10">
      <PageHeader title="Теги" back="/library" />
      {!tags.loaded ? (
        <Loading />
      ) : (
        <>
          <p className="px-4 pb-3 text-sm text-muted">
            По тегам фильтруются списки: над «Любимым» и любым плейлистом есть строка тегов — нажмите тег, чтобы оставить только его треки, ещё раз — чтобы исключить их. Язык, жанр, контекст и настроение Хаб определяет автоматически; свои личные теги можно ставить через «⋯» трека или сразу нескольким выделенным.
          </p>

          <h3 className="px-4 pb-1 pt-2 text-base font-bold">Подборки</h3>
          {sels.error ? (
            <ErrorState text={sels.error} onRetry={() => sels.reload()} />
          ) : !sels.data?.length ? (
            <p className="px-4 pb-2 text-sm text-dim">Пока нет. Выберите теги в строке над списком и нажмите «Сохранить как подборку».</p>
          ) : (
            <ul className="px-2">
              {sels.data.map((x) => (
                <li key={x.id}>
                  <Link to={`/selection/${x.id}`} className="flex min-h-12 items-center gap-3 rounded-lg px-2 hover:bg-fg/5">
                    <Icon name="filter" size={18} className="shrink-0 text-accent" />
                    <span className="min-w-0 flex-1">
                      <span className="block truncate text-[15px]">{x.name}</span>
                      <span className="block truncate text-xs text-muted">
                        {SCOPE[x.scope] ?? 'Плейлист'} · {filterWords(x.filter, tags.byId)}
                      </span>
                    </span>
                    <Icon name="chevron" size={16} className="shrink-0 text-dim" />
                  </Link>
                </li>
              ))}
            </ul>
          )}

          {tags.groups.map((g) => (
            <section key={g.id} aria-label={g.title}>
              <h3 className="px-4 pb-0.5 pt-5 text-base font-bold">{g.title}</h3>
              <p className="px-4 pb-1 text-xs text-dim">{GROUP_NOTE[g.id]}</p>
              {g.id === 'genre' && <div className="px-4 pt-2">
                <GenreSourceFilter byGenre={origins} selected={genreSource} onChange={setGenreSource} />
              </div>}
              {g.id === 'own' && (
                <div className="space-y-2 px-4 py-2">
                  <form
                    className="flex items-center gap-2"
                    onSubmit={(e) => {
                      e.preventDefault();
                      void create();
                    }}
                  >
                    <button
                      type="button"
                      onClick={() => setPickEmoji((v) => !v)}
                      title={emoji ? `Смайлик: ${emoji} (нажмите, чтобы изменить)` : 'Добавить смайлик'}
                      aria-label="Выбрать смайлик для нового тега"
                      className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-fg/10 text-lg transition hover:bg-fg/15"
                    >
                      {emoji || <Icon name="smile" size={18} className="text-muted" />}
                    </button>
                    <input className="input flex-1" value={name} onChange={(e) => setName(e.target.value)} placeholder="Новый тег: chill, для дороги…" aria-label="Название нового тега" maxLength={64} />
                    <Button type="submit" icon="plus" disabled={!name.trim() || !!emojiConflict} busy={busy}>
                      Создать
                    </Button>
                  </form>
                  {pickEmoji && (
                    <div className="rounded-xl bg-surface p-3">
                      <TagEmojiPicker value={emoji} onChange={setEmoji} usedBy={usedBy} />
                    </div>
                  )}
                </div>
              )}
              <ul className="px-2">
                {g.tags.filter((t) => g.id !== 'genre' || !genreSource || origins.get(t.id)?.has(genreSource)).map((t) => (
                  <li key={t.id} className="flex min-h-11 items-center gap-1 rounded-lg px-2 hover:bg-fg/5">
                    <Link to={`/selection/library?yes=${t.id}`} className="flex min-w-0 flex-1 items-center gap-3 py-1.5" title="Показать треки с этим тегом">
                      {t.emoji ? (
                        <span className="flex w-5 shrink-0 items-center justify-center text-base leading-none">{t.emoji}</span>
                      ) : (
                        <Icon name="tag" size={16} className="shrink-0 text-muted" />
                      )}
                      <span className="min-w-0 flex-1 truncate text-[15px]">{t.name}</span>
                      <span className="shrink-0 text-xs tabular-nums text-muted">{t.count}</span>
                    </Link>
                    {g.id === 'own' && (
                      <>
                        <IconButton icon="edit" size={16} label={`Настроить тег: ${t.name}`} onClick={() => setEditing(t)} className="!h-9 !w-9 text-muted hover:text-fg" />
                        <IconButton icon="trash" size={16} label={`Удалить тег: ${t.name}`} onClick={() => void drop(t)} className="!h-9 !w-9 text-muted hover:text-danger" />
                      </>
                    )}
                  </li>
                ))}
                {g.id === 'own' && (
                  <li>
                    <Link to={`/selection/library?yes=${UNTAGGED}`} className="flex min-h-11 items-center gap-3 rounded-lg px-2 text-muted hover:bg-fg/5 hover:text-fg">
                      <Icon name="search" size={16} className="shrink-0" />
                      <span className="flex-1 text-[15px]">Треки без своих тегов</span>
                      <Icon name="chevron" size={16} className="shrink-0 text-dim" />
                    </Link>
                  </li>
                )}
              </ul>
              {!g.tags.length && g.id !== 'own' && <p className="px-4 py-2 text-sm text-dim">Пока ни одного.</p>}
            </section>
          ))}
        </>
      )}
      {editing && (
        <EditTagSheet
          tag={editing}
          others={own.filter((t) => t.id !== editing.id)}
          onClose={() => setEditing(null)}
          onDone={() => {
            setEditing(null);
            selectionsChanged();
            sels.reload(true);
          }}
        />
      )}
    </div>
  );
}
