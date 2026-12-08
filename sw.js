const C="xm-mobile-v1";
const BASE=["./","index.html","manifest.webmanifest","icon-192.png","icon-512.png","data.json"];
self.addEventListener("install",e=>{e.waitUntil(caches.open(C).then(c=>c.addAll(BASE)));self.skipWaiting()});
self.addEventListener("activate",e=>e.waitUntil(caches.keys().then(k=>Promise.all(k.filter(n=>n!==C).map(n=>caches.delete(n)))).then(()=>self.clients.claim())));
// Primero la red; si no hay conexión, la última copia guardada
self.addEventListener("fetch",e=>{
  if(e.request.method!=="GET"||new URL(e.request.url).origin!==location.origin)return;
  e.respondWith(fetch(e.request).then(r=>{if(r.ok){const copia=r.clone();caches.open(C).then(c=>c.put(e.request,copia))}return r})
    .catch(()=>caches.match(e.request,{ignoreSearch:true})));
});
