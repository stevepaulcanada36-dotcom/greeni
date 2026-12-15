// Greeni service worker: shows order updates sent by Web Push and opens the page they point to.
self.addEventListener('push', (event) => {
  let data = {title: 'Greeni', body: '', url: '/'};
  try { data = Object.assign(data, event.data.json()); } catch (e) { /* plain text push */ }
  event.waitUntil(self.registration.showNotification(data.title, {
    body: data.body, icon: '/static/icon.svg', badge: '/static/icon.svg', data: {url: data.url},
  }));
});

self.addEventListener('notificationclick', (event) => {
  event.notification.close();
  const url = new URL((event.notification.data && event.notification.data.url) || '/', self.location.origin);
  if (url.origin !== self.location.origin) return;   // only ever open Greeni's own pages
  event.waitUntil(clients.matchAll({type: 'window', includeUncontrolled: true}).then((list) => {
    for (const c of list) { if (c.url.startsWith(self.location.origin)) { c.navigate(url.href); return c.focus(); } }
    return clients.openWindow(url.href);
  }));
});
