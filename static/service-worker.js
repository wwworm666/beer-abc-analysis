/**
 * Service Worker для PWA виджета Beer ABC Dashboard
 * Стратегия кэширования:
 * - Код приложения (JS, CSS): Network-first — всегда свежий онлайн, кэш только офлайн-фолбэк.
 *   (Раньше было Cache-first и старый билд датапикера/дашборда залипал в кэше навсегда.)
 * - Неизменяемая статика (шрифты, иконки, картинки): Cache-first.
 * - API запросы: Network-first с fallback на кэш.
 * - HTML страницы: Network-first.
 *
 * Версии кэшей завязаны на CACHE_VERSION: подняли версию -> activate чистит все старые
 * кэши (включая залипший JS) на следующей активации воркера.
 */

const CACHE_VERSION = 'v3';
const CACHE_NAME = `beer-abc-${CACHE_VERSION}`;
const STATIC_CACHE = `beer-abc-static-${CACHE_VERSION}`;
const API_CACHE = `beer-abc-api-${CACHE_VERSION}`;

// Ресурсы для предварительного кэширования
const STATIC_ASSETS = [
    '/me',
    '/dashboard/widget',
    '/static/manifest.json',
    '/static/js/widget/revenue_widget.js',
    '/static/dashboard/styles/widget.css',
    '/static/dashboard/styles/variables.css',
    '/static/dashboard/styles/base.css',
    '/static/fonts/IBMPlexMono/IBMPlexMono-Regular.woff2',
    '/static/fonts/IBMPlexMono/IBMPlexMono-Bold.woff2',
    '/static/logo.jpg'
];

// Установка Service Worker
self.addEventListener('install', (event) => {
    console.log('[SW] Install');
    event.waitUntil(
        caches.open(STATIC_CACHE)
            .then((cache) => {
                console.log('[SW] Pre-caching static assets');
                return cache.addAll(STATIC_ASSETS);
            })
            .catch((error) => {
                console.error('[SW] Pre-cache failed:', error);
            })
    );
    self.skipWaiting();
});

// Активация Service Worker
function isExplorerRequest(url) {
    return url.origin === self.location.origin &&
        (url.pathname === '/explorer' || url.pathname === '/explorer/' ||
         url.pathname.startsWith('/api/explorer/'));
}

// В прежних версиях Cache Storage мог сохранить список с фильтрами и ID отчётов.
// Удаляем такие записи отдельно, чтобы сохранить офлайн-ресурсы виджета.
async function removeExplorerCopies(cacheName) {
    const cache = await caches.open(cacheName);
    const requests = await cache.keys();
    await Promise.all(requests.filter(request => isExplorerRequest(new URL(request.url)))
        .map(request => cache.delete(request, { ignoreVary: true })));
}

self.addEventListener('activate', (event) => {
    console.log('[SW] Activate');
    event.waitUntil(
        caches.keys()
            .then((cacheNames) => {
                return Promise.all(
                    cacheNames.map((cacheName) => {
                        if (cacheName !== STATIC_CACHE && cacheName !== API_CACHE) {
                            console.log('[SW] Deleting old cache:', cacheName);
                            return caches.delete(cacheName);
                        }
                        return removeExplorerCopies(cacheName);
                    })
                );
            })
            .then(() => {
                console.log('[SW] Claiming clients');
                return self.clients.claim();
            })
    );
});

// Перехват запросов
self.addEventListener('fetch', (event) => {
    const { request } = event;
    const url = new URL(request.url);

    // Игнорируем не-GET запросы
    if (request.method !== 'GET') {
        return;
    }

    // Чужие origin (CDN-библиотеки и т.п.) не трогаем — пусть браузер сам кэширует.
    // Иначе их легко залочить в свой кэш устаревшими/opaque-ответами.
    if (url.origin !== self.location.origin) {
        return;
    }

    // Списки личных отчётов и данные страницы всегда зависят от текущей сессии.
    if (isExplorerRequest(url)) return;

    // API запросы - Network-first с fallback на кэш
    if (url.pathname.startsWith('/api/')) {
        console.log('[SW] API request:', url.pathname);
        event.respondWith(networkFirstStrategy(request, API_CACHE));
        return;
    }

    // Неизменяемая статика (шрифты, иконки, картинки) - Cache-first (быстро, безопасно).
    if (isImmutableAsset(url.pathname)) {
        console.log('[SW] Immutable asset:', url.pathname);
        event.respondWith(cacheFirstStrategy(request, STATIC_CACHE));
        return;
    }

    // Код приложения (JS/CSS) и HTML-страницы - Network-first.
    // Свежий билд приезжает сразу же; кэш используется только как офлайн-фолбэк.
    console.log('[SW] App resource (network-first):', url.pathname);
    event.respondWith(networkFirstStrategy(request, STATIC_CACHE));
});

/**
 * Неизменяемые ресурсы, которые безопасно отдавать из кэша (имя файла = содержимое).
 * JS/CSS сюда НЕ входят — они должны обновляться сразу после деплоя.
 */
function isImmutableAsset(pathname) {
    const immutableExtensions = [
        '.woff2', '.woff', '.ttf', '.eot',
        '.png', '.jpg', '.jpeg', '.gif', '.svg', '.ico'
    ];
    return immutableExtensions.some(ext => pathname.endsWith(ext));
}

/**
 * Network-first стратегия: сначала сеть, потом кэш
 */
async function networkFirstStrategy(request, cacheName) {
    try {
        console.log('[SW] Network-first: fetching from network');
        const networkResponse = await fetch(request);

        // Кэшируем успешные ответы
        if (networkResponse.ok) {
            const cache = await caches.open(cacheName);
            cache.put(request, networkResponse.clone());
        }

        return networkResponse;
    } catch (error) {
        console.log('[SW] Network failed, trying cache:', error.message);

        const cachedResponse = await caches.match(request);
        if (cachedResponse) {
            console.log('[SW] Serving from cache');
            return cachedResponse;
        }

        // Fallback для офлайн режима. Адрес именно '/me', а не '/': главная
        // отдаёт 302, а редирект в кэш не попадает вовсе (навигационный fetch
        // идёт с redirect:'manual' и возвращает opaqueredirect, ok === false).
        // Проверка на промах обязательна: caches.match отдаёт undefined, а
        // respondWith(undefined) браузер считает сетевой ошибкой — вместо
        // запасной страницы человек увидел бы «нет соединения».
        if (request.headers.get('accept')?.includes('text/html')) {
            const offlineFallback = await caches.match('/me');
            if (offlineFallback) {
                console.log('[SW] Returning offline fallback');
                return offlineFallback;
            }
        }

        return new Response('Offline', { status: 503 });
    }
}

/**
 * Cache-first стратегия: сначала кэш, потом сеть
 */
async function cacheFirstStrategy(request, cacheName) {
    const cachedResponse = await caches.match(request);

    if (cachedResponse) {
        console.log('[SW] Serving from cache');

        // Обновляем кэш в фоне (stale-while-revalidate)
        fetch(request)
            .then((networkResponse) => {
                if (networkResponse.ok) {
                    caches.open(cacheName)
                        .then((cache) => cache.put(request, networkResponse));
                }
            })
            .catch(() => {
                // Игнорируем ошибки сети
            });

        return cachedResponse;
    }

    try {
        console.log('[SW] Cache miss, fetching from network');
        const networkResponse = await fetch(request);

        if (networkResponse.ok) {
            const cache = await caches.open(cacheName);
            cache.put(request, networkResponse.clone());
        }

        return networkResponse;
    } catch (error) {
        console.error('[SW] Fetch failed:', error.message);
        return new Response('Offline', { status: 503 });
    }
}
