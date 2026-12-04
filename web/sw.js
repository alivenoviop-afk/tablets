/* Service worker PWA: офлайн-оболочка, данные всегда с сервера. */

const CACHE = "tablets-patient-v38";
// Оболочка без версионных query — версии ассетов инвалидируются версией CACHE.
// /guardian/ обязан быть здесь: иначе офлайн опекуну отдаётся страница пациента.
const SHELL = [
  "/",
  "/index.html",
  "/guardian/",
  "/guardian/index.html",
  "/manifest.json",
  "/icons/icon-192.png",
  "/icons/icon-512.png",
];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(CACHE)
      .then((c) =>
        // Не роняем установку, если какой-то файл недоступен
        Promise.all(
          SHELL.map((url) =>
            c.add(new Request(url, { cache: "reload" })).catch(() => undefined)
          )
        )
      )
      .then(() => self.skipWaiting())
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", (event) => {
  const url = new URL(event.request.url);
  // API не кэшируем: вердикты и дозы должны быть живыми
  if (url.pathname.startsWith("/api/")) return;
  if (event.request.method !== "GET") return;

  event.respondWith(
    fetch(event.request)
      .then((response) => {
        // Кэшируем только успешные ответы: иначе 5xx уезжает в кэш
        // и продержится до следующей версии CACHE.
        const cacheable =
          response.ok && (response.type === "basic" || response.type === "default");
        if (cacheable) {
          const copy = response.clone();
          // waitUntil — без него запись могут оборвать при закрытии вкладки
          event.waitUntil(caches.open(CACHE).then((c) => c.put(event.request, copy)));
        }
        return response;
      })
      .catch(() =>
        caches.match(event.request).then((hit) => hit || caches.match("/index.html"))
      )
  );
});

/* ---------- Push-уведомления (Web Push) ---------- */

self.addEventListener("push", (event) => {
  let data = { title: "💊 Контроль приёма", body: "Пора принять лекарство" };
  try {
    if (event.data) data = { ...data, ...event.data.json() };
  } catch (e) {
    if (event.data) data.body = event.data.text();
  }
  event.waitUntil(
    self.registration.showNotification(data.title, {
      body: data.body,
      icon: "/icons/icon-192.png",
      tag: data.tag || "dose",
      data: { url: data.url || "/" },
    })
  );
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const target = (event.notification.data && event.notification.data.url) || "/";
  event.waitUntil(
    clients.matchAll({ type: "window", includeUncontrolled: true }).then((list) => {
      for (const client of list) {
        if ("focus" in client) return client.focus();
      }
      return clients.openWindow(target);
    })
  );
});
