/* Recebe os avisos da Hot Assets, mesmo com a app fechada, e abre-a no sítio certo ao tocar. */
self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (e) => e.waitUntil(self.clients.claim()));
self.addEventListener("push", (e) => {
  let d = {};
  try { d = e.data.json(); } catch { /* aviso sem texto */ }
  const base = self.registration.scope;
  e.waitUntil(Promise.all([
    self.registration.showNotification(d.t || "Hot Assets", { body: d.x || "Há uma novidade na app.", icon: base + "icon-192.png", badge: base + "icon-192.png", lang: "pt-PT", data: { u: d.u || "#/" } }),
    self.clients.matchAll({ type: "window", includeUncontrolled: true }).then((v) => v.forEach((c) => c.postMessage({ aviso: d.t || "" }))),
  ]));
});
self.addEventListener("notificationclick", (e) => {
  e.notification.close();
  const u = String((e.notification.data || {}).u || "#/"), url = self.registration.scope + (u.startsWith("#/") ? u : "#/");
  e.waitUntil(self.clients.matchAll({ type: "window", includeUncontrolled: true }).then((v) => {
    const c = v.find((x) => x.url.startsWith(self.registration.scope));
    return c ? c.focus().then((f) => (f || c).postMessage({ ir: url })) : self.clients.openWindow(url);
  }));
});
