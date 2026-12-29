import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { isCommittedEnter } from '../lib/keys';
import { useListen } from '../lib/listenState';
import {
  consumeMobileSearchFocus,
  releaseMobileSearchFocusProxy,
  setIosNativeSearchFocused,
  useClaimMobileSearch,
  useMobileKeyboardOpen,
} from '../lib/mobileSearch';
import {
  blurIosSearchBar,
  isNativeIos,
  isTopIosSearchOwner,
  registerIosSearchOwner,
  supportsIosNativeSearchBar,
  syncIosSearchBar,
} from '../lib/nativeIos';
import { useRoute } from '../lib/router';
import { Icon } from './Icon';
import { VoiceSearchButton } from './VoiceSearchButton';
import { cx } from './ui';

const TABBAR_HEIGHT_PX = 60;
const MINIPLAYER_ESTIMATE_PX = 58;

function hasBlockingOverlay(): boolean {
  if (typeof document === 'undefined') return false;
  return Boolean(document.querySelector('[aria-modal="true"], [role="menu"]'));
}

export function useBlockingOverlayPresent(): boolean {
  const route = useRoute();
  const [domOverlay, setDomOverlay] = useState(() => hasBlockingOverlay());

  useEffect(() => {
    if (typeof document === 'undefined') return;
    let queued = false;
    const check = () => {
      queued = false;
      const next = hasBlockingOverlay();
      setDomOverlay((prev) => (prev === next ? prev : next));
    };
    check();
    const mo = new MutationObserver(() => {
      if (queued) return;
      queued = true;
      queueMicrotask(check);
    });
    mo.observe(document.body, { childList: true, subtree: true, attributes: true, attributeFilter: ['aria-modal', 'role'] });
    return () => mo.disconnect();
  }, []);

  return route.path === '/player' || domOverlay;
}

export function useVisualViewportKeyboard(): number {
  const [h, setH] = useState(0);
  useEffect(() => {
    if (isNativeIos()) return;
    const vv = window.visualViewport;
    if (!vv) return;
    const look = () => setH(Math.max(0, Math.round(window.innerHeight - vv.height - vv.offsetTop)));
    look();
    vv.addEventListener('resize', look);
    vv.addEventListener('scroll', look);
    window.addEventListener('scroll', look, { passive: true });
    return () => {
      vv.removeEventListener('resize', look);
      vv.removeEventListener('scroll', look);
      window.removeEventListener('scroll', look);
    };
  }, []);
  return h;
}

function readCssPlayerHeight(hasTrackOrQueue: boolean): number {
  if (!hasTrackOrQueue || typeof document === 'undefined') return 0;
  const raw = document.documentElement.style.getPropertyValue('--player-h').trim();
  const parsed = raw.endsWith('px') ? Number.parseFloat(raw) : NaN;
  return Number.isFinite(parsed) && parsed > 0 ? Math.round(parsed) : MINIPLAYER_ESTIMATE_PX;
}

export interface MobileSearchDockProps {
  open: boolean;
  value: string;
  onChange: (next: string) => void;
  onSubmit?: (submittedText?: string) => void;
  placeholder: string;
  count?: number | null;
  /** When provided, acts as a closable list-search mode (hides TabBar/MiniPlayer while open and shows `✕` to exit).
   * When omitted (e.g. main `/search` tab), docks above TabBar/MiniPlayer at rest and rises onto the keyboard on focus. */
  onClose?: () => void;
  focusSeq?: number;
  autoFocus?: boolean;
  enableVoice?: boolean;
}

/** Unified mobile bottom search bar:
 * - On native iPhone (`HomeMusic.ipa`, iOS 26+): drives the real Swift UIKit `LiquidGlassSearchBar` (`UIGlassContainerEffect`
 *   + `UIGlassEffect` + `UITextField` anchored to `view.keyboardLayoutGuide`).
 * - On Android & mobile browsers: renders the matching bottom glass capsule + circular `✕` right above the keyboard. */
export function MobileSearchDock({
  open,
  value,
  onChange,
  onSubmit,
  placeholder,
  count,
  onClose,
  focusSeq = 0,
  autoFocus = false,
  enableVoice = false,
}: MobileSearchDockProps) {
  const closable = onClose !== undefined;
  useClaimMobileSearch(open && closable);

  const nativeGlass = supportsIosNativeSearchBar();
  const nativeIos = isNativeIos();
  const overlayBlocked = useBlockingOverlayPresent();
  const kbOpen = useMobileKeyboardOpen();
  const vvKeyboard = useVisualViewportKeyboard();
  const hasMiniPlayer = useListen((s) => Boolean(s.track) || s.manualQueue.length > 0);

  const dockRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const [ownerId] = useState(() => Symbol('ios-search'));

  const callbacksRef = useRef({ onChange, onSubmit, onClose });
  useLayoutEffect(() => {
    callbacksRef.current = { onChange, onSubmit, onClose };
  });

  const dockOffset = closable || kbOpen ? 0 : TABBAR_HEIGHT_PX + readCssPlayerHeight(hasMiniPlayer);
  const effectivelyVisible = open && !overlayBlocked;

  // Register & sync synchronously in layout phase so 1-tap focus never races ahead of owner registration or visibility.
  useLayoutEffect(() => {
    if (!nativeGlass) return;
    const unregister = registerIosSearchOwner(ownerId, {
      onInput: (text) => callbacksRef.current.onChange(text),
      onSubmit: (text) => {
        callbacksRef.current.onChange(text);
        callbacksRef.current.onSubmit?.();
      },
      onClose: () => {
        setIosNativeSearchFocused(false);
        callbacksRef.current.onClose?.();
      },
      onFocus: (focused) => setIosNativeSearchFocused(focused),
    });
    return () => {
      setIosNativeSearchFocused(false);
      unregister();
    };
  }, [nativeGlass, ownerId]);

  const lastFocusedSeq = useRef(0);
  useLayoutEffect(() => {
    const primed = effectivelyVisible ? consumeMobileSearchFocus() : false;
    const shouldAuto = autoFocus && lastFocusedSeq.current === 0 && focusSeq === 0;
    const seqChanged = focusSeq > 0 && focusSeq !== lastFocusedSeq.current;
    const wantFocus = effectivelyVisible && (primed || shouldAuto || seqChanged);

    if (nativeGlass) {
      if (!isTopIosSearchOwner(ownerId)) return;
      if (wantFocus) {
        lastFocusedSeq.current = focusSeq > 0 ? focusSeq : -1;
      }
      syncIosSearchBar({
        visible: effectivelyVisible,
        text: value,
        placeholder,
        count,
        closable,
        dockOffset,
        focus: wantFocus,
        selectAll: true,
      });
      return;
    }

    if (!wantFocus) return;
    lastFocusedSeq.current = focusSeq > 0 ? focusSeq : -1;
    const el = inputRef.current;
    if (el) {
      el.focus({ preventScroll: true });
      if (el.value) el.select();
    }
    releaseMobileSearchFocusProxy();
  }, [nativeGlass, ownerId, effectivelyVisible, value, placeholder, count, closable, dockOffset, autoFocus, focusSeq]);

  // Fold the software keyboard smoothly as soon as the user drags/scrolls results outside the dock.
  useEffect(() => {
    if (!effectivelyVisible) return;
    let startY: number | null = null;
    const blurActive = () => {
      if (nativeGlass) {
        blurIosSearchBar();
        return;
      }
      const active = document.activeElement;
      if (active instanceof HTMLElement && dockRef.current?.contains(active)) active.blur();
    };
    const onTouchStart = (e: TouchEvent) => {
      const target = e.target;
      if (!nativeGlass && target instanceof Node && dockRef.current?.contains(target)) {
        startY = null;
        return;
      }
      startY = e.touches[0]?.clientY ?? null;
    };
    const onTouchMove = (e: TouchEvent) => {
      if (startY === null) return;
      const y = e.touches[0]?.clientY;
      if (y !== undefined && Math.abs(y - startY) >= 10) {
        startY = null;
        blurActive();
      }
    };
    const onTouchEnd = () => {
      startY = null;
    };
    window.addEventListener('touchstart', onTouchStart, { passive: true });
    window.addEventListener('touchmove', onTouchMove, { passive: true });
    window.addEventListener('touchend', onTouchEnd, { passive: true });
    window.addEventListener('touchcancel', onTouchEnd, { passive: true });
    return () => {
      window.removeEventListener('touchstart', onTouchStart);
      window.removeEventListener('touchmove', onTouchMove);
      window.removeEventListener('touchend', onTouchEnd);
      window.removeEventListener('touchcancel', onTouchEnd);
    };
  }, [effectivelyVisible, nativeGlass]);

  if (!effectivelyVisible || nativeGlass) return null;

  const kbLift = nativeIos ? 0 : vvKeyboard;
  const raised = nativeIos ? kbOpen : vvKeyboard > 40 || kbOpen;
  const bottomLift = raised ? kbLift : dockOffset;
  const showOuterClose = closable || raised;

  return createPortal(
    <div
      ref={dockRef}
      style={bottomLift > 0 ? { transform: `translate3d(0, -${bottomLift}px, 0)` } : undefined}
      className={cx(
        'pointer-events-none fixed inset-x-0 bottom-0 z-40 px-3 pt-3 transition-transform duration-150',
        raised
          ? 'pb-2'
          : dockOffset > 0
            ? 'pb-[calc(env(safe-area-inset-bottom)+6px)]'
            : 'pb-[max(12px,var(--hm-safe-bottom,env(safe-area-inset-bottom)))]',
      )}
    >
      {closable && (
        <div
          aria-hidden="true"
          className="pointer-events-none absolute inset-x-0 bottom-0 -z-10 h-24 bg-gradient-to-t from-bg via-bg/85 to-transparent"
        />
      )}
      <div className="pointer-events-auto mx-auto flex max-w-(--app-w) items-center gap-2">
        <search
          className="flex min-h-11.5 min-w-0 flex-1 items-center gap-2 rounded-full border border-white/16 bg-[#252529]/82 pl-3.5 pr-1.5 shadow-[0_8px_28px_rgba(0,0,0,0.46),inset_0_0.5px_0_rgba(255,255,255,0.18)] backdrop-blur-2xl backdrop-saturate-180 focus-within:border-white/26"
        >
          <Icon name="search" size={18} className="shrink-0 text-muted" />
          <input
            ref={inputRef}
            type="search"
            maxLength={512}
            enterKeyHint="search"
            autoCorrect="off"
            autoCapitalize="none"
            spellCheck={false}
            value={value}
            onChange={(e) => onChange(e.target.value)}
            onKeyDown={(e) => {
              if (!isCommittedEnter(e)) return;
              e.preventDefault();
              e.currentTarget.blur();
              onSubmit?.();
            }}
            placeholder={placeholder}
            aria-label={placeholder}
            className="min-w-0 flex-1 bg-transparent py-2 text-base text-fg outline-none placeholder:text-dim [&::-webkit-search-cancel-button]:hidden"
          />
          {value.trim() && count !== null && count !== undefined && (
            <span className="shrink-0 text-xs tabular-nums text-muted">{count}</span>
          )}
          {value && (
            <button
              type="button"
              aria-label="Стереть"
              title="Стереть"
              onClick={() => {
                onChange('');
                inputRef.current?.focus({ preventScroll: true });
              }}
              className="flex h-9 w-9 shrink-0 items-center justify-center rounded-full text-muted hover:text-fg"
            >
              <span className="flex size-4.5 items-center justify-center rounded-full bg-fg/24 text-bg">
                <Icon name="x" size={11} stroke={2.8} />
              </span>
            </button>
          )}
          {enableVoice && (
            <VoiceSearchButton
              size="md"
              onResult={(text) => {
                onChange(text);
                onSubmit?.(text);
              }}
            />
          )}
        </search>

        {showOuterClose && (
          <button
            type="button"
            aria-label={closable ? 'Закрыть поиск' : 'Скрыть клавиатуру'}
            title={closable ? 'Закрыть поиск' : 'Скрыть клавиатуру'}
            onClick={() => {
              inputRef.current?.blur();
              if (closable) onClose();
            }}
            className="flex h-11.5 w-11.5 shrink-0 items-center justify-center rounded-full border border-white/16 bg-[#252529]/82 text-fg shadow-[0_8px_28px_rgba(0,0,0,0.46),inset_0_0.5px_0_rgba(255,255,255,0.18)] backdrop-blur-2xl backdrop-saturate-180 transition-transform duration-150 active:scale-95"
          >
            <Icon name="x" size={19} />
          </button>
        )}
      </div>
    </div>,
    document.body,
  );
}
