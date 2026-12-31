import { useEffect, useState } from 'react';
import { api } from '../api/client';
import { Badge, Button, ErrorState, PageHeader, SectionCard } from '../components/ui';
import { ProseSkeleton } from '../components/Skeletons';
import { Icon } from '../components/Icon';
import { toast } from '../lib/ui';
import { fmtWhen } from '../lib/format';
import { useHubQuery } from '../lib/query';
import { qk } from '../lib/queryKeys';
import { useSession } from '../lib/session';
import { WEB_VERSION, markSeen, useVersion } from '../lib/version';

const dateOf = (iso: string | null) =>
  iso ? new Date(`${iso}T00:00:00`).toLocaleDateString('ru-RU', { day: 'numeric', month: 'long', year: 'numeric' }) : null;

/** «Что нового» («Меню»): the releases of HomeMusic, newest first, as `CHANGELOG.md` tells them. Opened, the newest
 * one is seen: «Меню» drops its dot. */
export function WhatsNewPage() {
  const { data } = useVersion();
  const me = useSession().me;
  useEffect(() => {
    if (data?.version) markSeen(data.version);
  }, [data?.version]);
  return (
    <div className="pb-10">
      <PageHeader title="Что нового" back="/settings?tab=device" sub={data ? `Версия ${data.version}` : undefined} />
      <div className="space-y-4 px-4 pt-2 select-text lg:px-6">
        {!data ? (
          <ProseSkeleton variant="prose" rows={6} />
        ) : !data.releases.length ? (
          <p className="text-sm text-muted">История изменений пока пуста.</p>
        ) : (
          data.releases.map((r, i) => (
            <SectionCard
              key={r.version}
              title={
                <span className="inline-flex items-center gap-2">
                  <span>{r.version}</span>
                  {i === 0 && <Badge tone="accent">сейчас</Badge>}
                </span>
              }
              right={dateOf(r.date) ? <span className="text-xs text-dim">{dateOf(r.date)}</span> : undefined}
              bodyClassName="space-y-3"
            >
              {r.intro && <p className="text-sm leading-relaxed text-muted">{r.intro}</p>}
              {r.sections.map((s) => (
                <div key={s.title}>
                  {s.title && <h3 className="pb-1 text-sm font-semibold text-fg">{s.title}</h3>}
                  <ul className="list-disc space-y-1 pl-5 text-sm leading-relaxed text-fg/90">
                    {s.items.map((item) => <li key={item}>{item}</li>)}
                  </ul>
                </div>
              ))}
            </SectionCard>
          ))
        )}
        {data && WEB_VERSION !== 'dev' && WEB_VERSION !== data.version && (
          <p className="px-1 text-xs text-dim">Приложение на этом устройстве — версии {WEB_VERSION}; оно обновится само.</p>
        )}
        {me.is_admin && <p className="px-1 text-xs text-dim">Версии сервера и его компонентов — в «Управление сервером» → «О сервере».</p>}
      </div>
    </div>
  );
}

/** «О сервере» (admins): the Hub's version, the commit and the time it was built, and the versions of what it
 * depends on — the first place a failure is looked for in (yt-dlp, when YouTube stops). */
export function AboutPage() {
  const res = useHubQuery({ queryKey: qk.system.whatsNew(), queryFn: (s) => api.about(s), keep: 'admin:about' });
  const a = res.data;
  const rows: [string, string | null][] = a ? [
    ['HomeMusic', a.version],
    ['Коммит', a.commit],
    ['Собран', a.built_at ? fmtWhen(a.built_at) : null],
    ['Процесс', a.role === 'api' ? 'api (рядом — worker)' : a.role],
    ['Веб-приложение', WEB_VERSION],
    ...a.components.map((c) => [c.name, c.version] as [string, string | null]),
  ] : [];
  return (
    <div className="pb-10">
      <PageHeader title="О сервере" back="/admin" />
      <div className="space-y-5 px-4 pt-2 lg:px-6">
        {!a ? (
          res.error ? <ErrorState text={res.error} onRetry={() => res.reload()} /> : <ProseSkeleton variant="kv" rows={8} />
        ) : (
          <>
            <Updates />
            <SectionCard flush title="Компоненты сервера">
              <ul className="select-text divide-y divide-line/50">
                {rows.map(([name, value]) => (
                  <li key={name} className="flex min-h-11 items-center justify-between gap-3 px-4">
                    <span className="text-muted">{name}</span>
                    <span className="truncate font-mono text-sm">{value ?? '—'}</span>
                  </li>
                ))}
              </ul>
            </SectionCard>
          </>
        )}
      </div>
    </div>
  );
}

/** What is behind (the worker asks once a day): each with the version it has, the newest and what is at stake;
 * the time of the check, and a check now. Nothing behind — one quiet line. */
function Updates() {
  const res = useHubQuery({ queryKey: qk.system.updates(), queryFn: (s) => api.updates(s), keep: 'admin:updates' });
  const [busy, setBusy] = useState(false);
  const [checkedOk, setCheckedOk] = useState(false);
  const u = res.data;
  if (!u) return null;
  const check = async () => {
    setBusy(true);
    try {
      const next = await api.checkUpdates();
      res.setData(next);
      if (!next.outdated.length) {
        setCheckedOk(true);
        window.setTimeout(() => setCheckedOk(false), 2000);
      }
    } catch (e) {
      toast(e instanceof Error ? e.message : 'Не удалось проверить', 'error');
    } finally {
      setBusy(false);
    }
  };
  const when = u.checked_at ? `Проверено ${fmtWhen(u.checked_at)}` : 'Ещё не проверялось';
  const hub = u.outdated.some((o) => o.name === 'HomeMusic');
  const libs = u.outdated.some((o) => o.name !== 'HomeMusic');
  return (
    <div>
      {u.outdated.length > 0 && (
        <div className="mb-3 select-text overflow-hidden rounded-2xl bg-warn/10 ring-1 ring-inset ring-warn/35">
          <div className="flex items-center gap-2 px-4 pb-1 pt-3 font-semibold text-warn">
            <Icon name="download" size={18} />
            Есть новые версии
          </div>
          <ul>
            {u.outdated.map((o) => (
              <li key={o.name} className="border-b border-warn/15 px-4 py-2.5 last:border-0">
                <div className="flex flex-wrap items-baseline justify-between gap-x-3">
                  <span className="font-semibold">{o.name}</span>
                  <span className="font-mono text-sm"><span className="text-muted">{o.installed}</span> → <span className="text-warn">{o.latest}</span></span>
                </div>
                <p className="pt-0.5 text-[13px] text-muted">{o.why}</p>
              </li>
            ))}
          </ul>
          <p className="border-t border-warn/15 px-4 py-2.5 text-[13px] text-muted">
            {hub && <>Обновить сервер: <code className="font-mono text-fg">.\scripts\update-server.ps1</code>. </>}
            {libs && 'Новые версии библиотек попадают на сервер с выпуском HomeMusic.'}
          </p>
        </div>
      )}
      <div className="flex min-h-10 items-center justify-between gap-3 pt-2 text-[13px] text-muted">
        <span>{u.outdated.length ? when : `Всё актуально · ${when.toLowerCase()}`}</span>
        <Button small icon={checkedOk ? 'check' : 'refresh'} busy={busy} onClick={check}>
          {checkedOk ? 'Актуально' : 'Проверить сейчас'}
        </Button>
      </div>
    </div>
  );
}
