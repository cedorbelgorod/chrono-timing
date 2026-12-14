/* Service worker «Хронометража»: рабочий офлайн-режим PWA (задача D2).
 *
 * Правила кэша:
 *   /static/*?v=…    — network-first + запись (каркасные CSS/JS с версией);
 *   /static/*        — cache-first + запись в кэш (иконки, timers, wakelock);
 *   навигации/страницы — network-first с записью успешного ответа;
 *   POST, /api/*, polling- и JSON-эндпоинты — всегда напрямую в сеть.
 *
 * Версия кэша: при релизе, меняющем static/* или разметку, увеличьте CACHE_NAME.
 * activate удаляет старые кэши chrono-*, поэтому устаревший HTML не всплывёт.
 * Версионированные (?v=) ассеты additionally всегда проверяются по сети,
 * поэтому новый релиз не «застревает» в старом прекэше.
 */
const CACHE_NAME = 'chrono-v3';
const CACHE_PREFIX = 'chrono-';

/* Лёгкая оболочка. Страницы и данные сюда не кладём: они кэшируются только
   по факту успешного сетевого ответа (network-first), иначе прекэш навсегда
   зафиксировал бы устаревшую разметку или устаревшие данные. */
const PRECACHE_URLS = [
  '/static/icon-192.png',
  '/static/icon-512.png',
  '/static/timers.js',
  '/static/wakelock.js',
  '/static/chrono-ui.css',
  '/static/chrono-ui.js',
  '/static/manifest.json'
];

/* Эти запросы не кэшируются никогда: мутации и polling/JSON-эндпоинты.
   Если отдать их из кэша, судья увидит устаревшие данные как «живые» (B9). */
const NETWORK_ONLY = [
  '/api/',
  '/api/offline/',
  '/manual/action',
  '/manual/start/action',
  '/manual/active',
  '/manual/start/data',
  '/races/data',
  '/dashboard/data',
  '/auto/log',
  '/auto/detail_rows',
  '/auto/lap_compare',
  '/finish-screen/data',
  '/results/details'
];

function isNetworkOnly(pathname) {
  return NETWORK_ONLY.some(function (prefix) {
    return pathname === prefix || pathname.indexOf(prefix) === 0;
  });
}

/* Перехватываем только GET своего origin и только http(s).
   Всё остальное (POST/PUT/DELETE, чужой origin, data:/blob:) идёт в сеть
   напрямую — мутации нельзя ни кэшировать, ни подменять. */
function isBypassed(request) {
  if (request.method !== 'GET') return true;
  var url;
  try {
    url = new URL(request.url);
  } catch (e) {
    return true;
  }
  if (url.origin !== self.location.origin) return true;
  if (url.protocol !== 'http:' && url.protocol !== 'https:') return true;
  return isNetworkOnly(url.pathname);
}

self.addEventListener('install', function (event) {
  event.waitUntil((async function () {
    var cache = await caches.open(CACHE_NAME);
    // Каждый ресурс кладём отдельно: одна недоступная иконка не должна
    // срывать установку service worker и оставлять судью без офлайна.
    await Promise.all(PRECACHE_URLS.map(function (url) {
      return cache.add(url).catch(function () { return null; });
    }));
    await self.skipWaiting();
  })());
});

self.addEventListener('activate', function (event) {
  event.waitUntil((async function () {
    var keys = await caches.keys();
    await Promise.all(keys.map(function (key) {
      if (key.indexOf(CACHE_PREFIX) === 0 && key !== CACHE_NAME) {
        return caches.delete(key);
      }
      return null;
    }));
    await self.clients.claim();
  })());
});

self.addEventListener('fetch', function (event) {
  var request = event.request;
  if (isBypassed(request)) return; // напрямую в сеть, без respondWith

  var url;
  try {
    url = new URL(request.url);
  } catch (e) {
    return;
  }

  if (url.pathname.indexOf('/static/') === 0) {
    // Каркасные CSS/JS подключаются с ?v=<версия>: их нельзя отдавать cache-first
    // по ignoreSearch — иначе после релиза браузер получит СТАРЫЙ прекэш и
    // проигнорирует новую версию (бургер/шапка/тема «застревают»). Для них
    // network-first с кэш-фолбэком; остальные static — cache-first.
    if (url.searchParams.has('v')) {
      event.respondWith(networkFirstAsset(request));
    } else {
      event.respondWith(cacheFirst(request));
    }
    return;
  }

  // Кэшируем только полноценные страницы. JSON/fetch-GET (polling) не трогаем:
  // они должны каждый раз идти в сеть и честно показывать «нет связи».
  if (request.mode === 'navigate' || request.destination === 'document') {
    event.respondWith(networkFirst(request));
  }
});

async function cacheFirst(request) {
  try {
    var cached = await caches.match(request);
    // Каркасные CSS/JS подключаются с ?v=<версия>, а в прекэше лежат без
    // query — без ignoreSearch офлайн-оболочка не нашла бы их.
    if (!cached) cached = await caches.match(request, { ignoreSearch: true });
    if (cached) return cached;
  } catch (e) { /* повреждённый кэш — просто идём в сеть */ }

  try {
    var response = await fetch(request);
    if (response && response.ok) {
      try {
        var cache = await caches.open(CACHE_NAME);
        await cache.put(request, response.clone());
      } catch (e) { /* запись не критична для ответа */ }
    }
    return response;
  } catch (e) {
    return offlineResponse('asset');
  }
}

async function networkFirstAsset(request) {
  try {
    var response = await fetch(request);
    if (response && response.ok) {
      try {
        var cache = await caches.open(CACHE_NAME);
        await cache.put(request, response.clone());
      } catch (e) { /* запись не критична */ }
    }
    return response;
  } catch (e) {
    try {
      var cached = await caches.match(request);
      if (!cached) cached = await caches.match(request, { ignoreSearch: true });
      if (cached) return cached;
    } catch (e2) { /* кэш недоступен */ }
    return offlineResponse('asset');
  }
}

async function networkFirst(request) {
  try {
    var response = await fetch(request);
    // Редирект (например, на /login) не кэшируем под исходным URL:
    // иначе офлайн отдаст страницу входа вместо запрошенной.
    if (response && response.ok && !response.redirected) {
      try {
        var cache = await caches.open(CACHE_NAME);
        await cache.put(request, response.clone());
      } catch (e) { /* запись не критична для ответа */ }
    }
    return response;
  } catch (e) {
    try {
      var cached = await caches.match(request, { ignoreSearch: true });
      if (cached) return cached;
    } catch (e2) { /* кэш недоступен */ }
    return offlineResponse('page');
  }
}

function offlineResponse(kind) {
  if (kind === 'page') {
    var html = '<!doctype html><html lang="ru"><head><meta charset="utf-8">' +
      '<meta name="viewport" content="width=device-width, initial-scale=1">' +
      '<title>Нет связи</title><style>' +
      'body{font-family:system-ui,sans-serif;margin:0;padding:24px;background:#f4f6f8;color:#222}' +
      'main{max-width:420px;margin:10vh auto;background:#fff;border:1px solid #e5e7eb;' +
      'border-radius:12px;padding:20px}h1{font-size:18px;margin:0 0 8px}' +
      'p{margin:0 0 12px;color:#374151}button{font:inherit;padding:10px 14px;' +
      'border-radius:8px;border:0;background:#2563eb;color:#fff}' +
      '</style></head><body><main><h1>Нет связи</h1>' +
      '<p>Эта страница ещё не открывалась на устройстве, а сеть сейчас недоступна.</p>' +
      '<p>Данные на уже открытых экранах могут быть устаревшими — смотрите индикатор связи.</p>' +
      '<button onclick="location.reload()">Повторить</button></main></body></html>';
    return new Response(html, {
      status: 503,
      statusText: 'Offline',
      headers: { 'Content-Type': 'text/html; charset=utf-8' }
    });
  }
  return new Response('', { status: 503, statusText: 'Offline' });
}
