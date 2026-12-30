import { isStaff } from '../lib/permissions';
import { useRoute } from '../lib/router';
import { useSession } from '../lib/session';
import { AdminPage } from './Admin';
import { SettingsPage } from './Settings';

/**
 * Legacy `/more` route mapper kept for bookmarks, notifications, and native bridges
 * (`nativeAndroid.ts` / `/more?section=appearance|settings|import|admin`).
 */
export function MorePage() {
  const { me } = useSession();
  const section = useRoute().query.get('section');

  if (section === 'admin' && isStaff(me)) {
    return <AdminPage />;
  }
  if (section === 'appearance') {
    return <SettingsPage forcedTab="appearance" />;
  }
  if (section === 'import') {
    return <SettingsPage forcedTab="services" />;
  }
  return <SettingsPage />;
}
