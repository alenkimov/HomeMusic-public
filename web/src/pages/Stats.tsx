import { useEffect } from 'react';
import { navigate } from '../lib/router';

export function StatsPage() {
  useEffect(() => {
    navigate('/user/me?tab=stats', { replace: true });
  }, []);
  return null;
}
