import { useMemo, useState } from 'react';
import { api } from '../api/client';
import { setTagsData, tagEmojiKey, tagLabel, type Tag } from '../lib/tags';
import { attempt, confirmDialog } from '../lib/ui';
import { Chip } from './Chip';
import { Icon } from './Icon';
import { Button, Field, Sheet, cx } from './ui';

/** Curated quick-pick emojis for personal tags (any custom emoji can also be entered from the OS keyboard). */
const PALETTE: readonly string[] = [
  '🏖️', '🌴', '🌊', '☀️', '🌙', '⭐', '🔥', '⚡', '❄️', '🌧️', '🌈', '🌸',
  '🎲', '🎮', '🎧', '🎸', '🎹', '🎤', '🎬', '🚗', '✈️', '🏃', '🏋️', '🧘',
  '☕', '🍷', '🍻', '🎉', '🪩', '💤', '💭', '💔', '❤️', '🖤', '💀', '👻',
  '👾', '🚀', '🏔️', '🌃', '🌲', '🏠', '📚', '💻', '🕰️', '👑', '🎯', '✨',
];

/** Map of canonical emoji key -> tag name for all other own tags of this user. */
export function usedEmojiMap(ownTags: readonly Tag[], excludeId?: number): Map<string, string> {
  const map = new Map<string, string>();
  for (const t of ownTags) {
    if (t.id !== excludeId && t.emoji) map.set(tagEmojiKey(t.emoji), t.name);
  }
  return map;
}

/** First grapheme cluster from a text input (keeps compound ZWJ/flag emojis intact). */
function firstGrapheme(raw: string): string {
  const s = raw.trim();
  if (!s) return '';
  if (typeof Intl !== 'undefined' && 'Segmenter' in Intl) {
    const seg = new Intl.Segmenter(undefined, { granularity: 'grapheme' });
    for (const part of seg.segment(s)) return part.segment;
  }
  const cp = s.codePointAt(0);
  return cp === undefined ? '' : String.fromCodePoint(cp);
}

/** Optional emoji picker + custom input with live uniqueness check against other own tags. */
export function TagEmojiPicker({ value, onChange, usedBy }: {
  value: string;
  onChange: (next: string) => void;
  usedBy: ReadonlyMap<string, string>;
}) {
  const currentKey = value ? tagEmojiKey(value) : '';
  const conflict = currentKey ? usedBy.get(currentKey) : undefined;

  return (
    <div className="space-y-2">
      <div className="flex items-center gap-2">
        <input
          className="input w-24 text-center text-lg"
          value={value}
          onChange={(e) => onChange(firstGrapheme(e.target.value))}
          placeholder="🏖️"
          aria-label="Смайлик тега"
          maxLength={16}
        />
        {value ? (
          <button
            type="button"
            onClick={() => onChange('')}
            className="flex h-10 items-center gap-1.5 rounded-xl bg-fg/10 px-3 text-xs text-muted hover:bg-fg/15 hover:text-fg"
          >
            <Icon name="x" size={13} />
            Убрать
          </button>
        ) : (
          <span className="text-xs text-dim">Необязательно — в таблице и меню покажется вместо названия</span>
        )}
      </div>
      {conflict && (
        <p className="text-xs text-danger">Смайлик {value} уже используется у тега «{conflict}»</p>
      )}
      <div className="grid grid-cols-8 gap-1 sm:grid-cols-12">
        {PALETTE.map((em) => {
          const k = tagEmojiKey(em);
          const owner = usedBy.get(k);
          const selected = currentKey === k;
          return (
            <button
              key={em}
              type="button"
              disabled={!!owner}
              onClick={() => onChange(selected ? '' : em)}
              title={owner ? `Уже используется у тега «${owner}»` : em}
              aria-label={owner ? `${em} — занято тегом ${owner}` : `Выбрать ${em}`}
              aria-pressed={selected}
              className={cx(
                'flex h-9 items-center justify-center rounded-lg text-lg transition',
                selected ? 'bg-accent/25 ring-1 ring-accent' : owner ? 'cursor-not-allowed opacity-25' : 'bg-fg/5 hover:bg-fg/15',
              )}
            >
              {em}
            </button>
          );
        })}
      </div>
    </div>
  );
}

/** Edit a personal tag: rename (including case-only changes), set/clear its optional emoji, or merge into another tag. */
export function EditTagSheet({ tag, others, onClose, onDone }: {
  tag: Tag;
  others: readonly Tag[];
  onClose: () => void;
  onDone: () => void;
}) {
  const [name, setName] = useState(tag.name);
  const [emoji, setEmoji] = useState(tag.emoji ?? '');
  const [busy, setBusy] = useState(false);

  const usedBy = useMemo(() => usedEmojiMap(others, tag.id), [others, tag.id]);
  const conflict = emoji ? usedBy.get(tagEmojiKey(emoji)) : undefined;
  const trimmed = name.trim();
  const changed = trimmed !== tag.name || (emoji || null) !== (tag.emoji ?? null);

  const save = async () => {
    if (!trimmed || conflict) return;
    if (!changed) return onClose();
    setBusy(true);
    const data = await attempt(() => api.tagRename(tag.id, trimmed, emoji || null), 'Тег обновлён');
    setBusy(false);
    if (data) {
      setTagsData(data);
      onDone();
    }
  };

  const merge = async (into: Tag) => {
    if (!(await confirmDialog({
      title: `Слить «${tag.name}» с «${into.name}»?`,
      body: `Все треки «${tag.name}» получат тег «${into.name}», а «${tag.name}» исчезнет. Отменить это нельзя.`,
      okLabel: 'Слить',
      danger: true,
    }))) return;
    setBusy(true);
    const data = await attempt(() => api.tagMerge(tag.id, into.id), 'Теги слиты');
    setBusy(false);
    if (data) {
      setTagsData(data);
      onDone();
    }
  };

  return (
    <Sheet
      open
      onClose={onClose}
      title={`Тег «${tagLabel(tag)}»`}
      footer={
        <div className="flex justify-end gap-2">
          <Button onClick={onClose}>Закрыть</Button>
          <Button variant="primary" busy={busy} disabled={!trimmed || !!conflict} onClick={() => void save()}>
            Сохранить
          </Button>
        </div>
      }
    >
      <form
        className="space-y-4"
        onSubmit={(e) => {
          e.preventDefault();
          void save();
        }}
      >
        <Field label="Название">
          <input className="input" value={name} onChange={(e) => setName(e.target.value)} maxLength={64} autoFocus />
        </Field>
        <Field label="Смайлик">
          <TagEmojiPicker value={emoji} onChange={setEmoji} usedBy={usedBy} />
        </Field>
      </form>
      {others.length > 0 && (
        <div className="mt-4 border-t border-line pt-4">
          <div className="pb-1.5 text-xs text-muted">Слить с другим тегом — его получат все треки «{tag.name}»</div>
          <div className="flex flex-wrap gap-1.5">
            {others.map((t) => (
              <Chip key={t.id} icon="merge" onClick={() => void merge(t)} button={{ disabled: busy }}>
                {tagLabel(t)}
              </Chip>
            ))}
          </div>
        </div>
      )}
    </Sheet>
  );
}
