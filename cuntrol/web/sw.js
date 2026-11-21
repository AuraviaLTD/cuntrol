// No private records or responses are cached or queued offline.
self.addEventListener('install',()=>self.skipWaiting());
self.addEventListener('activate',e=>e.waitUntil(self.clients.claim()));
self.addEventListener('fetch',e=>{
 if(e.request.mode==='navigate')e.respondWith(fetch(e.request).catch(()=>new Response('<!doctype html><html lang="de"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Cuntrol · Offline</title><body><h1>Keine Verbindung zum Arbeitsraum</h1><p>Prüfe Tailscale und ob dein Desktop eingeschaltet ist. Antworten werden offline nicht gesendet.</p><button onclick="location.reload()">Erneut versuchen</button></body></html>',{headers:{'Content-Type':'text/html; charset=utf-8'}})));
});

self.addEventListener('notificationclick', event => {
 if (!['coding-gpu-ready-','coding-gpu-expiry-'].some(prefix => event.notification.tag.startsWith(prefix))) return;
 event.notification.close();
 event.waitUntil((async () => {
  const target = new URL('/coding-gpu', self.location.origin);
  const windows = await self.clients.matchAll({type:'window', includeUncontrolled:true});
  const existing = windows.find(client => new URL(client.url).pathname === target.pathname);
  if (existing) return existing.focus();
  return self.clients.openWindow(target.href);
 })());
});
