import type { KeyboardEvent } from 'react';

/** Enter that the user meant for the field: a save, a search, leaving the field. While a Japanese, Chinese or Korean
 * input method is composing, Enter only confirms the typed characters, and acting on it saves half a word.
 * `isComposing` says so everywhere but Safari: there `compositionend` reaches the page before the confirming keydown
 * (WebKit bug 165004), so the key code 229 the keydown keeps during composition is what tells it. */
export function isCommittedEnter(e: KeyboardEvent): boolean {
  return e.key === 'Enter' && !e.nativeEvent.isComposing && e.keyCode !== 229;
}
