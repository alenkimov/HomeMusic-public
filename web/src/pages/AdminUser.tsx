import { useEffect } from 'react';
import { navigate, useRoute } from '../lib/router';

const VALID_SUBS = new Set(['taste', 'map', 'mixes', 'waves']);

/**
 * Legacy `/admin/user/:id?tab=…` route: unified into `/user/:id?tab=manage&sub=…`
 * so every user has a single profile screen with admin controls and analytics tabs built in.
 */
export function AdminUserPage({ id }: { id: number }) {
  const route = useRoute();
  useEffect(() => {
    const oldTab = route.query.get('tab');
    const params = new URLSearchParams(route.query);
    if (oldTab === 'listening') {
      params.set('tab', 'stats');
      navigate(`/user/${id}?${params.toString()}`, { replace: true });
      return;
    }
    params.set('tab', 'manage');
    if (oldTab && VALID_SUBS.has(oldTab)) {
      params.set('sub', oldTab);
    } else if (oldTab === 'overview') {
      params.set('sub', 'activity');
    }
    navigate(`/user/${id}?${params.toString()}`, { replace: true });
  }, [id, route.query]);
  return null;
}
