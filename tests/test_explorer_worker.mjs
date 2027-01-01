// Локальная проверка Service Worker без сетевых обращений. node tests/test_explorer_worker.mjs
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';

const origin = 'https://explorer.test';
const worker = readFileSync(new URL('../static/service-worker.js', import.meta.url), 'utf8');
const listeners = {};
const privates = ['/explorer', '/explorer?report=abcdef123456', '/api/explorer/saved',
    '/api/explorer/presets', '/api/explorer/values?field=DishName'];
const publicPaths = ['/dashboard/widget', '/static/js/explorer/page.js', '/api/example'];
const request = path => ({ url: new URL(path, origin).href, method: 'GET' });
const entries = [...privates, ...publicPaths].map(request);
let claimed = false;
let writes = 0;
let cacheReads = 0;
const storage = {
    keys: async () => entries.slice(),
    delete: async req => { entries.splice(entries.indexOf(req), 1); return true; },
    put: async () => { writes++; }
};
const context = {
    URL,
    self: {
        location: { origin },
        addEventListener: (key, fn) => { listeners[key] = fn; },
        clients: { claim() { claimed = true; } },
        skipWaiting() {}
    },
    caches: {
        keys: async () => [context.cacheName],
        open: async () => storage,
        match: async () => { cacheReads++; }
    },
    fetch: async () => ({ status: 200, ok: true, clone() { return this; } }),
    console: { log() {}, warn() {}, error() {} },
};
runInNewContext(worker + '\nthis.cacheName = API_CACHE;', context);
let ready;
listeners.activate({ waitUntil(task) { ready = task; } });
await ready;
assert.ok(claimed);
assert.deepEqual(entries, publicPaths.map(request), 'очистка должна затронуть только ответы конструктора');
for (const path of privates) {
    listeners.fetch({
        request: request(path),
        respondWith() { assert.fail('общий обработчик кэша перехватил ' + path); },
    });
}
assert.equal(cacheReads, 0);
assert.equal(writes, 0);
let reply;
listeners.fetch({ request: request('/api/example'), respondWith(promise) { reply = promise; } });
assert.equal((await reply).status, 200);
assert.equal(writes, 1, 'остальные ответы API сохраняются как раньше');
console.log('OK: старые записи удалены, новые ответы конструктора не попадают в общий кэш.');
