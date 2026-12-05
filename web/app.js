/* Контроль приёма лекарства — одна PWA на три роли:
   пациент / опекун (single) / опекун организации (corporate). */

"use strict";

const APP_MODE = window.APP_MODE || "both";
const STORE_TOKEN = "token_" + APP_MODE;
const STORE_USER = "user_" + APP_MODE;

// ---------- состояние ----------

const S = {
  token: localStorage.getItem(STORE_TOKEN) || "",
  user: JSON.parse(localStorage.getItem(STORE_USER) || "null"),
  view: "login",
  authTab: "login",
  profilePatientId: null,
  editMedId: null,
  guardianDay: null,  // выбранный день в календаре опекуна (YYYY-MM-DD)
  openMedForm: false, // открыть форму лекарства после перехода в профиль
  intake: null,       // диалог приёма: {meal: bool|null, pill: object|null}
  meds: [],
  schedule: [],
  notifTimers: [],
  notifTicker: null,
  scheduledNotifs: {},
  missedNotified: {},
  pushSubscribed: false,
  session: null,     // текущая сессия верификации
  dose: null,
  camera: null,      // MediaStream
  frameTimer: null,
  pollTimer: null,
  events: [],        // события, отправленные в текущей сессии
  autoMode: null,    // null | true | false (false = ручной режим)
  authMode: null,    // demo | google
};

const EVENT_LABELS = {
  pill_in_hand: "Таблетка в руке",
  hand_to_mouth: "Поднесён ко рту",
  mouth_open: "Рот открыт",
  swallow: "Глоток",
  pill_gone: "Таблетка исчезла",
  pill_remaining: "⚠ Таблетка осталась в ладони",
  hand_to_pocket: "⚠ Рука ушла в карман",
  hand_concealed: "⚠ Ладонь закрыта второй рукой",
  pill_placed: "⚠ Таблетка положена на стол",
  pill_type: "Тип таблетки",
  face_tension: "⚠ Напряжение лица",
  gaze_aversion: "⚠ Взгляд в сторону",
  lip_press: "⚠ Сжатые губы",
  fake_smile: "⚠ Асимметричная улыбка",
  dose_dispensed: "Доза выдана",
};

const REASON_TEXT = {
  NO_PILL_SEEN: "таблетка не была обнаружена в руке",
  NO_HAND_TO_MOUTH: "рука не подносилась ко рту",
  NO_SWALLOW: "глоток не зафиксирован",
  PILL_REMAINING: "таблетка осталась в ладони после поднесения",
  CONCEALED_TO_POCKET: "рука с таблеткой ушла в карман или за спину",
  HAND_COVERED: "ладонь была закрыта второй рукой",
  PILL_PLACED: "таблетка положена на поверхность",
  PILL_TYPE_MISMATCH: "тип таблетки не совпадает с назначенным",
  FACE_TENSION: "напряжение лица при приёме",
  GAZE_AVERSION: "взгляд был отведён в сторону",
  LIP_PRESS: "губы были сжаты вместо глотка",
  FAKE_SMILE: "асимметричная улыбка — признак имитации",
  INCOMPLETE_EVIDENCE: "недостаточно данных для подтверждения",
};

const VERDICT_TEXT = {
  taken: "ПРИНЯТО",
  missed: "НЕ ПРИНЯТО",
  suspicious: "ПОДОЗРИТЕЛЬНО",
  pending: "ИДЁТ ПРОВЕРКА",
};

// ---------- API ----------

const REQUEST_TIMEOUT_MS = 15000;

/** fetch с таймаутом: молчащий сервер не должен вешать экран навсегда. */
async function fetchWithTimeout(url, options = {}, timeoutMs = REQUEST_TIMEOUT_MS) {
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), timeoutMs);
  try {
    return await fetch(url, { ...options, signal: ctrl.signal });
  } catch (e) {
    if (e && e.name === "AbortError") {
      throw new Error("Сервер не отвечает — проверьте соединение");
    }
    throw new Error("Нет связи с сервером. Попробуйте ещё раз.");
  } finally {
    clearTimeout(timer);
  }
}

// Одновременных 401 может быть много (кадры каждые 700 мс + опрос сессии).
// Без single-flight второй refresh инвалидирует токен первого → разлогин.
let refreshInFlight = null;

async function refreshSession() {
  if (!refreshInFlight) {
    refreshInFlight = fetchWithTimeout("/api/v1/auth/refresh", {
      method: "POST",
      credentials: "include",
    })
      .then((r) => r.ok)
      .catch(() => false)
      .finally(() => { refreshInFlight = null; });
  }
  return refreshInFlight;
}

async function api(method, path, body, _canRefresh = true) {
  const headers = { "Content-Type": "application/json" };
  if (S.token && S.token !== "-") headers.Authorization = "Bearer " + S.token;
  const response = await fetchWithTimeout("/api/v1" + path, {
    method,
    headers,
    credentials: "include",
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (response.status === 401 && _canRefresh && !path.startsWith("/auth/")) {
    if (await refreshSession()) return api(method, path, body, false);
  }
  if (response.status === 401) {
    logout();
    throw new Error("Сессия истекла — войдите заново");
  }
  const data = await response.json().catch(() => null);
  if (!response.ok) {
    const detail = data && data.detail;
    throw new Error(typeof detail === "string" ? detail : "Ошибка " + response.status);
  }
  return data;
}

function saveSession(token, user) {
  S.token = token;
  S.user = user;
  localStorage.setItem(STORE_TOKEN, token);
  localStorage.setItem(STORE_USER, JSON.stringify(user));
}

async function logout() {
  try {
    await fetch("/api/v1/auth/logout", { method: "POST", credentials: "include" });
  } catch (e) { /* сеть может быть недоступна — чистим локально */ }
  stopCamera();
  clearTimers();
  S.token = "";
  S.user = null;
  // Чистим данные пользователя целиком: иначе напоминания о приёме
  // и расписание предыдущего жильца переживут выход.
  S.schedule = [];
  S.meds = [];
  S.dose = null;
  S.session = null;
  S.events = [];
  S.profilePatientId = null;
  S.editMedId = null;
  S.authMode = null;
  S.pushSubscribed = false;
  S.missedNotified = {};
  S.scheduledNotifs = {};
  localStorage.removeItem(STORE_TOKEN);
  localStorage.removeItem(STORE_USER);
  S.view = "login";
  render();
}

// ---------- утилиты ----------

const $ = (sel) => document.querySelector(sel);
const esc = (s) =>
  String(s ?? "").replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c])
  );

/** Карточка ошибки сети с кнопкой «Повторить» — вместо тупого текста. */
function errorCard(message) {
  return `
    <div class="card">
      <p>${esc(message)}</p>
      <button class="block" onclick="render()">Повторить</button>
    </div>`;
}

function toast(message) {
  const el = $("#toast");
  el.textContent = message;
  el.hidden = false;
  clearTimeout(toast._t);
  toast._t = setTimeout(() => (el.hidden = true), 3200);
}

/**
 * Обёртка кнопки от двойного нажатия: пока обработчик работает,
 * повторные клики игнорируются. Иначе двойной тап по «Принять сейчас»
 * создаёт две дозы и две сессии, по «Создать аккаунт» — два аккаунта.
 */
function guard(btn, handler) {
  let busy = false;
  return async (...args) => {
    if (busy) return;
    busy = true;
    if (btn) btn.disabled = true;
    try {
      return await handler(...args);
    } finally {
      busy = false;
      if (btn && document.contains(btn)) btn.disabled = false;
    }
  };
}

function clearTimers() {
  if (S.frameTimer) clearInterval(S.frameTimer);
  if (S.pollTimer) clearInterval(S.pollTimer);
  S.frameTimer = null;
  S.pollTimer = null;
  stopNotifications();
}

function tag(status) {
  return `<span class="tag ${esc(status)}">${esc(
    status === "open" ? "открыта" : status
  )}</span>`;
}

function modeLabel() {
  if (!S.user) return "";
  const role = { patient: "пациент", guardian: "опекун", staff: "сотрудник", org_admin: "админ организации" }[S.user.role] || S.user.role;
  const mode = S.user.org_id ? "корп. режим" : S.user.role === "patient" ? "" : "одиночный режим";
  return `${S.user.username} · ${role}${mode ? " · " + mode : ""}`;
}

// ---------- экран входа ----------

function loginView() {
  const isPatient = APP_MODE === "patient";
  return `
    <div class="card">
      <h1>${isPatient ? "Приложение пенсионера" : "Панель опекуна"}</h1>
      <p class="muted">MVP без авторизации — вход в один клик</p>
      <div id="auth-panel" class="grid"></div>
    </div>`;
}

function loginPanelHtml() {
  const isPatient = APP_MODE === "patient";
  return `
    <button class="block role-btn" id="demo-enter">
      <span class="role-emoji">${isPatient ? "💊" : "👥"}</span>
      <span class="role-title">${isPatient ? "Я пенсионер" : "Я опекун"}</span>
      <span class="role-caption">${isPatient ? "мои приёмы и напоминания" : "контроль приёма лекарств"}</span>
    </button>
    <div class="divider"></div>
    <a class="block alt-role" href="${isPatient ? "./guardian/" : "../"}">
      ${isPatient ? "👥 Открыть панель опекуна" : "💊 Открыть приложение пенсионера"} →
    </a>
    <p class="muted" style="margin-top:10px;text-align:center">
      Пароль и регистрация не нужны — это демо-режим.
    </p>`;
}

function renderAuthPanel() {
  const box = $("#auth-panel");
  if (!box) return;
  box.innerHTML = loginPanelHtml();
  bindDemoLogin();
}

function bindLogin() {
  renderAuthPanel();
}

function bindDemoLogin() {
  const enter = $("#demo-enter");
  if (!enter) return;
  enter.onclick = guard(enter, async () => {
    try {
      const role = APP_MODE === "patient" ? "patient" : "guardian";
      const data = await api("POST", "/auth/demo", { role });
      const me = await api("GET", "/auth/me?role=" + role);
      saveSession(data.token, me);
      S.view = homeViewFor(me.role);
      render();
      toast("Вы вошли: " + (me.display_name || me.username));
    } catch (e) {
      toast(e.message);
    }
  });
}


function homeViewFor(role) {
  return role === "patient" ? "patient" : "guardian";
}

// ---------- пациент ----------

const SCHED_STATUS_LABEL = {
  upcoming: "ждёт",
  due: "пора принять",
  taken: "принято",
  missed: "пропущено",
  suspicious: "проверить",
};

function schedTag(status) {
  const cls = { upcoming: "pending", due: "dispensed" }[status] || status;
  return `<span class="tag ${esc(cls)}">${esc(SCHED_STATUS_LABEL[status] || status)}</span>`;
}

function fmtTime(iso) {
  const d = new Date(iso);
  return String(d.getHours()).padStart(2, "0") + ":" + String(d.getMinutes()).padStart(2, "0");
}

function fmtDayTitle(iso) {
  const d = new Date(iso);
  const today = new Date(); today.setHours(0, 0, 0, 0);
  const that = new Date(d); that.setHours(0, 0, 0, 0);
  const diff = Math.round((that - today) / 86400000);
  if (diff === 0) return "Сегодня";
  if (diff === 1) return "Завтра";
  return d.toLocaleDateString("ru-RU", { weekday: "long", day: "numeric", month: "long" });
}

function groupByDay(items) {
  const groups = [];
  let current = null;
  items.forEach((o) => {
    const key = o.at.slice(0, 10);
    if (!current || current.key !== key) {
      current = { key, items: [] };
      groups.push(current);
    }
    current.items.push(o);
  });
  return groups;
}

async function fetchSchedule(days) {
  return api("GET", "/schedule?days=" + (days || 2));
}

function nextOccurrence(items) {
  const now = Date.now();
  return items.find((o) => new Date(o.at).getTime() + 120000 > now && o.status !== "taken") || null;
}

function countdownText(iso) {
  const diff = new Date(iso).getTime() - Date.now();
  if (diff <= 0) return "сейчас";
  const min = Math.floor(diff / 60000);
  if (min < 60) return "через " + min + " мин";
  const h = Math.floor(min / 60);
  if (h < 24) return "через " + h + " ч " + (min % 60) + " мин";
  return "через " + Math.floor(h / 24) + " дн";
}

async function patientView() {
  let doses = [], schedule = [];
  try {
    doses = await api("GET", "/doses");
    schedule = await fetchSchedule(2);
  } catch (e) {
    return errorCard(e.message);
  }
  S.schedule = schedule;
  // Кнопка уведомлений должна показывать реальное состояние подписки
  S.pushSubscribed = await hasPushSubscription();

  const next = nextOccurrence(schedule);
  const nextCard = next
    ? `<div class="item" style="border-left:3px solid var(--brand);padding-left:10px">
         <div>
           <strong>${esc(next.name)}${next.dosage ? " · " + esc(next.dosage) : ""}</strong>
           <div class="muted">${fmtDayTitle(next.at)} в ${fmtTime(next.at)} · ${countdownText(next.at)}</div>
           ${next.note ? `<div class="muted">${esc(next.note)}</div>` : ""}
         </div>
         ${schedTag(next.status)}
       </div>`
    : `<p class="muted">На ближайшие два дня приёмов не запланировано.</p>`;

  const groups = groupByDay(schedule);
  const menuRows = groups.length
    ? groups.map((g) => `
        <div class="sched-day">
          <div class="sched-day-title">${esc(fmtDayTitle(g.items[0].at))}</div>
          <div class="list">${g.items.map((o) => `
            <div class="item">
              <div>
                <strong>${fmtTime(o.at)} · ${esc(o.name)}</strong>
                <div class="muted">${esc(o.dosage || "")}${o.note ? " · " + esc(o.note) : ""}</div>
              </div>
              ${schedTag(o.status)}
            </div>`).join("")}
          </div>
        </div>`).join("")
    : `<p class="muted">Расписание не задано — опекун добавит его в профиле пациента.</p>`;

  const rows = doses.length
    ? doses
        .map(
          (d) => `
      <div class="item">
        <div>
          <strong>Отсек ${d.compartment}</strong>
          <div class="muted">${d.scheduled_at ? new Date(d.scheduled_at).toLocaleString("ru-RU") : "время не указано"}</div>
        </div>
        ${tag(d.status)}
      </div>`
        )
        .join("")
    : `<p class="muted">Доз пока нет. Нажмите «Принять сейчас», чтобы система открыла проверку.</p>`;

  const notifOn = "Notification" in window && Notification.permission === "granted";
  const notifLabel =
    S.pushSubscribed || notifOn
      ? "🔔 Уведомления включены"
      : "🔔 Включить уведомления";
  const notifHint = S.pushSubscribed
    ? "Напомним даже с закрытой вкладкой — за несколько минут до приёма."
    : notifOn
      ? "Нажмите ещё раз, чтобы напоминания приходили с закрытой вкладкой."
      : "Разрешите уведомления — напомним точно в назначенное время.";

  return `
    <div class="card">
      <h1>Мои приёмы</h1>
      <button class="block" id="take-now">▶ Принять сейчас</button>
      <p class="muted" style="margin-top:10px">
        Камера откроется на 60 секунд. Система проверит: таблетка в руке →
        поднесение ко рту → глоток. Если приём имитируется — будет «подозрительно».
      </p>
    </div>

    <div class="card">
      <h2>Ближайший приём</h2>
      ${nextCard}
      <div class="row" style="margin-top:12px">
        <button class="ghost" id="toggle-notif">${notifLabel}</button>
      </div>
      <p class="muted" id="notif-hint" style="margin-top:8px">${notifHint}</p>
    </div>

    <div class="card">
      <h2>Меню приёма</h2>
      <p class="muted" style="margin-top:-6px">Точное время, длительность курса и статус каждого приёма.</p>
      ${menuRows}
    </div>

    <div class="card">
      <h2>История</h2>
      <div class="list">${rows}</div>
    </div>

    <div class="card">
      <div class="row">
        <button class="ghost" id="p-profile">Мой аккаунт</button>
        <button class="ghost" id="p-logout">Выйти</button>
      </div>
    </div>`;
}

function bindPatient() {
  // таймеры уведомлений живут вне рендера — пересобираем при каждом входе в экран
  stopNotifications();
  if (S.schedule && S.schedule.length) armNotifications(S.schedule);
  speakNext(S.schedule);

  const hint = $("#notif-hint");
  if (hint) {
    // раз в 30 с обновляем статусы и таймер следующего приёма
    S.notifTicker = setInterval(async () => {
      if (S.view !== "patient") { stopNotifications(); return; }
      try {
        const schedule = await fetchSchedule(2);
        S.schedule = schedule;
        schedule.forEach((o) => scheduleOneNotification(o));
      } catch (e) { /* сеть мигнула — не мешаем */ }
    }, 30000);
  }

  // Пациенту нужен выход: на общем устройстве иначе сессия остаётся чужой.
  const pProfile = $("#p-profile");
  if (pProfile) pProfile.onclick = () => { S.view = "profile"; render(); };
  const pLogout = $("#p-logout");
  if (pLogout) pLogout.onclick = guard(pLogout, logout);

  const notifBtn = $("#toggle-notif");
  if (notifBtn) {
    notifBtn.onclick = guard(notifBtn, async () => {
      if (!("Notification" in window)) {
        toast("Уведомления не поддерживаются этим браузером");
        return;
      }

      // Уже включены — выключаем (и отписываемся от push на сервере)
      if (Notification.permission === "granted" && S.pushSubscribed) {
        await unsubscribePush();
        stopNotifications();
        S.pushSubscribed = false;
        toast("Уведомления выключены");
        render();
        return;
      }

      const perm = await Notification.requestPermission();
      if (perm !== "granted") {
        toast("Разрешение не выдано");
        return;
      }

      // Web Push — чтобы напоминание дошло с закрытой вкладки;
      // локальные таймеры остаются запасным вариантом.
      let pushed = false;
      try {
        await subscribePush();
        pushed = true;
        S.pushSubscribed = true;
      } catch (e) {
        console.warn("Web Push недоступен:", e && e.message);
      }
      if (S.schedule) armNotifications(S.schedule);
      toast(
        pushed
          ? "Уведомления включены — работают в фоне"
          : "Уведомления включены — напомним, пока открыта вкладка"
      );
      render();
    });
  }

  // Догон пропущенных: если приём сегодня уже пропущен, а мы только
  // открыли приложение — сообщаем об этом сразу, а не молчим.
  catchUpMissed(S.schedule || []);

  const btn = $("#take-now");
  if (!btn) return;
  btn.onclick = guard(btn, async () => {
    try {
      speak("Приём лекарства");
      // сначала диалог: сверка времени → пища → выбор таблетки,
      // и только потом камера
      S.intake = { meal: null, pill: null };
      S.view = "intake";
      render();
    } catch (e) {
      toast(e.message);
    }
  });
}

// ---------- уведомления о приёме ----------

function stopNotifications() {
  (S.notifTimers || []).forEach((t) => clearTimeout(t));
  S.notifTimers = [];
  if (S.notifTicker) clearInterval(S.notifTicker);
  S.notifTicker = null;
}

/**
 * Показывает уведомление.
 * На Android Chrome `new Notification()` бросает TypeError — там обязателен
 * `ServiceWorkerRegistration.showNotification`, поэтому сначала пробуем его.
 */
function showNotification(title, options) {
  speak(title); // вкладка открыта — проговариваем напоминание вслух
  const fallback = () => {
    try {
      new Notification(title, options);
    } catch (e) { /* уведомления недоступны — не роняем приложение */ }
  };
  if ("serviceWorker" in navigator && navigator.serviceWorker.getRegistration) {
    navigator.serviceWorker.getRegistration()
      .then((reg) => (reg ? reg.showNotification(title, options) : fallback()))
      .catch(fallback);
  } else {
    fallback();
  }
}

/** base64url → Uint8Array, как требует PushManager.subscribe. */
function urlBase64ToUint8Array(base64String) {
  const padding = "=".repeat((4 - (base64String.length % 4)) % 4);
  const base64 = (base64String + padding).replace(/-/g, "+").replace(/_/g, "/");
  const raw = atob(base64);
  const output = new Uint8Array(raw.length);
  for (let i = 0; i < raw.length; i++) output[i] = raw.charCodeAt(i);
  return output;
}

/**
 * Подписка на Web Push: сервер шлёт напоминание за несколько минут до приёма,
 * поэтому уведомление дойдёт, даже если вкладка закрыта.
 */
async function subscribePush() {
  if (!("serviceWorker" in navigator) || !("PushManager" in window)) {
    throw new Error("Браузер не поддерживает push-уведомления");
  }
  const info = await api("GET", "/push/vapid-public-key");
  if (!info.enabled || !info.key) {
    throw new Error("Уведомления не настроены на сервере");
  }
  const reg = await navigator.serviceWorker.ready;
  const sub = await reg.pushManager.subscribe({
    userVisibleOnly: true,
    applicationServerKey: urlBase64ToUint8Array(info.key),
  });
  await api("POST", "/push/subscribe", sub.toJSON());
}

async function unsubscribePush() {
  if (!("serviceWorker" in navigator) || !("PushManager" in window)) return;
  const reg = await navigator.serviceWorker.ready;
  const sub = await reg.pushManager.getSubscription();
  if (!sub) return;
  await sub.unsubscribe();
  try {
    await api("POST", "/push/unsubscribe", {});
  } catch (e) { /* сервер может быть недоступен — локально уже отписались */ }
}

/** Есть ли активная подписка — чтобы кнопка показывала верное состояние. */
async function hasPushSubscription() {
  if (!("serviceWorker" in navigator) || !("PushManager" in window)) return false;
  try {
    const reg = await navigator.serviceWorker.getRegistration();
    if (!reg) return false;
    return !!(await reg.pushManager.getSubscription());
  } catch (e) {
    return false;
  }
}

function fireDoseNotification(o, when) {
  const title = when === "overdue"
    ? "⚠ Приём пропущен"
    : "💊 Время приёма";
  const body = when === "overdue"
    ? `${o.name}${o.dosage ? ", " + o.dosage : ""} — не принято в ${fmtTime(o.at)}`
    : `${o.name}${o.dosage ? ", " + o.dosage : ""} — ${fmtDayTitle(o.at)} в ${fmtTime(o.at)}`;
  showNotification(title, {
    body,
    tag: "dose-" + o.schedule_id + "-" + o.at,
    icon: "/icons/icon-192.png",
  });
}

/**
 * Свежий статус точки расписания на момент срабатывания таймера.
 * Замыкание хранит статус на момент постановки — без этой проверки
 * принятая вовремя доза всё равно дала бы «ПРИЁМ ПРОПУЩЕН».
 */
function currentStatus(o) {
  const live = (S.schedule || []).find(
    (x) => x.schedule_id === o.schedule_id && x.at === o.at
  );
  return live ? live.status : o.status;
}

/** Ставит напоминание на одну точку расписания (идемпотентно). */
function scheduleOneNotification(o) {
  if (!("Notification" in window) || Notification.permission !== "granted") return;
  const key = "dose-" + o.schedule_id + "-" + o.at;
  S.notifTimers = S.notifTimers || [];
  S.scheduledNotifs = S.scheduledNotifs || {};
  if (S.scheduledNotifs[key]) return;

  const at = new Date(o.at).getTime();
  const now = Date.now();
  if (at + 120000 < now) return; // уже прошло — не напоминаем

  S.scheduledNotifs[key] = true;
  const stillPending = () => {
    const st = currentStatus(o);
    return st === "upcoming" || st === "due";
  };

  const delay = Math.max(at - now, 0);
  if (delay <= 2147483000) {
    S.notifTimers.push(setTimeout(() => {
      if (stillPending()) fireDoseNotification(o, "due");
    }, delay));
  }

  // через 60 мин после приёма — напоминание о пропуске
  const overdue = at + 60 * 60000 - now;
  if (overdue > 0 && overdue <= 2147483000) {
    S.notifTimers.push(setTimeout(() => {
      if (stillPending()) fireDoseNotification(o, "overdue");
    }, overdue));
  }
}

function armNotifications(items) {
  if (!("Notification" in window) || Notification.permission !== "granted") return;
  S.scheduledNotifs = {};
  (S.notifTimers || []).forEach((t) => clearTimeout(t));
  S.notifTimers = [];
  items.forEach((o) => scheduleOneNotification(o));
}

/**
 * Догон пропущенных приёмов: напоминание ставится только на будущее,
 * поэтому пропуски за сегодня иначе остались бы незамеченными.
 */
function catchUpMissed(items) {
  if (!("Notification" in window) || Notification.permission !== "granted") return;
  const today = new Date().toISOString().slice(0, 10);
  S.missedNotified = S.missedNotified || {};
  items
    .filter((o) => o.status === "missed" && o.at.slice(0, 10) === today)
    .forEach((o) => {
      const key = "missed-" + o.schedule_id + "-" + o.at;
      if (S.missedNotified[key]) return;
      S.missedNotified[key] = true;
      fireDoseNotification(o, "overdue");
    });
}

// ---------- верификация ----------

const MANUAL_EVENTS = [
  ["pill_in_hand", "1. Таблетка в руке"],
  ["hand_to_mouth", "2. Поднесён ко рту"],
  ["mouth_open", "3. Рот открыт"],
  ["swallow", "4. Глоток"],
  ["pill_gone", "5. Таблетка исчезла"],
];

const CHEAT_EVENTS = [
  ["pill_remaining", "Осталась в ладони"],
  ["hand_to_pocket", "Рука в кармане"],
  ["hand_concealed", "Ладонь закрыта"],
  ["pill_placed", "Положена на стол"],
  ["face_tension", "Напряжение лица"],
  ["gaze_aversion", "Взгляд в сторону"],
  ["lip_press", "Сжатые губы"],
  ["fake_smile", "Асимметричная улыбка"],
];

// ---------- приём: сверка времени, еда, выбор таблетки ----------

const MEAL_WINDOW_MIN = 90; // окно приёма ±1,5 часа

function intakeView() {
  const now = new Date();
  const sched = S.schedule || [];
  const lo = now.getTime() - MEAL_WINDOW_MIN * 60000;
  const hi = now.getTime() + MEAL_WINDOW_MIN * 60000;

  const clock =
    String(now.getHours()).padStart(2, "0") +
    ":" +
    String(now.getMinutes()).padStart(2, "0");

  // что можно принять прямо сейчас: ±1,5 часа и ещё не принято
  const inWindow = sched
    .filter((o) => {
      const t = new Date(o.at).getTime();
      return o.status !== "taken" && t >= lo && t <= hi;
    })
    .sort((a, b) => new Date(a.at) - new Date(b.at));

  const nextUp = sched
    .filter((o) => o.status !== "taken")
    .sort((a, b) => new Date(a.at) - new Date(b.at))[0];

  const mealTaken = S.intake ? S.intake.meal : null;
  const wantsMeal = (n) => /после еды|с едой|после приёма пищи/i.test(n || "");
  const onEmpty = (n) => /натощак|до еды|натощую/i.test(n || "");

  // доступные к выбору: окно времени + условие приёма пищи
  const pills = inWindow.filter((o) => {
    if (mealTaken === null) return true;
    if (mealTaken === false && wantsMeal(o.note)) return false;
    if (mealTaken === true && onEmpty(o.note)) return false;
    return true;
  });

  const waitText = (at) => {
    const diff = new Date(at).getTime() - now.getTime();
    const abs = Math.abs(Math.round(diff / 60000));
    if (abs < 1) return "сейчас";
    if (diff > 0) return "через " + abs + " мин";
    return abs + " мин назад";
  };

  const windowRows = inWindow.length
    ? inWindow
        .map(
          (o) => `<div class="t-item${o.status === "missed" ? " bad" : ""}">
            <div class="t-time">${fmtTime(o.at)}</div>
            <div class="t-body">
              <strong>${esc(o.name)}</strong>${o.dosage ? " · " + esc(o.dosage) : ""}
              <div class="muted">${waitText(o.at)}${o.note ? " · " + esc(o.note) : ""}</div>
            </div>
          </div>`
        )
        .join("")
    : `<p class="muted">По времени сейчас ничего не нужно принимать.${
        nextUp
          ? " Ближайший приём: " +
            (nextUp.at.slice(0, 10) === dayKeyLocal(now) ? "сегодня" : nextUp.at.slice(0, 10)) +
            " в " + fmtTime(nextUp.at) + " — " + nextUp.name + "."
          : ""
      }</p>`;

  const mealBlock =
    mealTaken === null
      ? `<div class="card">
           <h2>Вы уже приняли пищу?</h2>
           <p class="muted">От этого зависит, какие таблетки можно выпить сейчас.</p>
           <div class="row">
             <button class="block" data-meal="1" style="flex:1">Да, принял(а)</button>
             <button class="block" data-meal="0" style="flex:1">Нет, ещё нет</button>
           </div>
         </div>`
      : `<div class="card">
           <h2>Какую таблетку хотите выпить?</h2>
           <p class="muted">Пища: ${mealTaken ? "принята" : "не принята"} ·
             <button class="ghost" data-meal-reset style="min-height:36px;padding:4px 12px;font-size:.9rem">изменить</button></p>
           ${
             pills.length
               ? `<div class="stack" style="margin-top:10px">${pills
                   .map(
                     (o) => `<button class="pill-choice${
                       S.intake.pill && pillKey(S.intake.pill) === pillKey(o) ? " on" : ""
                     }" data-pill="${esc(pillKey(o))}">
                       <strong>${esc(o.name)}</strong>${o.dosage ? " · " + esc(o.dosage) : ""}
                       <span>${fmtTime(o.at)} · ${waitText(o.at)}${o.note ? " · " + esc(o.note) : ""}</span>
                     </button>`
                   )
                   .join("")}</div>`
               : `<p class="muted" style="margin-top:10px">${
                   inWindow.length === 0
                     ? "По времени сейчас ничего не нужно принимать — ближайший приём будет позже."
                     : mealTaken
                       ? "Все таблетки на это время — «натощак»: вы уже поели, сейчас они не подходят."
                       : "Все таблетки на это время принимают после еды. Сначала поешьте — они появятся в списке."
                 }</p>`
           }
         </div>`;

  const canGo = mealTaken !== null && pills.length > 0 && S.intake.pill;

  return `
    <div class="card">
      <h1>Приём лекарства</h1>
      <div class="intake-clock">Сейчас <b>${clock}</b>, ${now.toLocaleDateString("ru-RU", { weekday: "long", day: "numeric", month: "long" })}</div>
      <p class="muted" style="margin-top:10px">Можно принять в течение полутора часов от назначенного времени:</p>
      <div class="timeline">${windowRows}</div>
    </div>

    ${mealBlock}

    <div class="row">
      <button class="ghost" id="intake-back" style="flex:1">← Назад</button>
      <button class="block" id="intake-go" style="flex:2" ${canGo ? "" : "disabled"}>▶ Начать проверку с камерой</button>
    </div>`;
}

function dayKeyLocal(d) {
  return (
    d.getFullYear() +
    "-" + String(d.getMonth() + 1).padStart(2, "0") +
    "-" + String(d.getDate()).padStart(2, "0")
  );
}

// Ключ выбора таблетки: лекарства могут назначаться на одно и то же время,
// поэтому только времени недостаточно — нужна точка расписания.
function pillKey(o) {
  return o.schedule_id + "|" + o.at;
}

function bindIntake() {
  document.querySelectorAll("[data-meal]").forEach((b) => {
    b.onclick = () => {
      S.intake.meal = b.dataset.meal === "1";
      S.intake.pill = null;
      render();
    };
  });
  const reset = document.querySelector("[data-meal-reset]");
  if (reset) {
    reset.onclick = () => {
      S.intake.meal = null;
      S.intake.pill = null;
      render();
    };
  }
  document.querySelectorAll("[data-pill]").forEach((b) => {
    b.onclick = () => {
      const sched = S.schedule || [];
      S.intake.pill = sched.find((o) => pillKey(o) === b.dataset.pill) || null;
      render();
    };
  });

  const back = $("#intake-back");
  if (back) back.onclick = () => { S.view = "patient"; render(); };

  const go = $("#intake-go");
  if (go && !go.disabled) {
    go.onclick = guard(go, async () => {
      try {
        speak("Начинаем проверку приёма");
        const pill = S.intake.pill;
        const dose = await api("POST", "/doses", {
          scheduled_at: pill.at,
          schedule_id: pill.schedule_id,
        });
        const session = await api("POST", `/doses/${dose.id}/dispense`);
        S.dose = dose;
        S.session = session;
        S.events = [];
        S.autoMode = null;
        S.intake = null;
        S.view = "verify";
        render();
      } catch (e) {
        toast(e.message);
      }
    });
  }
}

// Демо-режим: авто-проверка по камере работает без подключённой модели.
const DEMO_MODEL_NOTE = "Демо: модель не подключена";

function verifyView() {
  const s = S.session;
  return `
    <div class="card">
      <h1>Проверка приёма</h1>
      <p class="muted">Доза отсека ${S.dose ? S.dose.compartment : "?"} · окно 60 секунд</p>
      <div class="video-wrap">
        <video id="cam" autoplay playsinline muted></video>
        <div class="cam-overlay" aria-hidden="true">
          <div class="cam-circle face"><span>Лицо</span></div>
          <div class="cam-circle hand"><span>Рука + таблетка</span></div>
        </div>
      </div>
      <div class="row" style="margin-top:12px">
        <button id="stop-check" class="ghost">Завершить проверку</button>
        <span id="auto-note" class="muted"></span>
      </div>
      <div id="chips" class="chips" style="margin-top:12px"></div>
    </div>

    <div class="card">
      <h2>Ручная подача (отладка / нет камеры)</h2>
      <div class="grid">
        <div class="row">
          ${MANUAL_EVENTS.map(
            ([t, l]) => `<button data-ev="${t}" class="ghost">${l}</button>`
          ).join("")}
        </div>
        <div class="row">
          ${CHEAT_EVENTS.map(
            ([t, l]) => `<button data-ev="${t}" class="warn">${l}</button>`
          ).join("")}
        </div>
        <div class="row">
          <select id="pill-type" style="flex:1">
            <option value="white_round">Белая круглая</option>
            <option value="red_capsule">Красная капсула</option>
            <option value="blue_oval">Синяя овальная</option>
            <option value="yellow_round">Жёлтая круглая</option>
          </select>
          <button data-ev="pill_type">Отправить тип</button>
        </div>
      </div>
    </div>

    <div class="card">
      <h2>Результат</h2>
      <div id="verdict" class="verdict pending">${VERDICT_TEXT.pending}</div>
      <div id="reasons" class="muted" style="margin-top:8px"></div>
    </div>`;
}

async function bindVerify() {
  document.querySelectorAll("button[data-ev]").forEach((b) => {
    b.onclick = () => sendEvent(b.dataset.ev);
  });
  $("#stop-check").onclick = guard($("#stop-check"), finalizeCheck);

  await startCamera();
  pollSession();

  // Новая сессия — отсчёт кадров заново, иначе ts уходит в тысячи секунд
  // и бэкенд отбрасывает кадры со второй проверки.
  captureFrame._start = Date.now();
  S.frameTimer = setInterval(captureFrame, 700);
}

async function startCamera() {
  try {
    S.camera = await navigator.mediaDevices.getUserMedia({
      video: { facingMode: "user", width: { ideal: 640 } },
      audio: false,
    });
    const video = $("#cam");
    if (video) video.srcObject = S.camera;
  } catch (e) {
    S.autoMode = false;
    const note = $("#auto-note");
    if (note) note.textContent = DEMO_MODEL_NOTE;
    stopCamera();
  }
}

function stopCamera() {
  if (S.camera) {
    S.camera.getTracks().forEach((t) => t.stop());
    S.camera = null;
  }
}

async function captureFrame() {
  if (!S.camera || !S.session || S.autoMode === false) return;
  const video = $("#cam");
  if (!video || !video.videoWidth) return;

  const canvas = document.createElement("canvas");
  const scale = 480 / video.videoWidth;
  canvas.width = 480;
  canvas.height = Math.round(video.videoHeight * scale);
  canvas.getContext("2d").drawImage(video, 0, 0, canvas.width, canvas.height);
  const image_b64 = canvas.toDataURL("image/jpeg", 0.7);

  try {
    const ts = (Date.now() - (captureFrame._start || (captureFrame._start = Date.now()))) / 1000;
    const res = await api("POST", `/sessions/${S.session.id}/frames`, { image_b64, ts });
    if (res.available === false) {
      S.autoMode = false;
      clearInterval(S.frameTimer);
      S.frameTimer = null;
      const note = $("#auto-note");
      if (note) note.textContent = DEMO_MODEL_NOTE;
      return;
    }
    S.autoMode = true;
    S.events = res.events || [];
    renderChips();
    paintVerdict(res.verdict, res.confidence, res.reasons);
  } catch (e) {
    /* кадр потерян — не роняем цикл */
  }
}

async function sendEvent(type) {
  if (!S.session) return;
  const payload = {};
  if (type === "pill_type") {
    const select = $("#pill-type");
    payload.label = select ? select.value : "white_round";
    payload.confidence = 0.9;
  }
  try {
    const ts = (S.events.length + 1) * 0.6;
    const res = await api(
      "POST",
      `/sessions/${S.session.id}/events`,
      { type, ts, payload }
    );
    if (!S.events.includes(type)) S.events.push(type);
    renderChips();
    paintVerdict(res.verdict, res.confidence, res.reasons);
  } catch (e) {
    toast(e.message);
  }
}

function renderChips() {
  const box = $("#chips");
  if (!box) return;
  box.innerHTML = S.events.length
    ? S.events.map((e) => `<span class="chip on">${esc(EVENT_LABELS[e] || e)}</span>`).join("")
    : `<span class="chip">событий пока нет</span>`;
}

// Озвучка для пенсионера: всё ключевое проговаривается вслух.
function speak(text) {
  if (APP_MODE !== "patient" || !text) return;
  if (!("speechSynthesis" in window)) return;
  try {
    window.speechSynthesis.cancel();
    const u = new SpeechSynthesisUtterance(text);
    u.lang = "ru-RU";
    u.rate = 0.95;
    window.speechSynthesis.speak(u);
  } catch (e) { /* браузер без синтеза — не мешаем */ }
}

// Озвучиваем ближайший приём один раз на смену — не повторяем при рендерах.
function speakNext(schedule) {
  if (APP_MODE !== "patient" || !schedule || !schedule.length) return;
  const next = schedule.find((o) => o.status !== "taken");
  if (!next) return;
  const key = next.at + "|" + next.name;
  if (S.spokeNext === key) return;
  S.spokeNext = key;
  const d = new Date(next.at);
  const hhmm =
    String(d.getHours()).padStart(2, "0") +
    ":" +
    String(d.getMinutes()).padStart(2, "0");
  const tomorrow = new Date();
  tomorrow.setDate(tomorrow.getDate() + 1);
  const day =
    d.toDateString() === new Date().toDateString()
      ? "сегодня"
      : d.toDateString() === tomorrow.toDateString()
        ? "завтра"
        : d.toLocaleDateString("ru-RU", { day: "numeric", month: "long" });
  speak(`Ближайший приём ${day} в ${hhmm}: ${next.name}`);
}

const VERDICT_SPEECH = {
  taken: "Приём подтверждён",
  missed: "Приём пропущен",
  suspicious: "Приём подозрительный",
  pending: "Идёт проверка приёма",
};

function paintVerdict(verdict, confidence, reasons) {
  const box = $("#verdict");
  if (!box || !verdict) return;
  box.className = "verdict " + verdict;
  const percent =
    confidence != null ? ` · ${Math.round(Number(confidence) * 100)}%` : "";
  const text = VERDICT_TEXT[verdict] + percent;
  if (box.textContent !== text) {
    box.textContent = text;
    speak(VERDICT_SPEECH[verdict] || verdict);
  }
  const r = $("#reasons");
  if (r) {
    r.textContent =
      reasons && reasons.length
        ? "Причины: " + reasons.map((x) => REASON_TEXT[x] || x).join("; ")
        : "";
  }
}

function pollSession() {
  const tick = async () => {
    if (!S.session) return;
    try {
      const res = await api("GET", `/sessions/${S.session.id}`);
      S.session = res;
      paintVerdict(res.verdict, res.confidence, res.reasons);
      if (res.status === "closed") {
        clearTimers();
        stopCamera();
      }
    } catch (e) {
      /* тихо: следующий тик */
    }
  };
  tick();
  S.pollTimer = setInterval(tick, 1200);
}

async function finalizeCheck() {
  try {
    const res = await api("POST", `/sessions/${S.session.id}/finalize`);
    S.session = res;
    clearTimers();
    stopCamera();
    paintVerdict(res.verdict, res.confidence, res.reasons);
    toast("Проверка завершена");
    setTimeout(() => {
      S.view = "patient";
      render();
    }, 1400);
  } catch (e) {
    toast(e.message);
  }
}

// ---------- опекун ----------

const WEEKDAYS_SHORT = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"];

/** Чекбоксы дней недели: квадратики, которые светятся выбранными. */
function weekdayChecksHTML(selected) {
  return WEEKDAYS_SHORT.map((label, i) => {
    const on = (selected || []).indexOf(i) >= 0;
    return `<label class="chip day${on ? " on" : ""}">
      <input type="checkbox" value="${i}" ${on ? "checked" : ""}>${label}
    </label>`;
  }).join("");
}

function readWeekdays() {
  return [...document.querySelectorAll("#sc-weekdays input:checked")]
    .map((i) => Number(i.value));
}

/** Длительность курса: недели, если дни кратны 7, иначе дни. */
function courseLabel(days) {
  const d = Number(days) || 0;
  if (d > 0 && d % 7 === 0) return `курс ${d / 7} нед.`;
  return `курс ${d} дн.`;
}

function weekdaysLabel(list) {
  if (!list || !list.length) return "";
  return " · " + list.map((n) => WEEKDAYS_SHORT[n]).join(", ");
}



async function guardianView() {
  let patients = [];
  try {
    patients = await api("GET", "/patients");
  } catch (e) {
    return errorCard(e.message);
  }

  const corporate = !!S.user.org_id;

  // Расписание всех пациентов на неделю — для ленты и календаря.
  const perPatient = await Promise.all(
    patients.map(async (p) => {
      try {
        return await api("GET", "/patients/" + p.user_id + "/schedule?days=7");
      } catch (e) {
        return [];
      }
    })
  );

  const nameOf = {};
  patients.forEach((p) => { nameOf[p.user_id] = p.username; });

  const all = [];
  perPatient.forEach((items, i) =>
    items.forEach((o) =>
      all.push(Object.assign({}, o, {
        patient: patients[i].username,
        patientId: patients[i].user_id,
      }))
    )
  );

  const dayKey = (d) =>
    d.getFullYear() + "-" + String(d.getMonth() + 1).padStart(2, "0") + "-" +
    String(d.getDate()).padStart(2, "0");

  const todayStart = new Date();
  todayStart.setHours(0, 0, 0, 0);
  const selKey = S.guardianDay || dayKey(todayStart);
  const selDate = new Date(selKey + "T00:00:00");

  const forDay = (key) =>
    all
      .filter((o) => o.at.slice(0, 10) === key)
      .sort((a, b) => new Date(a.at) - new Date(b.at));

  const todays = forDay(dayKey(todayStart));
  const selected = forDay(selKey);
  const takenN = todays.filter((o) => o.status === "taken").length;
  const missedN = todays.filter((o) => o.status === "missed").length;
  const suspN = todays.filter((o) => o.status === "suspicious").length;
  const waitN = todays.filter((o) => o.status === "upcoming" || o.status === "due").length;
  const alerts = todays.filter((o) => o.status === "missed" || o.status === "suspicious");

  // ---- статистика дня ----
  const statsCard = `
    <div class="stats">
      <div class="stat ok"><b>${takenN}</b>принято</div>
      <div class="stat wait"><b>${waitN}</b>ожидается</div>
      <div class="stat bad"><b>${missedN + suspN}</b>пропущено</div>
    </div>`;

  // ---- требует внимания ----
  const alertBox = alerts.length
    ? `<div class="card"><h2>⚠ Требует внимания</h2>
        ${alerts
          .map(
            (o) => `<div class="alert">
              <strong>${fmtTime(o.at)} · ${esc(o.name)}</strong>
              <div class="muted">${esc(o.patient)}${
                o.status === "suspicious" ? " — подозрительный приём" : " — пропущенный приём"
              }</div>
            </div>`
          )
          .join("")}
      </div>`
    : "";

  // ---- недельный календарь ----
  const weekCells = [];
  for (let i = 0; i < 7; i++) {
    const d = new Date(todayStart);
    d.setDate(d.getDate() + i);
    const key = dayKey(d);
    const items = forDay(key);
    const missed = items.filter((o) => o.status === "missed" || o.status === "suspicious").length;
    const cls = key === selKey ? " on" : missed ? " has-bad" : items.length ? " has-ok" : "";
    weekCells.push(
      `<button class="w-day${cls}" data-day="${key}">
         <span class="w-dow">${d.toLocaleDateString("ru-RU", { weekday: "short" }).replace(".", "")}</span>
         <span class="w-num">${d.getDate()}</span>
         <span class="w-cnt">${items.length ? items.length + " приём." : "—"}</span>
       </button>`
    );
  }
  const weekCard = `
    <div class="card">
      <h2>Неделя</h2>
      <div class="week">${weekCells.join("")}</div>
      <p class="muted" style="margin-top:8px">Нажмите на день — лента приёмов покажет его.</p>
    </div>`;

  // ---- лента выбранного дня ----
  const selTitle =
    selKey === dayKey(todayStart)
      ? "Приёмы сегодня"
      : "Приёмы · " + selDate.toLocaleDateString("ru-RU", { day: "numeric", month: "long" });
  const timeline = selected.length
    ? selected
        .map((o) => {
          const bad = o.status === "missed" || o.status === "suspicious";
          const done = o.status === "taken";
          return `<div class="t-item${bad ? " bad" : done ? " done" : ""}">
            <div class="t-time">${fmtTime(o.at)}</div>
            <div class="t-body">
              <strong>${esc(o.name)}</strong>${o.dosage ? " · " + esc(o.dosage) : ""}
              <div class="muted">${esc(o.patient)}${o.note ? " · " + esc(o.note) : ""}</div>
            </div>
            ${schedTag(o.status)}
          </div>`;
        })
        .join("")
    : `<p class="muted">В этот день приёмов нет.</p>`;

  // ---- пациенты ----
  const pCards = patients.length
    ? patients
        .map((p) => {
          const mine = todays.filter((o) => o.patientId === p.user_id);
          const ok = mine.filter((o) => o.status === "taken").length;
          const badge = mine.length
            ? `<span class="p-badge${ok === mine.length ? " ok" : ""}">${ok}/${mine.length} сегодня</span>`
            : `<span class="p-badge muted">нет приёмов сегодня</span>`;
          return `<div class="p-card">
            <div class="p-info">
              <strong>${esc(p.username)}</strong>
              ${badge}
            </div>
            <span class="row">
              <button class="ghost" data-patient="${esc(p.user_id)}">Расписание</button>
              <button class="ghost" data-add-med="${esc(p.user_id)}">+ Лекарство</button>
            </span>
          </div>`;
        })
        .join("")
    : `<p class="muted">Пациенты не привязаны.</p>`;

  const adminPanel =
    corporate && S.user.role === "org_admin"
      ? `<div class="card">
          <h2>Добавить в организацию</h2>
          <div class="grid">
            <input id="m-username" placeholder="имя пользователя">
            <select id="m-role">
              <option value="staff">Сотрудник</option>
              <option value="guardian">Опекун</option>
              <option value="patient">Пациент</option>
            </select>
            <button id="m-add">Добавить</button>
          </div>
        </div>`
      : "";

  const patientPanel =
    S.user.role === "patient"
      ? ""
      : `<div class="card">
          <h2>Создать пациента и дать ссылку</h2>
          <div class="grid">
            <label>Имя<input id="p-first" placeholder="Имя"></label>
            <label>Фамилия<input id="p-last" placeholder="Фамилия"></label>
            <label>Email (необязательно)<input id="p-email" type="email" placeholder="patient@example.com"></label>
            <button class="block" id="p-create">Создать аккаунт и получить ссылку</button>
            <div id="p-result"></div>
          </div>
          <p class="muted" style="margin-top:8px">
            Аккаунт пациента создаётся сразу. Отправьте ему ссылку — по ней он войдёт в своё приложение.
          </p>
        </div>`;

  return `
    <div class="card">
      <h1>${corporate ? "Организация" : "Мой подопечный"}</h1>
      <p class="muted">${esc(modeLabel())}</p>
      <div class="row">
        <button class="ghost" id="open-profile">Мой аккаунт</button>
        <button class="ghost" id="logout">Выйти</button>
      </div>
    </div>
    ${statsCard}
    ${alertBox}
    <div class="card">
      <h2>${selTitle}</h2>
      <div class="timeline">${timeline}</div>
      ${todays.length ? `<p class="muted" style="margin-top:8px">Принято ${takenN} из ${todays.length}${suspN ? ", подозрительных: " + suspN : ""}</p>` : ""}
    </div>
    ${weekCard}
    <div class="card">
      <h2>Пациенты (${patients.length})</h2>
      <div class="p-list">${pCards}</div>
      <p class="muted" style="margin-top:10px">
        «Расписание» — лекарства, время приёмов и история. «+ Лекарство» — сразу открыть форму нового приёма.
      </p>
    </div>
    ${patientPanel}
    ${adminPanel}`;
}

function bindGuardian() {
  document.querySelectorAll("button[data-patient]").forEach((btn) => {
    btn.onclick = () => {
      S.profilePatientId = btn.dataset.patient;
      S.view = "patient_profile";
      render();
    };
  });

  // день в недельном календаре → фильтруем ленту приёмов
  document.querySelectorAll("button[data-day]").forEach((btn) => {
    btn.onclick = () => {
      S.guardianDay = btn.dataset.day;
      render(true);
    };
  });

  // быстрое создание расписания: сразу в профиль с открытой формой
  document.querySelectorAll("button[data-add-med]").forEach((btn) => {
    btn.onclick = () => {
      S.profilePatientId = btn.dataset.addMed;
      S.openMedForm = true;
      S.view = "patient_profile";
      render();
    };
  });

  const profileButton = $("#open-profile");
  if (profileButton) profileButton.onclick = () => { S.view = "profile"; render(); };

  const out = $("#logout");
  if (out) out.onclick = logout;

  const createPatient = $("#p-create");
  if (createPatient) {
    createPatient.onclick = guard(createPatient, async () => {
      try {
        const response = await api("POST", "/patients/invite", {
          first_name: $("#p-first").value.trim(),
          last_name: $("#p-last").value.trim(),
          email: $("#p-email").value.trim(),
        });
        const box = $("#p-result");
        box.className = "result-ok";
        box.innerHTML =
          "Аккаунт создан: <strong>" + esc(response.username) + "</strong><br>" +
          'Ссылка для пациента: <a href="' + response.invite_url + '">' +
          esc(response.invite_url) + "</a><br>" +
          '<button class="ghost" id="p-copy" style="margin-top:10px">Скопировать ссылку</button>';
        $("#p-copy").onclick = async () => {
          try {
            await navigator.clipboard.writeText(response.invite_url);
            toast("Ссылка скопирована");
          } catch (e) {
            toast("Скопируйте ссылку вручную");
          }
        };
        toast("Пациент создан — отправьте ему ссылку");
      } catch (e) {
        const box = $("#p-result");
        box.className = "result-error";
        box.textContent = e.message;
      }
    });
  }

  const add = $("#m-add");
  if (add) {
    add.onclick = guard(add, async () => {
      try {
        const username = $("#m-username").value.trim();
        const role = $("#m-role").value;
        if (!username) throw new Error("Введите имя пользователя");
        await api("POST", `/organizations/${S.user.org_id}/members`, { username, role });
        toast("Добавлен: " + username);
        render();
      } catch (e) {
        toast(e.message);
      }
    });
  }

  if (S.pollTimer) clearInterval(S.pollTimer);
  S.pollTimer = setInterval(() => {
    if (S.view === "guardian") render(true);
  }, 4000);
}

// ---------- профиль аккаунта ----------

async function profileView() {
  let a;
  try {
    a = await api("GET", "/account");
  } catch (e) {
    return errorCard(e.message);
  }
  const verified = a.email_verified
    ? `<span class="tag taken">подтверждён</span>`
    : `<span class="tag suspicious">не подтверждён</span>`;
  const emailRow = a.email
    ? `<div class="item">
         <div><strong>${esc(a.email)}</strong><div class="muted">email</div></div>
         ${verified}
       </div>`
    : `<div class="item">
         <div><strong>не указан</strong><div class="muted">email</div></div>
         <span class="tag pending">нет</span>
       </div>`;
  return `
    <div class="card">
      <h1>Мой аккаунт</h1>
      <div class="list">
        <div class="item">
          <div><strong>${esc(a.username)}</strong><div class="muted">логин</div></div>
        </div>
        ${emailRow}
        <div class="item">
          <div><strong>${a.birth_date ? esc(a.birth_date) : "не указана"}</strong><div class="muted">дата рождения</div></div>
        </div>
        <div class="item">
          <div><strong>${esc(a.role)}</strong><div class="muted">роль · ${esc(a.org_id || "одиночный режим")}</div></div>
          <span class="tag ${a.is_active ? "taken" : "missed"}">${a.is_active ? "активен" : "заблокирован"}</span>
        </div>
        <div class="item">
          <div class="muted">Последний вход: ${a.last_login_at ? esc(new Date(a.last_login_at).toLocaleString("ru-RU")) : "по ссылке/ещё не было"}</div>
        </div>
      </div>
      <div class="divider"></div>
      <h2>Редактировать профиль</h2>
      <div class="grid">
        <label>Логин<input id="pf-username" value="${esc(a.username)}" autocomplete="off"></label>
        <label>Имя<input id="pf-first" value="${esc(a.first_name)}"></label>
        <label>Фамилия<input id="pf-last" value="${esc(a.last_name)}"></label>
        <label>Отображаемое имя<input id="pf-display" value="${esc(a.display_name)}"></label>
        <label>Email<input id="pf-email" type="email" value="${esc(a.email || "")}" placeholder="оставьте пустым, чтобы убрать"></label>
        <label>Дата рождения<input id="pf-birth" type="date" value="${esc(a.birth_date || "")}"></label>
        <div class="row">
          <button class="block" id="pf-save">Сохранить изменения</button>
          <button class="ghost" id="pf-clear-email" title="Убрать email из аккаунта">Убрать email</button>
        </div>
        <div id="pf-result" class="hint"></div>
        <button class="ghost block" id="pf-back">Назад</button>
      </div>
      <div class="divider"></div>
      <h2>Удаление аккаунта</h2>
      <p class="muted">
        Аккаунт будет удалён вместе с лекарствами, расписанием и историей приёмов.
        Действие необратимо.
      </p>
      <button class="ghost block" id="pf-delete" style="color:var(--bad);border-color:var(--bad)">
        Удалить мой аккаунт
      </button>
      <div id="pf-delete-box" class="hint"></div>
    </div>`;
}

function bindProfile() {
  const back = $("#pf-back");
  // Назад — на домашний экран СВОЕЙ роли: раньше пациент сюда попадал
  // на экран опекуна и получал 403 на списках.
  if (back) back.onclick = () => {
    S.view = S.user ? homeViewFor(S.user.role) : "login";
    render();
  };

  const save = $("#pf-save");
  if (save) {
    save.onclick = async () => {
      try {
        const payload = {
          username: $("#pf-username").value.trim(),
          first_name: $("#pf-first").value.trim(),
          last_name: $("#pf-last").value.trim(),
          display_name: $("#pf-display").value.trim(),
          email: $("#pf-email").value.trim(),
          birth_date: $("#pf-birth").value,
        };
        const updated = await api("PATCH", "/account", payload);
        if (S.user) {
          S.user.username = updated.username;
          localStorage.setItem(STORE_USER, JSON.stringify(S.user));
        }
        $("#pf-result").className = "result-ok";
        $("#pf-result").textContent = "✓ Сохранено: " + (updated.display_name || updated.username);
        toast("Профиль обновлён");
        render();
      } catch (e) {
        $("#pf-result").className = "result-error";
        $("#pf-result").textContent = e.message;
      }
    };
  }

  // явное «убрать email», когда поле заполнено и жалко стирать вручную
  const clearEmail = $("#pf-clear-email");
  if (clearEmail) {
    clearEmail.onclick = async () => {
      try {
        await api("PATCH", "/account", { email: "" });
        toast("Email убран");
        render();
      } catch (e) {
        toast(e.message);
      }
    };
  }

  const del = $("#pf-delete");
  if (del) {
    del.onclick = () => {
      const box = $("#pf-delete-box");
      box.className = "result-error";
      box.innerHTML =
        "Точно удалить аккаунт и все данные? <br>" +
        '<button class="ghost" id="pf-delete-yes" style="color:var(--bad);border-color:var(--bad);margin-top:8px">Да, удалить навсегда</button> ' +
        '<button class="ghost" id="pf-delete-no">Отмена</button>';
      $("#pf-delete-no").onclick = () => { box.className = "hint"; box.textContent = ""; };
      $("#pf-delete-yes").onclick = async () => {
        try {
          await api("DELETE", "/account");
          toast("Аккаунт удалён");
          localStorage.removeItem(STORE_TOKEN);
          localStorage.removeItem(STORE_USER);
          S.token = "";
          S.user = null;
          S.view = "login";
          render();
        } catch (e) {
          box.textContent = e.message;
        }
      };
    };
  }
}

// ---------- профиль пациента (для опекуна) ----------

async function patientProfileView() {
  const id = S.profilePatientId;
  if (!id) {
    S.view = "guardian";
    return `<div class="card"><p>Пациент не выбран.</p></div>`;
  }
  let patient, meds, doses;
  try {
    patient = await api("GET", "/patients/" + id);
    meds = await api("GET", "/patients/" + id + "/medications");
    doses = await api("GET", "/patients/" + id + "/doses");
  } catch (e) {
    return errorCard(e.message);
  }
  S.meds = meds;

  // Лекарство и расписание приёма — одно и то же: одна строка, один редактор.
  const schedSummary = (m) => {
    if (m.mode === "interval") return `каждые ${m.interval_hours} ч, с ${esc(m.anchor_time)}`;
    if (m.mode === "specific") {
      if (!m.specific.length) return "даты не заданы";
      return m.specific.length + " точных дат: " +
        m.specific.map((x) => x.replace("T", " ")).join(", ");
    }
    if (!m.times.length) return "времена не заданы";
    return m.times.map((t) => esc(t)).join(", ");
  };

  const medRows = meds.length
    ? meds.map((m) => `
        <div class="item">
          <div>
            <strong>${esc(m.name)}${m.dosage ? " · " + esc(m.dosage) : ""}</strong>
            <div class="muted">${schedSummary(m)}</div>
            <div class="muted">${courseLabel(m.duration_days)}${weekdaysLabel(m.weekdays)}</div>
            ${m.note ? `<div class="muted">${esc(m.note)}</div>` : ""}
          </div>
          <span class="row">
            <button class="ghost" data-edit-med="${m.id}">Изм.</button>
            <button class="ghost" data-del-med="${m.id}">Удалить</button>
          </span>
        </div>`).join("")
    : `<p class="muted">Лекарства пока не добавлены.</p>`;

  const doseRows = doses.length
    ? doses.map((d) => `
        <div class="item">
          <div>
            <strong>Отсек ${d.compartment}</strong>
            <div class="muted">${d.scheduled_at ? new Date(d.scheduled_at).toLocaleString("ru-RU") : "время не указано"}</div>
          </div>
          ${tag(d.status)}
        </div>`).join("")
    : `<p class="muted">Доз пока нет.</p>`;

  return `
    <div class="card">
      <h1>${esc(patient.display_name)}</h1>
      <div class="list">
        <div class="item"><div class="muted">создан</div><strong>${new Date(patient.created_at).toLocaleDateString("ru-RU")}</strong></div>
        <div class="item"><div class="muted">последний вход</div><strong>${patient.last_login_at ? new Date(patient.last_login_at).toLocaleString("ru-RU") : "по ссылке"}</strong></div>
        <div class="item"><div class="muted">статус</div><strong>${patient.is_active ? "активен" : "удалён/заблокирован"}</strong></div>
      </div>
      <div class="divider"></div>
      <h2>Данные аккаунта</h2>
      <div class="grid">
        <label>Логин<input id="pp-username" value="${esc(patient.username)}" autocomplete="off"></label>
        <div class="row">
          <label style="flex:1">Имя<input id="pp-first" value="${esc(patient.first_name)}"></label>
          <label style="flex:1">Фамилия<input id="pp-last" value="${esc(patient.last_name)}"></label>
        </div>
        <label>Email<input id="pp-email" type="email" value="${esc(patient.email || "")}" placeholder="оставьте пустым, чтобы убрать"></label>
        <label>Дата рождения<input id="pp-birth" type="date" value="${esc(patient.birth_date || "")}"></label>
        <div class="row">
          <button class="block" id="pp-save">Сохранить</button>
          <button class="ghost" id="pp-clear-email" title="Убрать email">Убрать email</button>
        </div>
        <div id="pp-data-result" class="hint"></div>
      </div>
      <div class="divider"></div>
      <div class="row">
        <button class="block" id="get-invite">Получить ссылку для входа</button>
        <button class="ghost" id="pp-back">Назад</button>
      </div>
      <div id="invite-box" class="hint"></div>
      <div class="divider"></div>
      <h2>Удаление аккаунта</h2>
      <p class="muted">Лекарства, расписание и история приёмов будут удалены вместе с аккаунтом.</p>
      <button class="ghost block" id="pp-delete" style="color:var(--bad);border-color:var(--bad)">
        Удалить аккаунт пациента
      </button>
      <div id="pp-delete-box" class="hint"></div>
    </div>

    <div class="card">
      <h2>Принимаемые лекарства и расписание</h2>
      <p class="muted" style="margin-top:-6px">
        Одно лекарство — одно расписание приёма: точные времена, интервал «каждые N часов»
        или точные даты. От этого зависят напоминания пациента.
      </p>
      <div class="list" id="med-list">${medRows}</div>
      <div class="divider"></div>
      <div class="grid">
        <label>Название<input id="sc-name" placeholder="Амоксициллин"></label>
        <div class="row">
          <label style="flex:1">Доза<input id="sc-dosage" placeholder="500 мг"></label>
          <label style="flex:1">Длительность курса
            <span class="row" style="margin-top:6px">
              <input id="sc-duration" type="number" min="1" max="366" value="7" style="flex:1">
              <select id="sc-unit" style="flex:1">
                <option value="7">недель</option>
                <option value="1">дней</option>
              </select>
            </span>
          </label>
        </div>
        <label>Дата начала курса<input id="sc-start" type="date"></label>
        <label>Как считать время
          <select id="sc-mode">
            <option value="times">Точные времена каждый день</option>
            <option value="interval">Каждые N часов</option>
            <option value="specific">Точные даты и время</option>
          </select>
        </label>

        <div>
          <div class="muted" style="margin-bottom:6px">Дни недели приёма</div>
          <div class="chips" id="sc-weekdays">${weekdayChecksHTML([])}</div>
          <div class="muted" id="wd-hint" style="margin-top:6px">Ничего не отмечено — приём в любой день</div>
        </div>

        <div id="sc-times-box">
          <div class="muted" style="margin-bottom:6px">Времена приёма (можно несколько)</div>
          <div id="sc-times" class="stack"></div>
          <button class="ghost" id="sc-add-time" style="margin-top:6px">+ Время</button>
        </div>

        <div id="sc-interval-box" style="display:none">
          <div class="row">
            <label style="flex:1">Первый приём<input id="sc-anchor" type="time" value="08:00"></label>
            <label style="flex:1">Повторять каждые, часов<input id="sc-interval" type="number" min="0.5" max="168" step="0.5" value="8"></label>
          </div>
        </div>

        <div id="sc-specific-box" style="display:none">
          <div class="muted" style="margin-bottom:6px">Точные даты и время приёма</div>
          <div id="sc-specific" class="stack"></div>
          <button class="ghost" id="sc-add-specific" style="margin-top:6px">+ Дата и время</button>
        </div>

        <label>Заметка<input id="sc-note" placeholder="после еды"></label>
        <div class="row">
          <button class="block" id="sched-save">Добавить лекарство</button>
          <button class="ghost" id="sched-cancel" style="display:none">Отмена</button>
        </div>
        <div id="sched-result" class="hint"></div>
      </div>
    </div>

    <div class="card">
      <h2>История приёмов</h2>
      <div class="list">${doseRows}</div>
    </div>`;
}

function bindPatientProfile() {
  const id = S.profilePatientId;
  const back = $("#pp-back");
  if (back) back.onclick = () => { S.view = "guardian"; render(); };

  // пришли кнопкой «+ Лекарство» — сразу показываем форму
  if (S.openMedForm) {
    S.openMedForm = false;
    const name = $("#sc-name");
    const card = name && name.closest(".card");
    if (card) card.scrollIntoView({ behavior: "smooth", block: "start" });
    if (name) setTimeout(() => name.focus(), 350);
  }

  const saveData = $("#pp-save");
  if (saveData) {
    saveData.onclick = async () => {
      try {
        await api("PATCH", "/patients/" + id, {
          username: $("#pp-username").value.trim(),
          first_name: $("#pp-first").value.trim(),
          last_name: $("#pp-last").value.trim(),
          email: $("#pp-email").value.trim(),
          birth_date: $("#pp-birth").value,
        });
        $("#pp-data-result").className = "result-ok";
        $("#pp-data-result").textContent = "✓ Сохранено";
        toast("Данные пациента обновлены");
        render();
      } catch (e) {
        $("#pp-data-result").className = "result-error";
        $("#pp-data-result").textContent = e.message;
      }
    };
  }

  const clearEmail = $("#pp-clear-email");
  if (clearEmail) {
    clearEmail.onclick = async () => {
      try {
        await api("PATCH", "/patients/" + id, { email: "" });
        toast("Email убран");
        render();
      } catch (e) {
        toast(e.message);
      }
    };
  }

  const del = $("#pp-delete");
  if (del) {
    del.onclick = () => {
      const box = $("#pp-delete-box");
      box.className = "result-error";
      box.innerHTML =
        "Точно удалить пациента и все данные? <br>" +
        '<button class="ghost" id="pp-delete-yes" style="color:var(--bad);border-color:var(--bad);margin-top:8px">Да, удалить навсегда</button> ' +
        '<button class="ghost" id="pp-delete-no">Отмена</button>';
      $("#pp-delete-no").onclick = () => { box.className = "hint"; box.textContent = ""; };
      $("#pp-delete-yes").onclick = async () => {
        try {
          await api("DELETE", "/patients/" + id);
          toast("Аккаунт пациента удалён");
          S.profilePatientId = null;
          S.view = "guardian";
          render();
        } catch (e) {
          box.textContent = e.message;
        }
      };
    };
  }

  const invite = $("#get-invite");
  if (invite) {
    invite.onclick = async () => {
      try {
        const res = await api("POST", "/patients/" + id + "/invite", {});
        const box = $("#invite-box");
        box.className = "result-ok";
        box.innerHTML = 'Ссылка (действует 7 дней): <a href="' + res.invite_url +
          '">' + esc(res.invite_url) + '</a>' +
          '<br><button class="ghost" id="copy-invite" style="margin-top:10px">Скопировать</button>';
        $("#copy-invite").onclick = async () => {
          try { await navigator.clipboard.writeText(res.invite_url); toast("Ссылка скопирована"); }
          catch (e) { toast("Скопируйте вручную"); }
        };
      } catch (e) {
        $("#invite-box").className = "result-error";
        $("#invite-box").textContent = e.message;
      }
    };
  }

  const saveBtn = $("#sched-save");
  if (saveBtn) saveBtn.onclick = guard(saveBtn, () => saveMedication(id));
  bindMedicationEditor();

  const cancelBtn = $("#sched-cancel");
  if (cancelBtn) {
    cancelBtn.onclick = () => { S.editMedId = null; render(); };
  }

  document.querySelectorAll("[data-edit-med]").forEach((btn) => {
    btn.onclick = () => {
      const med = (S.meds || []).find((m) => String(m.id) === btn.dataset.editMed);
      if (!med) return;
      fillMedicationForm(med);
      S.editMedId = med.id;
      $("#sched-save").textContent = "Сохранить изменения";
      $("#sched-cancel").style.display = "inline-block";
      $("#sc-name").focus();
    };
  });

  document.querySelectorAll("[data-del-med]").forEach((btn) => {
    // Расписание управляет напоминаниями — подтверждаем удаление в два шага.
    btn.onclick = guard(btn, async () => {
      if (btn.dataset.confirm !== "1") {
        btn.dataset.confirm = "1";
        const original = btn.textContent;
        btn.textContent = "Точно?";
        btn.classList.add("warn");
        setTimeout(() => {
          if (btn.dataset.confirm === "1") {
            btn.dataset.confirm = "";
            btn.textContent = original;
            btn.classList.remove("warn");
          }
        }, 4000);
        return;
      }
      try {
        await api("DELETE", "/patients/" + id + "/medications/" + btn.dataset.delMed);
        toast("Лекарство удалено");
        render();
      } catch (e) {
        toast(e.message);
      }
    });
  });
}

// ---------- редактор расписания ----------

function schedTimeRow(value) {
  const row = document.createElement("div");
  row.className = "row sched-row";
  row.innerHTML = `<input type="time" value="${esc(value || "08:00")}">
    <button class="ghost" type="button" data-del-row>✕</button>`;
  row.querySelector("[data-del-row]").onclick = () => row.remove();
  return row;
}

function schedSpecificRow(value) {
  const row = document.createElement("div");
  row.className = "row sched-row";
  row.innerHTML = `<input type="datetime-local" value="${esc(value || "")}">
    <button class="ghost" type="button" data-del-row>✕</button>`;
  row.querySelector("[data-del-row]").onclick = () => row.remove();
  return row;
}

// Один редактор: лекарство и его расписание приёма — одна форма.

function syncMedMode() {
  const mode = $("#sc-mode");
  if (!mode) return;
  $("#sc-times-box").style.display = mode.value === "times" ? "" : "none";
  $("#sc-interval-box").style.display = mode.value === "interval" ? "" : "none";
  $("#sc-specific-box").style.display = mode.value === "specific" ? "" : "none";
}

function collectMedication() {
  const name = $("#sc-name").value.trim();
  if (!name) throw new Error("Укажите название лекарства");
  const mode = $("#sc-mode").value;
  const body = {
    name,
    dosage: $("#sc-dosage").value.trim(),
    mode,
    times: [...$("#sc-times").querySelectorAll("input")].map((i) => i.value).filter(Boolean),
    interval_hours: mode === "interval" ? Number($("#sc-interval").value) : null,
    anchor_time: $("#sc-anchor").value || "08:00",
    specific: [...$("#sc-specific").querySelectorAll("input")].map((i) => i.value).filter(Boolean),
    weekdays: readWeekdays(),
    start_date: $("#sc-start").value,
    duration_days: Math.max(
      1,
      Math.round((Number($("#sc-duration").value) || 1) * Number($("#sc-unit").value || 7))
    ),
    note: $("#sc-note").value.trim(),
  };
  if (mode === "times" && !body.times.length) throw new Error("Добавьте хотя бы одно время");
  if (mode === "specific" && !body.specific.length) throw new Error("Добавьте хотя бы одну дату");
  if (mode === "interval" && !(body.interval_hours > 0)) throw new Error("Укажите интервал в часах");
  return body;
}

function fillMedicationForm(med) {
  $("#sc-name").value = med.name;
  $("#sc-dosage").value = med.dosage || "";
  const days = Number(med.duration_days) || 7;
  if (days % 7 === 0 && days > 0) {
    $("#sc-duration").value = days / 7;
    $("#sc-unit").value = "7";
  } else {
    $("#sc-duration").value = days;
    $("#sc-unit").value = "1";
  }
  $("#sc-start").value = med.start_date || "";
  $("#sc-mode").value = med.mode || "times";
  $("#sc-anchor").value = med.anchor_time || "08:00";
  $("#sc-interval").value = med.interval_hours || 8;
  $("#sc-note").value = med.note || "";
  const times = $("#sc-times");
  times.innerHTML = "";
  ((med.times && med.times.length) ? med.times : ["08:00"])
    .forEach((t) => times.appendChild(schedTimeRow(t)));
  const specific = $("#sc-specific");
  specific.innerHTML = "";
  ((med.specific && med.specific.length) ? med.specific : [""])
    .forEach((d) => specific.appendChild(schedSpecificRow(d)));
  fillWeekdays(med.weekdays || []);
  syncMedMode();
}

function fillWeekdays(selected) {
  const box = document.querySelector("#sc-weekdays");
  if (box) box.innerHTML = weekdayChecksHTML(selected || []);
  updateWeekdayHint();
}

function updateWeekdayHint() {
  const hint = document.querySelector("#wd-hint");
  if (!hint) return;
  const picked = readWeekdays();
  hint.textContent = picked.length
    ? "Принимается в: " + picked.map((n) => WEEKDAYS_SHORT[n]).join(", ")
    : "Ничего не отмечено — приём в любой день";
}

function resetMedicationForm() {
  S.editMedId = null;
  ["#sc-name", "#sc-dosage", "#sc-note"].forEach((s) => ($(s).value = ""));
  $("#sc-duration").value = 1;
  $("#sc-unit").value = "7";
  $("#sc-start").value = new Date().toISOString().slice(0, 10);
  $("#sc-mode").value = "times";
  const times = $("#sc-times");
  times.innerHTML = "";
  times.appendChild(schedTimeRow("08:00"));
  const specific = $("#sc-specific");
  specific.innerHTML = "";
  specific.appendChild(schedSpecificRow(""));
  fillWeekdays([]);
  $("#sched-save").textContent = "Добавить лекарство";
  $("#sched-cancel").style.display = "none";
  syncMedMode();
}

async function saveMedication(patientId) {
  let body;
  try {
    body = collectMedication();
  } catch (e) {
    toast(e.message);
    return;
  }
  try {
    if (S.editMedId) {
      await api("PATCH", `/patients/${patientId}/medications/${S.editMedId}`, body);
      toast("Лекарство обновлено");
    } else {
      await api("POST", `/patients/${patientId}/medications`, body);
      toast("Лекарство и расписание добавлены");
    }
    resetMedicationForm();
    render();
  } catch (e) {
    toast(e.message);
  }
}

function bindMedicationEditor() {
  const mode = $("#sc-mode");
  if (!mode) return;
  mode.onchange = syncMedMode;
  syncMedMode();

  const times = $("#sc-times");
  const specific = $("#sc-specific");
  if (!times.children.length) times.appendChild(schedTimeRow("08:00"));
  if (!specific.children.length) specific.appendChild(schedSpecificRow(""));

  $("#sc-add-time").onclick = () => times.appendChild(schedTimeRow("20:00"));
  $("#sc-add-specific").onclick = () => specific.appendChild(schedSpecificRow(""));

  const start = $("#sc-start");
  if (!start.value) start.value = new Date().toISOString().slice(0, 10);

  // Чекбоксы дней недели: переключаем подсветку и подсказку
  const weekBox = document.querySelector("#sc-weekdays");
  if (weekBox && !weekBox.children.length) weekBox.innerHTML = weekdayChecksHTML([]);
  if (weekBox) {
    weekBox.onchange = (e) => {
      const label = e.target && e.target.closest ? e.target.closest("label.day") : null;
      if (label) label.classList.toggle("on", !!e.target.checked);
      updateWeekdayHint();
    };
  }
  updateWeekdayHint();
}

// ---------- роутер ----------

let renderSeq = 0;

/** Пользователь что-то печатает — тихое обновление не должно это сбрасывать. */
function isEditing() {
  const el = document.activeElement;
  if (el && ["INPUT", "TEXTAREA", "SELECT"].includes(el.tagName)) {
    // поля с датой/временем заполняются сами — им можно не мешать
    if (!["date", "time", "datetime-local", "checkbox", "radio"].includes(el.type)) {
      return true;
    }
  }
  // незавершённый ввод в формах создания (фокус мог уйти на кнопку)
  return ["#p-first", "#p-last", "#p-email", "#m-username"].some((sel) => {
    const node = $(sel);
    return node && node.value.trim() !== "";
  });
}

function render(silent) {
  // тихое обновление (поллинг опекуна) не трогает экран, пока там ввод
  if (silent && isEditing()) return;

  const seq = ++renderSeq;
  clearTimers();
  const app = $("#app");
  $("#who").textContent = modeLabel();

  // авторизация может быть в httpOnly-cookie — тогда S.token пустой,
  // но S.user уже получен через /auth/me
  if (!S.user) {
    S.view = "login";
    app.innerHTML = loginView();
    bindLogin();
    return;
  }

  if (S.view === "patient") {
    patientView().then((html) => {
      if (seq !== renderSeq) return; // экран уже сменился
      app.innerHTML = html;
      bindPatient();
    });
    return;
  }
  if (S.view === "intake") {
    app.innerHTML = intakeView();
    bindIntake();
    return;
  }
  if (S.view === "verify") {
    app.innerHTML = verifyView();
    bindVerify();
    return;
  }
  if (S.view === "guardian") {
    guardianView().then((html) => {
      if (seq !== renderSeq) return;
      app.innerHTML = html;
      bindGuardian();
    });
    return;
  }
  if (S.view === "profile") {
    profileView().then((html) => {
      if (seq !== renderSeq) return;
      app.innerHTML = html;
      bindProfile();
    });
    return;
  }
  if (S.view === "patient_profile") {
    patientProfileView().then((html) => {
      if (seq !== renderSeq) return;
      app.innerHTML = html;
      bindPatientProfile();
    });
    return;
  }
  S.view = homeViewFor(S.user.role);
  render();
}

// ---------- старт ----------

// Enter в поле = нажать главную кнопку формы. В проекте нет ни одного <form>,
// поэтому без этого Enter в пароле ничего не делал.
document.addEventListener("keydown", (event) => {
  if (event.key !== "Enter") return;
  const el = event.target;
  if (!el || !["INPUT", "SELECT"].includes(el.tagName)) return;
  if (["checkbox", "radio", "button"].includes(el.type)) return;
  const scope = el.closest("form") || el.closest(".grid");
  if (!scope) return;
  const button = scope.querySelector("button.block:not([disabled]), button[type='submit']");
  if (!button) return;
  event.preventDefault();
  button.click();
});

(async function init() {
  let serverDown = false;
  try {
    const health = await api("GET", "/health");
    S.authMode = health.auth_mode;
  } catch (e) {
    // сервер недоступен — не висим на «Загрузка…»
    serverDown = true;
    const note = $("#boot-note");
    if (note) note.hidden = false;
  }

  // Сессия может жить в httpOnly-cookie после входа через Google —
  // поэтому /auth/me запрашиваем всегда, даже без токена в localStorage.
  let sessionChecked = false;
  try {
    const wanted = APP_MODE === "patient" ? "patient" : "guardian";
    const me = await api("GET", "/auth/me?role=" + wanted);
    sessionChecked = true;
    S.user = me;
    if (me.token && me.token !== "-") S.token = me.token;
    if (
      (APP_MODE === "patient" && me.role !== "patient") ||
      (APP_MODE === "guardian" && me.role === "patient")
    ) {
      logout();
      return;
    }
    localStorage.setItem(STORE_USER, JSON.stringify(me));
    S.view = homeViewFor(me.role);
  } catch (e) {
    /* нет сессии — экран входа */
  }

  // Оба стартовых запроса упали → показываем ошибку вместо белого экрана.
  if (serverDown && !sessionChecked) {
    $("#app").innerHTML = `
      <div class="card">
        <h1>Сервер недоступен</h1>
        <p class="muted">Не удалось связаться с сервером. Проверьте соединение и попробуйте снова.</p>
        <button class="block" onclick="location.reload()">Повторить</button>
      </div>`;
    return;
  }
  render();
})();
