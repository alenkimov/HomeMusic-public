/* Writes a file into the site's own file system (OPFS) for `src/lib/deviceFiles.ts`. In a worker: a file is written
   by a sync access handle, the one way of writing it every browser this app runs in has (Safari before 26 has no
   `createWritable`). Asked {id, dir, name, blob}; answers {id} or {id, error: {name, message}}. */
self.onmessage = async (event) => {
  const { id, dir, name, blob } = event.data;
  let handle;
  try {
    const root = await navigator.storage.getDirectory();
    const folder = await root.getDirectoryHandle(dir, { create: true });
    const file = await folder.getFileHandle(name, { create: true });
    handle = await file.createSyncAccessHandle();
    handle.truncate(0);
    const bytes = new Uint8Array(await blob.arrayBuffer());
    let at = 0;
    while (at < bytes.length) at += handle.write(bytes.subarray(at), { at });
    handle.flush();
    self.postMessage({ id });
  } catch (e) {
    self.postMessage({ id, error: { name: e && e.name ? e.name : 'Error', message: e && e.message ? e.message : String(e) } });
  } finally {
    if (handle) handle.close();
  }
};
