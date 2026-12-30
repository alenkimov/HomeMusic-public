import { createUpdateDismissStore, type UpdateDismissState } from './updateDismissStore';

const store = createUpdateDismissStore('hm-android-update-skipped');

export const openAndroidUpdate = store.open;
export const closeAndroidUpdate = store.close;
export const dismissAndroidUpdate = store.dismiss;
export const skipAndroidUpdate = store.skip;

export function useAndroidUpdateState(): UpdateDismissState {
  return store.useState();
}
