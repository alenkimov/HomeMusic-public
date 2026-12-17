import { useEffect } from 'react';
import { hasPerm } from '../lib/permissions';
import { navigate } from '../lib/router';
import { useSession } from '../lib/session';

/**
 * Legacy `/admin` route: unified into `/users` (`Люди` + `Приглашения` + inline admin controls).
 * Redirects cleanly so existing links and bookmarks keep working.
 */
export function AdminPage() {
  const { me } = useSession();
  const canInvite = hasPerm(me, 'invite_users');
  useEffect(() => {
    navigate(me.is_admin ? '/users' : canInvite ? '/users?tab=invites' : '/users', { replace: true });
  }, [me.is_admin, canInvite]);
  return null;
}
