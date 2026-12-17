import type { MeOut } from '../api/types';

export type UserRole = 'admin' | 'moderator' | 'user';

export type PermissionKey =
  | 'manage_files'
  | 'upload_public'
  | 'edit_metadata'
  | 'edit_artwork'
  | 'edit_lyrics'
  | 'manage_tidy'
  | 'delete_files'
  | 'invite_users';

export const ROLE_LABELS: Record<UserRole, string> = {
  admin: 'Админ',
  moderator: 'Модер',
  user: 'Пользователь',
};

export const ROLE_FULL_LABELS: Record<UserRole, string> = {
  admin: 'Администратор',
  moderator: 'Модератор',
  user: 'Пользователь',
};

export function effectiveRole(me: Pick<MeOut, 'is_admin' | 'role'> | null | undefined): UserRole {
  if (!me) return 'user';
  if (me.is_admin || me.role === 'admin') return 'admin';
  if (me.role === 'moderator') return 'moderator';
  return 'user';
}

export function hasPerm(me: Pick<MeOut, 'is_admin' | 'role' | 'permissions'> | null | undefined, perm: PermissionKey): boolean {
  if (!me) return false;
  if (me.is_admin || me.role === 'admin') return true;
  if (me.role !== 'moderator') return false;
  return (me.permissions ?? []).includes(perm);
}

export function hasAnyPerm(
  me: Pick<MeOut, 'is_admin' | 'role' | 'permissions'> | null | undefined,
  ...perms: PermissionKey[]
): boolean {
  if (!me) return false;
  if (me.is_admin || me.role === 'admin') return true;
  if (me.role !== 'moderator') return false;
  const owned = new Set(me.permissions ?? []);
  return perms.some((p) => owned.has(p));
}

export function isStaff(me: Pick<MeOut, 'is_admin' | 'role' | 'permissions'> | null | undefined): boolean {
  if (!me) return false;
  if (me.is_admin || me.role === 'admin') return true;
  if (me.role !== 'moderator') return false;
  return (me.permissions ?? []).length > 0;
}
