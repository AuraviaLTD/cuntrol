// Service worker of the inbox only (scope /inbox/). It shows pushes and opens the card.
self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', event => event.waitUntil(self.clients.claim()));

self.addEventListener('push', event => {
  let data = {};
  try { data = event.data ? event.data.json() : {}; } catch (_) { data = {body: event.data ? event.data.text() : ''}; }
  event.waitUntil(self.registration.showNotification(data.title || 'Posteingang', {
    body: data.body || '', tag: data.tag || 'inbox', renotify: true,
    icon: 'icon-192.png', badge: 'icon-192.png', data: {url: data.url || './'}
  }));
});

self.addEventListener('notificationclick', event => {
  event.notification.close();
  const scope = self.registration.scope;
  let url = new URL((event.notification.data || {}).url || './', scope).href;
  if (!url.startsWith(scope)) url = scope;
  event.waitUntil((async () => {
    const windows = await self.clients.matchAll({type: 'window', includeUncontrolled: true});
    for (const client of windows) {
      if (client.url.startsWith(scope)) {
        await client.focus();
        client.postMessage({type: 'open', url});
        return;
      }
    }
    await self.clients.openWindow(url);
  })());
});
