// Clipboard helpers for text and images.

function legacyCopyText(text: string): boolean {
  const previousFocus = document.activeElement instanceof HTMLElement ? document.activeElement : null;
  const ta = document.createElement('textarea');
  ta.value = text;
  ta.setAttribute('readonly', '');
  ta.style.position = 'fixed';
  ta.style.top = '0';
  ta.style.opacity = '0';
  document.body.appendChild(ta);
  ta.focus();
  ta.select();
  ta.setSelectionRange(0, text.length);
  try {
    return document.execCommand('copy');
  } catch {
    return false;
  } finally {
    ta.remove();
    previousFocus?.focus({ preventScroll: true });
  }
}

/** Copies text using the Async Clipboard API, falling back to `execCommand` on plain HTTP. */
export async function copyText(text: string): Promise<boolean> {
  if (navigator.clipboard?.writeText) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch {
      /* fall back below */
    }
  }
  return legacyCopyText(text);
}

async function toPngBlob(blob: Blob): Promise<Blob | null> {
  const bmp = await createImageBitmap(blob);
  try {
    const canvas = document.createElement('canvas');
    canvas.width = bmp.width;
    canvas.height = bmp.height;
    const ctx = canvas.getContext('2d');
    if (!ctx) return null;
    ctx.drawImage(bmp, 0, 0);
    return await new Promise<Blob | null>((resolve) => canvas.toBlob(resolve, 'image/png'));
  } finally {
    bmp.close();
  }
}

/** Copies an image (converted to PNG for universal ClipboardItem support) into the clipboard; falls back to its URL. */
export async function copyImage(url: string): Promise<'image' | 'url' | false> {
  const full = new URL(url, window.location.href).href;
  try {
    if (typeof ClipboardItem !== 'undefined' && navigator.clipboard?.write) {
      const pngPromise = fetch(full, { credentials: 'include' })
        .then((res) => {
          if (!res.ok) throw new Error('image fetch failed');
          return res.blob();
        })
        .then(async (blob) => {
          const png = blob.type === 'image/png' ? blob : await toPngBlob(blob);
          if (!png) throw new Error('png encode failed');
          return png;
        });
      await navigator.clipboard.write([new ClipboardItem({ 'image/png': pngPromise })]);
      return 'image';
    }
  } catch {
    /* fall back to URL below */
  }
  return (await copyText(full)) ? 'url' : false;
}
