import { describe, expect, it } from 'vitest';
import { effectiveRole, hasAnyPerm, hasPerm, isStaff } from './permissions';

describe('permissions helpers', () => {
  it('treats admin as having every permission', () => {
    const admin = { is_admin: true, role: 'admin' as const, permissions: [] };
    expect(effectiveRole(admin)).toBe('admin');
    expect(isStaff(admin)).toBe(true);
    expect(hasPerm(admin, 'delete_files')).toBe(true);
    expect(hasPerm(admin, 'invite_users')).toBe(true);
  });

  it('denies all staff permissions for regular users', () => {
    const user = { is_admin: false, role: 'user' as const, permissions: ['edit_metadata'] };
    expect(effectiveRole(user)).toBe('user');
    expect(isStaff(user)).toBe(false);
    expect(hasPerm(user, 'edit_metadata')).toBe(false);
    expect(hasAnyPerm(user, 'manage_files', 'manage_tidy')).toBe(false);
  });

  it('respects granular toggles for moderators', () => {
    const mod = {
      is_admin: false,
      role: 'moderator' as const,
      permissions: ['manage_tidy', 'edit_lyrics'],
    };
    expect(effectiveRole(mod)).toBe('moderator');
    expect(isStaff(mod)).toBe(true);
    expect(hasPerm(mod, 'manage_tidy')).toBe(true);
    expect(hasPerm(mod, 'delete_files')).toBe(false);
    expect(hasAnyPerm(mod, 'delete_files', 'edit_lyrics')).toBe(true);

    const emptyMod = { is_admin: false, role: 'moderator' as const, permissions: [] };
    expect(isStaff(emptyMod)).toBe(false);
  });
});
