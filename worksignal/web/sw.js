// No private records or responses are cached or queued offline.
self.addEventListener('install',()=>self.skipWaiting());
self.addEventListener('activate',e=>e.waitUntil(self.clients.claim()));
self.addEventListener('fetch',e=>{
 if(e.request.mode==='navigate')e.respondWith(fetch(e.request).catch(()=>new Response('<!doctype html><html lang="de"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Worksignal · Offline</title><body><h1>Keine Verbindung zum Arbeitsraum</h1><p>Prüfe Tailscale und ob dein Desktop eingeschaltet ist. Antworten werden offline nicht gesendet.</p><button onclick="location.reload()">Erneut versuchen</button></body></html>',{headers:{'Content-Type':'text/html; charset=utf-8'}})));
});
