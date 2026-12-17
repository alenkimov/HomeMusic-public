import { useEffect } from 'react';
import { navigate } from '../lib/router';
import { useSession } from '../lib/session';

/**
 * Legacy `/admin` route: unified into `/users` (`Люди` + `Приглашения` + inline admin controls).
 * Redirects cleanly so existing links and bookmarks keep working.
 */
export function AdminPage() {
  const { me } = useSession();
  useEffect(() => {
    navigate(me.is_admin ? '/users' : '/users?tab=invites', { replace: true });
  }, [me.is_admin]);
  return null;
}
