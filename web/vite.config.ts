import { defineConfig, type Plugin } from 'vite';
import react from '@vitejs/plugin-react';
import tailwindcss from '@tailwindcss/vite';
import { readFileSync, writeFileSync, existsSync, readdirSync } from 'node:fs';
import { resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { mockApi } from './mock/plugin.ts';

const here = fileURLToPath(new URL('.', import.meta.url));
const outDir = resolve(here, '../hub/app/static');

/** One id per build: the service worker cache, `<meta name="hm-build">` in index.html (the Hub reports it in
 * /healthz) and `__HM_BUILD__` in the bundle (lib/update.ts reloads the page when the Hub serves another one). */
const BUILD_ID = new Date().toISOString().replace(/[-:.TZ]/g, '');
/** The version (`VERSION` at the root of the repository; CHANGELOG.md says what it brought): «Меню» shows it. */
const VERSION = existsSync(resolve(here, '../VERSION')) ? readFileSync(resolve(here, '../VERSION'), 'utf8').trim() : 'dev';

function buildId(): Plugin {
  return {
    name: 'homemusic-build-id',
    apply: 'build',
    transformIndexHtml: () => [{ tag: 'meta', attrs: { name: 'hm-build', content: BUILD_ID }, injectTo: 'head' }],
    closeBundle() {
      const file = resolve(outDir, 'sw.js');
      if (!existsSync(file)) return;
      // the app's page, in the worker itself: given without opening its store (`public/sw.js`, `shell`)
      const page = readFileSync(resolve(outDir, 'index.html'), 'utf8');
      const assetsDir = resolve(outDir, 'assets');
      const allAssets = existsSync(assetsDir)
        ? readdirSync(assetsDir).map((name) => `/assets/${name}`)
        : [];
      const htmlAssets = [...new Set([...page.matchAll(/(?:src|href)="(\/assets\/[^"]+)"/g)].map((m) => m[1]))];
      // Core offline-capable screens + shared runtime chunks so offline listening works right after a SW update.
      const OFFLINE_CHUNK = /^\/assets\/(?:index|vendor-|playback|shell-ui|Home|Library|MediaLibrary|Playlists|Player|Offline|Lyrics|ListBar|QueueList|catalog|TrackMenu|PlaylistsButton|ContextMenu)-[^/]+\.(?:js|css)$/;
      const offlineAssets = [...new Set([...htmlAssets, ...allAssets.filter((p) => OFFLINE_CHUNK.test(p))])];
      writeFileSync(file, readFileSync(file, 'utf8')
        .replace('__BUILD_ID__', BUILD_ID)
        .replace("'__SHELL_HTML__'", () => JSON.stringify(page))
        .replace("'__OFFLINE_ASSETS__'", () => JSON.stringify(offlineAssets))
        .replace("'__BUILD_ASSETS__'", () => JSON.stringify(allAssets)));
    },
  };
}

const backend = 'http://localhost:8080';

export default defineConfig(({ command, mode }) => ({
  plugins: [react(), tailwindcss(), buildId(), ...(mode === 'mock' ? [mockApi()] : [])],
  define: { __HM_BUILD__: JSON.stringify(command === 'build' ? BUILD_ID : 'dev'), __HM_VERSION__: JSON.stringify(VERSION) },
  build: {
    outDir,
    emptyOutDir: true,
    target: 'es2022',
    assetsDir: 'assets',
    rolldownOptions: {
      output: {
        codeSplitting: {
          minSize: 20_000,
          groups: [
            { name: 'vendor-react', test: /node_modules[\\/](react|react-dom|scheduler)[\\/]/, priority: 30 },
            { name: 'vendor-ui', test: /node_modules[\\/](@tanstack|@floating-ui|idb)[\\/]/, priority: 20 },
            { name: 'playback', test: /[\\/]src[\\/](?:api[\\/]|lib[\\/](?:listen|offline|heard|plays|outbox|wave|manualQueue|playback|audioBlobs|deviceFiles|formats|query|reach|events|stars|tags|inPlaylists|dislikes|nativeAndroid|versionLabels))/, priority: 15 },
            { name: 'shell-ui', test: /[\\/]src[\\/]components[\\/](?:ui|Icon|ContextMenu|TrackTitle|LibraryMarks|PageHero|PlaylistsButton|TrackMenu|Album|Artist)\.tsx$/, priority: 10 },
          ],
        },
      },
    },
  },
  server: {
    port: 5173,
    proxy:
      mode === 'mock'
        ? undefined
        : {
            '/api': { target: backend, changeOrigin: false },
            '/share-target': { target: backend, changeOrigin: false },
            '/healthz': { target: backend, changeOrigin: false },
          },
  },
}));
