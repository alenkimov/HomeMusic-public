// Handing text to another app (an invite code to a messenger): the browser's Web Share, or the clipboard.

export function canShare(): boolean {
  return typeof navigator.share === 'function';
}

/** Resolves false when the person closed the share sheet. */
export async function shareText(text: string): Promise<boolean> {
  try {
    await navigator.share({ text });
    return true;
  } catch {
    return false;
  }
}

/** Copies within the tap: the old way first — plain http has no Clipboard API at all; then the Clipboard API. */
export async function copyText(text: string): Promise<boolean> {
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
  let ok = false;
  try {
    ok = document.execCommand('copy');
  } catch {
    ok = false;
  }
  ta.remove();
  if (ok) return true;
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    return false;
  }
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
