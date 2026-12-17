import { useState, type FormEvent } from 'react';
import { api } from '../api/client';
import type { InviteOut } from '../api/types';
import { Button, Field, Segmented, Sheet } from './ui';
import { fmtDate } from '../lib/format';
import { useSession } from '../lib/session';
import { copyText } from '../lib/share';
import { attempt, toast } from '../lib/ui';

const DAYS = [
  { value: '1', label: '1 день' },
  { value: '7', label: '7 дней' },
  { value: '30', label: '30 дней' },
];

export function inviteShareUrl(inv: InviteOut, hubUrl: string): string {
  return `${hubUrl.replace(/\/$/, '')}/invite/${encodeURIComponent(inv.code)}`;
}

export function CreateInviteSheet({
  open,
  onClose,
  onCreated,
}: {
  open: boolean;
  onClose: () => void;
  onCreated: (inv: InviteOut) => void;
}) {
  const [note, setNote] = useState('');
  const [days, setDays] = useState('7');
  const [busy, setBusy] = useState(false);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    const inv = await attempt(() => api.createInvite({ note: note.trim(), days: Number(days) }));
    setBusy(false);
    if (inv) {
      setNote('');
      onCreated(inv);
    }
  };

  return (
    <Sheet open={open} onClose={onClose} title="Новое приглашение">
      <form onSubmit={submit} className="space-y-4 pb-2">
        <Field label="Для кого">
          <input
            className="input"
            placeholder="Например, Анна"
            maxLength={128}
            value={note}
            onChange={(e) => setNote(e.target.value)}
          />
        </Field>
        <div>
          <span className="label">Срок действия</span>
          <Segmented label="Срок действия" value={days} options={DAYS} onChange={setDays} />
        </div>
        <p className="text-xs leading-relaxed text-muted">
          Ссылка одноразовая: по ней человек сам выберет логин и пароль. Имя «Для кого» станет его отображаемым именем.
        </p>
        <Button type="submit" variant="primary" block busy={busy}>
          Создать приглашение
        </Button>
      </form>
    </Sheet>
  );
}

export function InviteShareSheet({ invite, onClose }: { invite?: InviteOut; onClose: () => void }) {
  const { me } = useSession();
  if (!invite) return null;
  const url = inviteShareUrl(invite, me.public_hub_url || window.location.origin);

  const copy = async () => {
    const ok = await copyText(url);
    toast(ok ? 'Ссылка скопирована' : 'Не удалось скопировать', ok ? 'success' : 'error');
  };

  return (
    <Sheet open onClose={onClose} title="Приглашение">
      <div className="space-y-4 pb-2 text-center">
        <div className="select-all rounded-2xl bg-raised py-5 font-mono text-3xl font-bold tracking-[0.22em]">
          {invite.code}
        </div>
        <p className="text-sm text-muted">
          {invite.note ? `Для: ${invite.note} · ` : ''}Действует до {fmtDate(invite.expires_at)}, один раз.
        </p>
        <div className="select-all break-all rounded-xl border border-line/60 bg-bg px-3 py-2.5 font-mono text-xs text-muted">
          {url}
        </div>
        <Button variant="primary" icon="copy" block onClick={() => void copy()}>
          Скопировать ссылку
        </Button>
      </div>
    </Sheet>
  );
}
