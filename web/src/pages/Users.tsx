import { api } from '../api/client';
import type { UserCardOut } from '../api/types';
import { Icon } from '../components/Icon';
import { Badge, Button, Empty, ErrorState, PageHeader, SkeletonRows, cx } from '../components/ui';
import { imageUrl } from '../lib/img';
import { ROLE_LABELS } from '../lib/permissions';
import { useHubQuery } from '../lib/query';
import { qk } from '../lib/queryKeys';
import { Link, navigate } from '../lib/router';
import { useSession } from '../lib/session';

export function UsersPage() {
  const { me } = useSession();
  const res = useHubQuery({
    queryKey: qk.social.users(),
    queryFn: (s) => api.users(s),
    keep: 'social:users',
  });

  const all = res.data ?? [];
  const online = all.filter((u) => u.online);
  const offline = all.filter((u) => !u.online);

  return (
    <div className="mx-auto max-w-3xl pb-8">
      <PageHeader
        title="Люди"
        back="/more"
        right={
          <Button small variant="outline" icon="nodes" onClick={() => navigate('/community/map')} className="mr-2">
            Карта вкусов
          </Button>
        }
      />

      {res.loading && !all.length ? (
        <SkeletonRows n={5} />
      ) : res.error && !all.length ? (
        <ErrorState text={res.error} onRetry={() => res.reload()} />
      ) : !all.length ? (
        <Empty icon="user" title="Пользователей пока нет" />
      ) : (
        <div className="space-y-5 px-4 pt-2">
          {online.length > 0 && (
            <section>
              <h2 className="mb-2 flex items-center gap-2 px-1 text-xs font-semibold uppercase tracking-wider text-muted">
                <span className="h-2 w-2 rounded-full bg-accent" />
                Сейчас в сети — {online.length}
              </h2>
              <ul className="space-y-2">
                {online.map((u) => (
                  <UserRow key={u.id} u={u} isMe={u.id === me.id} />
                ))}
              </ul>
            </section>
          )}

          {offline.length > 0 && (
            <section>
              <h2 className="mb-2 px-1 text-xs font-semibold uppercase tracking-wider text-muted">
                Участники — {offline.length}
              </h2>
              <ul className="space-y-2">
                {offline.map((u) => (
                  <UserRow key={u.id} u={u} isMe={u.id === me.id} />
                ))}
              </ul>
            </section>
          )}
        </div>
      )}
    </div>
  );
}

function UserRow({ u, isMe }: { u: UserCardOut; isMe: boolean }) {
  const to = isMe ? '/user/me' : `/user/${u.id}`;
  return (
    <li>
      <Link
        to={to}
        className="flex items-center gap-3.5 rounded-2xl bg-surface p-3 transition hover:bg-fg/[0.06] active:scale-[0.995]"
      >
        <div className="relative shrink-0">
          {u.avatar_url ? (
            <img src={imageUrl(u.avatar_url)} alt="" className="h-12 w-12 rounded-full object-cover" />
          ) : (
            <span className="flex h-12 w-12 items-center justify-center rounded-full bg-accent/15 text-base font-bold uppercase text-accent">
              {u.username.slice(0, 1)}
            </span>
          )}
          {u.online && (
            <span
              className="absolute bottom-0 right-0 h-3.5 w-3.5 rounded-full border-2 border-surface bg-accent"
              aria-label="в сети"
            />
          )}
        </div>

        <div className="min-w-0 flex-1">
          <div className="flex items-center gap-1.5">
            <span className="truncate font-semibold">{u.username}</span>
            {isMe && <span className="text-xs text-muted">(вы)</span>}
            {u.role !== 'user' && (
              <Badge solid={u.role === 'admin'} tone={u.role === 'admin' ? 'accent' : 'muted'}>
                {ROLE_LABELS[u.role]}
              </Badge>
            )}
          </div>
          <div className="mt-0.5 truncate text-xs text-muted">
            <span className={cx(u.online && 'font-medium text-accent')}>{u.last_seen_label}</span>
            {u.public_playlists_count > 0 && ` · ${u.public_playlists_count} плейл.`}
            {u.top_genres.length > 0 && ` · ${u.top_genres.slice(0, 2).join(', ')}`}
          </div>
        </div>

        {u.match_pct != null && !isMe && (
          <div
            className={cx(
              'shrink-0 rounded-full px-2.5 py-1 text-xs font-bold tabular-nums',
              u.match_pct >= 65 ? 'bg-accent/15 text-accent' : u.match_pct >= 35 ? 'bg-ai/15 text-ai' : 'bg-raised text-muted',
            )}
            title="Совпадение вкусов с вами"
          >
            {u.match_pct}%
          </div>
        )}
        <Icon name="chevron" size={16} className="shrink-0 text-dim" />
      </Link>
    </li>
  );
}
