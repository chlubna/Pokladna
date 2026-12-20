/* Pokladna - dotykové rozhraní pro Redmi Pad SE */

const VOUCHER_CATEGORY_ID = 5;
const VOUCHER_CATEGORY_NAME = "Dárkový poukaz";
const UI_RELOAD_AT_KEY = "pokladna_auto_reload_at";
const UI_RELOAD_SS_KEY = "pokladna_auto_reload_screensaver";

const state = {
  categories: [],
  settings: {},
  today: "",
  // Kalkulačka
  calcQty: null,        // např. 3 při "3 × 65"
  calcInput: "",        // aktuální zadávané číslo (Kč nebo ks před ×)
  // Košík
  cart: [],             // [{ category_id, category_name, vat_rate, quantity, unit_price_kc }]
  cartOrderId: null,    // ID navázané beta online objednávky při namarkování
  voucherRedeemedKc: 0, // uplatněný dárkový poukaz na aktuální košík (Kč)
  cartRequestId: null,  // idempotency klíč pro aktuální košík
  isSubmittingSale: false,
  pendingSalePromise: null,
  isSubmittingStorno: false,
  isSubmittingZ: false,
  // Voucher modal
  voucherModalInputStr: "",
  voucherModalSource: null,
  voucherModalStep: "quick",
  // PIN session cache pro Nastavení a Uzávěrky
  unlockedPin: null,
  unlockedReportsPin: null,
  pinResolver: null,
  pinBuffer: "",
  // Sledování neuložených změn v Nastavení
  settingsSnapshot: null,
  isSavingSettings: false,
  unsavedSettingsResolver: null,
  // Reporty
  reportMode: "today",
  zKindFilter: "ALL",
  zReportsCache: [],
  emailZReport: null,
  isSendingZEmail: false,
  stornoReceiptId: null,
  editItemIdx: null,
  // Spořič obrazovky
  idleTimer: null,
  screensaverActive: false,
  screensaverStartedAt: null,
  namedaysDate: null,
  // Automatické obnovení při nové verzi FE
  initialUiVersion: null,
  pendingUiReload: false,
  // Mobilní režim ("auto" | "mobile" | "tablet")
  uiModePref: localStorage.getItem("pokladna_ui_mode") || "auto",
  mobileCartOpen: false,
  eetStatus: null,
  outboxStatus: null,
  networkStatus: null,
  batteryStatus: null,
  // Beta online objednávky
  orders: [],
  ordersNewCount: 0,
  ordersFilter: "ALL",
  ordersBusyLevel: "normal",
  ordersMutedCount: 0,
  ordersLastSoundAt: 0,
  ordersSyncMeta: { cloud_configured: false, cloud_url: "", last_sync_at: "", last_sync_error: "" },
  activeOrderDetail: null,
};

const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => Array.from(document.querySelectorAll(sel));

/* Jemné zvukové kliknutí (Web Audio API, offline bez externích souborů) */
let audioCtx = null;
function ensureAudioCtx() {
  if (!audioCtx) {
    audioCtx = new (window.AudioContext || window.webkitAudioContext)();
  }
  if (audioCtx.state === "suspended") {
    audioCtx.resume().catch(() => {});
  }
  return audioCtx;
}

function playClickSound(freq = 660, duration = 0.025) {
  try {
    const ctx = ensureAudioCtx();
    const osc = ctx.createOscillator();
    const gain = ctx.createGain();
    osc.type = "sine";
    osc.frequency.setValueAtTime(freq, ctx.currentTime);
    gain.gain.setValueAtTime(0.055, ctx.currentTime);
    gain.gain.exponentialRampToValueAtTime(0.001, ctx.currentTime + duration);
    osc.connect(gain);
    gain.connect(ctx.destination);
    osc.start();
    osc.stop(ctx.currentTime + duration);
  } catch (_) {}
}

/* Krátké pokladní cinknutí po úspěšném uložení dokladu (Web Audio API) */
function playCashRegisterSound() {
  try {
    const ctx = ensureAudioCtx();
    const now = ctx.currentTime;
    const partials = [
      // První kratší cink (G6)
      { start: 0.0, freq: 1567.98, peak: 0.143, decay: 0.16 },
      { start: 0.0, freq: 3135.96, peak: 0.046, decay: 0.08 },
      // Druhý jasný zvonek s kovovým dozvukem (C7 + jemné harmonické zvonku)
      { start: 0.075, freq: 2093.0, peak: 0.182, decay: 0.55 },
      { start: 0.075, freq: 4186.01, peak: 0.059, decay: 0.22 },
      { start: 0.075, freq: 5768.0, peak: 0.023, decay: 0.12 },
    ];
    partials.forEach(({ start, freq, peak, decay }) => {
      const t0 = now + start;
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.type = "sine";
      osc.frequency.setValueAtTime(freq, t0);
      gain.gain.setValueAtTime(0.0008, t0);
      gain.gain.linearRampToValueAtTime(peak, t0 + 0.004);
      gain.gain.exponentialRampToValueAtTime(0.0008, t0 + decay);
      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.start(t0);
      osc.stop(t0 + decay + 0.02);
    });
  } catch (_) {}
}

/* Příjemný gong upozornění na novou online objednávku (Web Audio API) */
function playOrderChime() {
  try {
    const ctx = ensureAudioCtx();
    const now = ctx.currentTime;
    const notes = [523.25, 659.25, 783.99, 1046.5]; // C5, E5, G5, C6
    notes.forEach((freq, i) => {
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.type = "triangle";
      osc.frequency.setValueAtTime(freq, now + i * 0.14);
      gain.gain.setValueAtTime(0.001, now + i * 0.14);
      gain.gain.linearRampToValueAtTime(0.22, now + i * 0.14 + 0.02);
      gain.gain.exponentialRampToValueAtTime(0.001, now + i * 0.14 + 0.42);
      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.start(now + i * 0.14);
      osc.stop(now + i * 0.14 + 0.45);
    });
  } catch (_) {}
}

function fmtKcWhole(halere) {
  const sign = halere < 0 ? "-" : "";
  const absH = Math.abs(Math.round(halere));
  const kc = Math.floor(absH / 100);
  const rem = absH % 100;
  const kcStr = kc.toString().replace(/\B(?=(\d{3})+(?!\d))/g, " ");
  if (rem === 0) return `${sign}${kcStr} Kč`;
  return `${sign}${kcStr},${String(rem).padStart(2, "0")} Kč`;
}

function fmtKcDec(halere) {
  const sign = halere < 0 ? "-" : "";
  const absH = Math.abs(Math.round(halere));
  const kc = Math.floor(absH / 100);
  const rem = absH % 100;
  const kcStr = kc.toString().replace(/\B(?=(\d{3})+(?!\d))/g, " ");
  return `${sign}${kcStr},${String(rem).padStart(2, "0")} Kč`;
}

function fmtTime(iso) {
  if (!iso) return "-";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString("cs-CZ", {
    day: "2-digit",
    month: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  });
}

const PRINT_ERROR_MSG = "CHYBA TISKU - ZKONTROLUJTE TISKÁRNU";

function showToast(msg, opts = {}) {
  const el = document.createElement("div");
  el.className = `toast ${opts.error ? "error" : ""} ${opts.printError ? "toast-print-error" : ""}`.trim();
  el.innerHTML = opts.subMsg
    ? `<div class="toast-text"><div class="toast-main">${escapeHtml(msg)}</div><div class="toast-sub">${escapeHtml(opts.subMsg)}</div></div>`
    : `<span class="toast-main">${escapeHtml(msg)}</span>`;
  if (opts.actionLabel && opts.onAction) {
    const btn = document.createElement("button");
    btn.className = "toast-btn";
    btn.textContent = opts.actionLabel;
    btn.onclick = () => {
      opts.onAction();
      el.remove();
    };
    el.appendChild(btn);
  }
  $("#toast-container").appendChild(el);
  setTimeout(() => el.remove(), opts.duration || 4500);
}

function showPrintErrorToast(subMsg = "", opts = {}) {
  showToast(PRINT_ERROR_MSG, {
    ...opts,
    error: true,
    printError: true,
    subMsg,
    duration: opts.duration || 7000,
  });
}

function escapeHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function initUiVersion() {
  const meta = document.querySelector('meta[name="ui-version"]');
  const ver = meta ? (meta.getAttribute("content") || "").trim() : "";
  if (ver) state.initialUiVersion = ver;
}

function updateReloadBadge() {
  const fsBtn = $("#btn-fullscreen");
  if (!fsBtn) return;
  fsBtn.classList.toggle("has-update", !!state.pendingUiReload);
  if (state.pendingUiReload) {
    fsBtn.title = "K dispozici nová verze – klepnutím obnovíte (jinak se obnoví na spořiči)";
  } else {
    const active = !!(document.fullscreenElement || document.webkitFullscreenElement);
    fsBtn.title = active ? "Ukončit celou obrazovku a obnovit" : "Celá obrazovka / Obnovit";
  }
}

function canSafelyAutoReloadUi() {
  if (!state.pendingUiReload) return false;
  if (!state.screensaverActive) return false;
  if (state.cart.length > 0) return false;
  if (hasUnsavedSettings()) return false;
  if (state.isSubmittingSale || state.isSubmittingStorno || state.isSubmittingZ) return false;
  const anyModalOpen = $$(".modal").some((m) => !m.classList.contains("hidden"));
  if (anyModalOpen) return false;
  try {
    const lastAt = Number(sessionStorage.getItem(UI_RELOAD_AT_KEY) || "0");
    if (lastAt && Date.now() - lastAt < 60 * 1000) return false;
  } catch (_) {}
  return true;
}

function maybeAutoReloadUi() {
  if (!canSafelyAutoReloadUi()) return;
  try {
    sessionStorage.setItem(UI_RELOAD_AT_KEY, String(Date.now()));
    const isDimmed = !!$("#screensaver")?.classList.contains("is-dimmed");
    sessionStorage.setItem(UI_RELOAD_SS_KEY, isDimmed ? "dimmed" : "1");
  } catch (_) {}
  window.location.reload();
}

function checkUiVersionHeader(ver) {
  const clean = (ver || "").trim();
  if (!clean) return;
  if (!state.initialUiVersion) {
    state.initialUiVersion = clean;
    return;
  }
  if (clean !== state.initialUiVersion && !state.pendingUiReload) {
    state.pendingUiReload = true;
    updateReloadBadge();
  }
  if (state.pendingUiReload) {
    maybeAutoReloadUi();
  }
}

async function api(url, options = {}) {
  const headers = { "Content-Type": "application/json", ...(options.headers || {}) };
  const res = await fetch(url, { cache: "no-store", ...options, headers });
  const uiVer = res.headers ? res.headers.get("X-UI-Version") : null;
  if (uiVer) checkUiVersionHeader(uiVer);
  if (!res.ok) {
    let detail = `Chyba ${res.status}`;
    try {
      const data = await res.json();
      if (data.detail) detail = data.detail;
    } catch (_) {}
    const err = new Error(detail);
    err.status = res.status;
    throw err;
  }
  return res.json();
}

/* ==================== PIN MODAL ==================== */

function askPin(title = "Zadejte 4místný PIN", opts = {}) {
  return new Promise((resolve) => {
    state.pinBuffer = "";
    state.pinResolver = resolve;
    $("#pin-modal-title").textContent = title;
    $("#pin-error").textContent = "";
    const closeBtn = $("#btn-pin-close");
    if (closeBtn) closeBtn.classList.toggle("hidden", !!opts.required);
    renderPinDots();
    $("#modal-pin").classList.remove("hidden");
  });
}

function renderPinDots() {
  const dots = $$("#pin-dots span");
  dots.forEach((d, idx) => d.classList.toggle("filled", idx < state.pinBuffer.length));
}

async function handlePinKey(key) {
  if (key === "CLEAR") {
    state.pinBuffer = "";
    $("#pin-error").textContent = "";
    renderPinDots();
    return;
  }
  if (key === "BACK") {
    state.pinBuffer = state.pinBuffer.slice(0, -1);
    renderPinDots();
    return;
  }
  if (state.pinBuffer.length >= 4) return;
  state.pinBuffer += key;
  renderPinDots();

  if (state.pinBuffer.length === 4) {
    try {
      await api("/api/pin/verify", {
        method: "POST",
        body: JSON.stringify({ pin: state.pinBuffer }),
      });
      const pin = state.pinBuffer;
      const r = state.pinResolver;
      state.pinResolver = null;
      closeModal("modal-pin");
      if (r) r(pin);
    } catch (err) {
      $("#pin-error").textContent = "Nesprávný PIN";
      state.pinBuffer = "";
      renderPinDots();
    }
  }
}

function closeModal(id) {
  $(`#${id}`).classList.add("hidden");
  if (id === "modal-cash-done") {
    stopCashDoneDrawerPoll();
  }
  if (id === "modal-pin" && state.pinResolver) {
    const r = state.pinResolver;
    state.pinResolver = null;
    r(null);
  }
  if (id === "modal-unsaved-settings" && state.unsavedSettingsResolver) {
    const r = state.unsavedSettingsResolver;
    state.unsavedSettingsResolver = null;
    r("stay");
  }
}

let cashDonePollTimer = null;
let cashDoneCountdownTimer = null;
let cashDonePollInFlight = false;
let cashDonePollToken = 0;

function stopCashDoneDrawerPoll() {
  cashDonePollToken += 1;
  if (cashDonePollTimer !== null) {
    clearTimeout(cashDonePollTimer);
    cashDonePollTimer = null;
  }
  if (cashDoneCountdownTimer !== null) {
    clearInterval(cashDoneCountdownTimer);
    cashDoneCountdownTimer = null;
  }
  cashDonePollInFlight = false;
}

function openCashDoneModal(receipt, method = "cash") {
  const modal = $("#modal-cash-done");
  const card = modal?.querySelector(".modal-cash-done-card");
  if (!modal || !card) return;
  stopCashDoneDrawerPoll();

  const isCard = method === "card";
  const paidH = Number((isCard ? receipt.card_paid_halere : receipt.cash_paid_halere) || 0);
  const totalH = Number(receipt.total_halere || 0);
  const voucherH = Number(receipt.voucher_redeemed_halere || 0);

  card.classList.toggle("is-card", isCard);
  $("#cash-done-receipt-no").textContent = `Doklad ${receipt.receipt_no || ""}`.trim();
  if (isCard) {
    $("#cash-done-label").textContent = voucherH > 0 ? "DOPLATEK KARTOU" : "KARTOU";
  } else {
    $("#cash-done-label").textContent = voucherH > 0 ? "DOPLATEK HOTOVĚ" : "HOTOVĚ";
  }
  $("#cash-done-amount").textContent = fmtKcWhole(paidH);

  const subEl = $("#cash-done-sub");
  if (voucherH > 0) {
    subEl.textContent = `Celkem ${fmtKcWhole(totalH)} • poukaz ${fmtKcWhole(voucherH)}`;
    subEl.classList.remove("hidden");
  } else {
    subEl.textContent = "";
    subEl.classList.add("hidden");
  }

  const hintEl = $("#cash-done-hint");
  modal.onclick = () => closeModal("modal-cash-done");
  modal.classList.remove("hidden");

  const token = cashDonePollToken;

  if (isCard) {
    const rawSec = parseInt(state.settings.post_sale_card_seconds ?? 20, 10);
    let remaining = Number.isFinite(rawSec) ? Math.min(120, Math.max(3, rawSec)) : 20;
    hintEl.textContent = `Zavře se za ${remaining} s • klepněte`;
    cashDoneCountdownTimer = setInterval(() => {
      if (token !== cashDonePollToken) return;
      remaining -= 1;
      if (remaining <= 0) {
        closeModal("modal-cash-done");
        return;
      }
      hintEl.textContent = `Zavře se za ${remaining} s • klepněte`;
    }, 1000);
    return;
  }

  const drawerOpened = Boolean(receipt.print_result?.drawer_opened);
  const isMock = receipt.print_result?.driver === "mock";
  hintEl.textContent =
    drawerOpened && !isMock ? "Zavřete šuplík nebo klepněte" : "Klepněte pro zavření";

  // Sledování zavření šuplíku (čekáme nejdřív na seenOpen=true, aby se modál nezavřel ještě během tisku před pulzem ESC p)
  if (isMock) return;
  const deadline = Date.now() + 180000;
  let seenOpen = false;

  const scheduleNext = (delayMs) => {
    if (token !== cashDonePollToken) return;
    if (Date.now() >= deadline) {
      hintEl.textContent = "Klepněte pro zavření";
      return;
    }
    cashDonePollTimer = setTimeout(pollOnce, delayMs);
  };

  const pollOnce = async () => {
    if (token !== cashDonePollToken || cashDonePollInFlight) return;
    cashDonePollInFlight = true;
    try {
      const resp = await fetch("/api/drawer/status", { cache: "no-store" });
      if (token !== cashDonePollToken) return;
      if (resp.ok) {
        const st = await resp.json();
        if (st.supported === false) {
          hintEl.textContent = "Klepněte pro zavření";
          stopCashDoneDrawerPoll();
          return;
        }
        if (st.open === true) {
          seenOpen = true;
          hintEl.textContent = "Zavřete šuplík nebo klepněte";
        } else if (st.open === false && seenOpen) {
          closeModal("modal-cash-done");
          return;
        }
      }
    } catch (_) {
      // Tichý retry při krátkém výpadku
    } finally {
      cashDonePollInFlight = false;
    }
    scheduleNext(500);
  };

  scheduleNext(350);
}

/* ==================== BOOTSTRAP & CLOCK ==================== */

function localIsoDate(d = new Date()) {
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}

function updateClock() {
  const now = new Date();
  const todayLocal = localIsoDate(now);
  if (state.today && todayLocal !== state.today) {
    const prevDay = state.today;
    state.today = todayLocal;
    if ($("#rec-date-from")?.value === prevDay && $("#rec-date-to")?.value === prevDay) {
      $("#rec-date-from").value = todayLocal;
      $("#rec-date-to").value = todayLocal;
    }
    loadNamedays();
  }
  const timeStr = now.toLocaleTimeString("cs-CZ", {
    hour: "2-digit",
    minute: "2-digit",
  });
  $("#live-clock").textContent = timeStr;
  const ssTime = $("#screensaver-time");
  const ssDate = $("#screensaver-date");
  if (ssTime) ssTime.textContent = timeStr;
  if (ssDate) {
    const dateStr = now.toLocaleDateString("cs-CZ", {
      weekday: "long",
      day: "numeric",
      month: "long",
      year: "numeric",
    });
    ssDate.textContent = dateStr.charAt(0).toUpperCase() + dateStr.slice(1);
  }
  if (state.screensaverActive) {
    const ssEl = $("#screensaver");
    if (
      ssEl &&
      state.screensaverStartedAt &&
      Date.now() - state.screensaverStartedAt >= 60 * 60 * 1000
    ) {
      ssEl.classList.add("is-dimmed");
    }
    refreshBatteryStatus();
    moveScreensaverContent();
  }
}

function moveScreensaverContent() {
  const inner = $("#screensaver-inner");
  if (!inner) return;
  const vw = window.innerWidth;
  const vh = window.innerHeight;
  const iw = inner.offsetWidth;
  const ih = inner.offsetHeight;
  // Cca 1 cm bezpečný okraj od stran a horní hrany; dole místo navíc pro text nápovědy
  const marginX = 38;
  const marginTop = 38;
  const marginBottom = 56;
  const maxDx = Math.max(0, Math.floor((vw - iw) / 2 - marginX));
  const maxUp = Math.max(0, Math.floor((vh - ih) / 2 - marginTop));
  const maxDown = Math.max(0, Math.floor((vh - ih) / 2 - marginBottom));
  const dx = maxDx > 0 ? Math.round((Math.random() * 2 - 1) * maxDx) : 0;
  const dy =
    maxUp + maxDown > 0 ? Math.round(-maxUp + Math.random() * (maxUp + maxDown)) : 0;
  inner.style.transform = `translate(${dx}px, ${dy}px)`;
}

async function loadNamedays() {
  const todayIso = localIsoDate();
  if (state.namedaysDate === todayIso) return;
  try {
    const data = await api("/api/namedays");
    const box = $("#screensaver-namedays");
    if (data.today || data.tomorrow) {
      $("#ss-nameday-today").textContent = data.today || "–";
      $("#ss-nameday-tomorrow").textContent = data.tomorrow || "–";
      box.classList.remove("hidden");
      state.namedaysDate = data.date || todayIso;
    }
  } catch (_) {}
}

function showScreensaver(opts = {}) {
  if (state.screensaverActive) return;
  const ssEl = $("#screensaver");
  const inner = $("#screensaver-inner");
  const restoreDimmed = !!opts.restoreDimmed;
  ssEl.classList.toggle("is-dimmed", restoreDimmed);
  if (inner) inner.style.transform = "translate(0px, 0px)";
  updateClock();
  loadNamedays();
  refreshEetStatus();
  refreshBatteryStatus();
  state.screensaverStartedAt = restoreDimmed ? Date.now() - 60 * 60 * 1000 : Date.now();
  state.screensaverActive = true;
  ssEl.classList.remove("hidden");
  if (restoreDimmed) moveScreensaverContent();
  maybeAutoReloadUi();
}

function hideScreensaver() {
  if (!state.screensaverActive) return;
  state.screensaverActive = false;
  state.screensaverStartedAt = null;
  const ssEl = $("#screensaver");
  ssEl.classList.add("hidden");
  ssEl.classList.remove("is-dimmed");
  const inner = $("#screensaver-inner");
  if (inner) inner.style.transform = "translate(0px, 0px)";
  resetIdleTimer();
}

function resetIdleTimer() {
  if (state.idleTimer) {
    clearTimeout(state.idleTimer);
    state.idleTimer = null;
  }
  const mins = Number(state.settings.screensaver_minutes ?? 5);
  if (!mins || mins <= 0) return;
  state.idleTimer = setTimeout(() => {
    // Nespouštíme spořič, pokud je zrovna otevřený nějaký modál (např. platba nebo PIN)
    const anyModalOpen = $$(".modal").some((m) => !m.classList.contains("hidden"));
    if (!anyModalOpen) {
      showScreensaver();
    } else {
      resetIdleTimer();
    }
  }, mins * 60 * 1000);
}

async function bootstrap() {
  const data = await api("/api/bootstrap");
  state.categories = data.categories;
  state.settings = data.settings;
  state.today = data.today;

  $("#shop-title").textContent = data.settings.shop_name || "Pokladna";
  const badge = $("#printer-badge");
  if (data.settings.printer_mode === "epson_usb") {
    badge.textContent = "Tiskárna: Epson USB";
    badge.className = "status-pill pill-ok";
  } else {
    badge.textContent = "Tiskárna: Náhled";
    badge.className = "status-pill pill-mock";
  }

  const lockBtn = $("#btn-lock-app");
  if (lockBtn) lockBtn.classList.toggle("hidden", !data.settings.pin_protect_app);

  if (data.outbox_status) {
    state.outboxStatus = data.outbox_status;
  }
  if (data.network_status) {
    state.networkStatus = data.network_status;
  }
  if (data.eet_status) {
    renderEetStatus(data.eet_status);
  }
  renderOutboxStatus(state.outboxStatus);
  renderNetworkStatus(state.networkStatus);

  const ordersTab = $("#nav-tab-orders");
  if (ordersTab) {
    ordersTab.classList.toggle("hidden", data.settings.orders_beta_enabled === false);
  }
  const cameraTab = $("#nav-tab-camera");
  if (cameraTab) {
    cameraTab.classList.toggle("hidden", data.settings.camera_enabled !== true);
  }
  state.ordersBusyLevel = data.orders_busy_level || data.settings.orders_busy_level || "normal";
  if (data.settings.orders_beta_enabled !== false) {
    refreshOrders({ fromPoll: false });
  } else {
    updateOrdersAlertUI(0, []);
  }

  renderCategories();
  renderCalc();
  renderCart();
  resetIdleTimer();
  loadNamedays();

  // Předvyplnit datum filtrů
  if (!$("#rec-date-from").value) {
    $("#rec-date-from").value = data.today;
    $("#rec-date-to").value = data.today;
  }
}

/* ==================== KALKULAČKA + KATEGORIE ==================== */

function hexToRgb(hex) {
  const m = /^#?([a-f\d]{2})([a-f\d]{2})([a-f\d]{2})$/i.exec((hex || "").trim());
  if (!m) return { r: 5, g: 150, b: 105 };
  return { r: parseInt(m[1], 16), g: parseInt(m[2], 16), b: parseInt(m[3], 16) };
}

const POC_THEMES = {
  "#e11d48": { bg: "#fff1f2", border: "#e11d48", text: "#4c0519", badgeBg: "#fecdd3", badgeText: "#881337" },
  "#16a34a": { bg: "#f0fdf4", border: "#16a34a", text: "#052e16", badgeBg: "#bbf7d0", badgeText: "#14532d" },
  "#10b981": { bg: "#ecfdf5", border: "#10b981", text: "#022c22", badgeBg: "#a7f3d0", badgeText: "#064e3b" },
  "#14b8a6": { bg: "#f0fdfa", border: "#14b8a6", text: "#042f2e", badgeBg: "#99f6e4", badgeText: "#134e4a" },
  "#f59e0b": { bg: "#fffbeb", border: "#f59e0b", text: "#451a03", badgeBg: "#fde68a", badgeText: "#78350f" },
  "#6366f1": { bg: "#eef2ff", border: "#6366f1", text: "#1e1b4b", badgeBg: "#c7d2fe", badgeText: "#312e81" },
};

function getCategoryTheme(hex) {
  const norm = (hex || "").trim().toLowerCase();
  if (POC_THEMES[norm]) return POC_THEMES[norm];
  const { r, g, b } = hexToRgb(norm);
  return {
    bg: `rgba(${r}, ${g}, ${b}, 0.10)`,
    border: `rgb(${r}, ${g}, ${b})`,
    text: "#0f172a",
    badgeBg: `rgba(${r}, ${g}, ${b}, 0.24)`,
    badgeText: `rgb(${Math.round(r * 0.45)}, ${Math.round(g * 0.45)}, ${Math.round(b * 0.45)})`,
  };
}

function pickCategoryIcon(name, idx) {
  const n = (name || "").toLowerCase();
  if (/potravin|čokol|cokol|sladk|bonbon|pralink/.test(n)) return "🍫";
  if (/řezan|rezan/.test(n)) return "🌹";
  if (/živ|ziv|hrnkov|pokojov|rostlin/.test(n)) return "🪴";
  if (/vazb/.test(n)) return "💐";
  if (/dekor|ostatn|dárk|dark/.test(n)) return "🎁";
  return ["🌹", "🪴", "🍫", "🎁"][idx] || "🏷️";
}

function renderCategories() {
  const grid = $("#category-grid");
  grid.innerHTML = "";
  state.categories.forEach((cat, idx) => {
    const btn = document.createElement("button");
    btn.className = "pos-btn cat-btn";
    const t = getCategoryTheme(cat.color);
    btn.style.backgroundColor = t.bg;
    btn.style.borderColor = t.border;
    btn.style.color = t.text;

    const hasEmoji = /^[\p{Emoji}]/u.test(cat.name);
    const label = hasEmoji ? cat.name : `${pickCategoryIcon(cat.name, idx)} ${cat.name}`;
    btn.innerHTML = `
      <span class="cat-btn-name">${escapeHtml(label)}</span>
      <span class="cat-btn-vat" style="background:${t.badgeBg};color:${t.badgeText};">${cat.vat_rate} % DPH</span>
    `;
    btn.onclick = () => addEntryToCart(cat);
    grid.appendChild(btn);
  });
}

function renderCalc() {
  const valEl = $("#calc-value");
  const hintEl = $("#calc-mode-hint");
  const eqEl = $("#calc-preview-eq");

  const currentNum = state.calcInput ? parseInt(state.calcInput, 10) : 0;
  if (state.calcQty !== null) {
    hintEl.textContent = "Zadejte cenu za 1 ks a vyberte druh zboží";
    valEl.textContent = `${state.calcQty} × ${state.calcInput ? currentNum.toLocaleString("cs-CZ") : "_"} Kč`;
    eqEl.textContent = currentNum > 0 ? `= ${(state.calcQty * currentNum).toLocaleString("cs-CZ")} Kč` : "";
  } else {
    hintEl.textContent = "Zadejte částku (nebo počet × cenu) a klepněte na zboží";
    valEl.textContent = `${currentNum.toLocaleString("cs-CZ")} Kč`;
    eqEl.textContent = "";
  }
}

function handleCalcKey(key) {
  if (key === "CLEAR") {
    playClickSound(440);
    state.calcQty = null;
    state.calcInput = "";
    renderCalc();
    return;
  }
  if (key === "BACK") {
    playClickSound(520);
    if (state.calcInput.length > 0) {
      state.calcInput = state.calcInput.slice(0, -1);
    } else if (state.calcQty !== null) {
      state.calcInput = String(state.calcQty);
      state.calcQty = null;
    }
    renderCalc();
    return;
  }
  if (key === "MUL") {
    playClickSound(780);
    const qty = parseInt(state.calcInput || "0", 10);
    if (qty > 0 && qty <= 9999 && state.calcQty === null) {
      state.calcQty = qty;
      state.calcInput = "";
      renderCalc();
    }
    return;
  }
  // Číslice 0-9
  playClickSound(680);
  if (state.calcInput.length >= 6) return;
  if (state.calcInput === "" && key === "0") return;
  state.calcInput += key;
  renderCalc();
}

function newRequestId() {
  if (window.crypto && typeof window.crypto.randomUUID === "function") {
    return window.crypto.randomUUID();
  }
  return `req-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
}

function addEntryToCart(category) {
  const num = parseInt(state.calcInput || "0", 10);
  if (num <= 0) {
    playClickSound(320, 0.07);
    const box = $("#calc-display-box");
    box.classList.add("shake");
    setTimeout(() => box.classList.remove("shake"), 260);
    return;
  }
  playClickSound(920, 0.04);
  const qty = state.calcQty !== null ? state.calcQty : 1;
  if (!state.cartRequestId) {
    state.cartRequestId = newRequestId();
  }
  state.cart.push({
    category_id: category.id,
    category_name: category.name,
    custom_name: "",
    vat_rate: category.vat_rate,
    quantity: qty,
    unit_price_kc: num,
  });
  state.calcQty = null;
  state.calcInput = "";
  renderCalc();
  renderCart();
}

function addVoucherToCart() {
  addEntryToCart({
    id: VOUCHER_CATEGORY_ID,
    name: VOUCHER_CATEGORY_NAME,
    vat_rate: 0,
  });
}

/* ==================== KOŠÍK & VÝPOČTY ==================== */

function computeCartPreview() {
  let finalKc = 0;
  let goodsKc = 0;
  let voucherSoldKc = 0;
  const lineTotals = [];
  const byVat = {};

  for (const item of state.cart) {
    const lineSub = item.quantity * item.unit_price_kc;
    finalKc += lineSub;
    if (item.category_id === VOUCHER_CATEGORY_ID) {
      voucherSoldKc += lineSub;
    } else {
      goodsKc += lineSub;
      byVat[item.vat_rate] = (byVat[item.vat_rate] || 0) + lineSub;
    }
    lineTotals.push({ lineSub });
  }

  if (state.voucherRedeemedKc > goodsKc) {
    state.voucherRedeemedKc = goodsKc;
  }
  const voucherAppliedKc = Math.max(0, Math.min(state.voucherRedeemedKc, goodsKc));
  const dueKc = Math.max(0, finalKc - voucherAppliedKc);

  return { finalKc, goodsKc, voucherSoldKc, voucherAppliedKc, dueKc, lineTotals, byVat };
}

function renderCart() {
  const list = $("#cart-items");
  const calc = computeCartPreview();
  const hasItems = state.cart.length > 0;

  $("#cart-count-badge").textContent =
    state.cart.length === 1 ? "1 položka" : `${state.cart.length} položek`;
  $("#btn-clear-cart").disabled = !hasItems;
  $("#btn-pay-cash").disabled = !hasItems || calc.finalKc <= 0;
  $("#btn-pay-card").disabled = !hasItems || calc.finalKc <= 0;

  if (!hasItems) {
    list.innerHTML = `
      <div class="cart-empty">
        <div class="cart-empty-icon">🧾</div>
        <div>Zatím žádné položky</div>
        <small>Naťukejte částku (nebo počet × cenu) a vyberte druh zboží</small>
      </div>
    `;
  } else {
    list.innerHTML = "";
    state.cart.forEach((item, idx) => {
      const lt = calc.lineTotals[idx];
      const isVoucher = item.category_id === VOUCHER_CATEGORY_ID;
      const catObj = state.categories.find((c) => c.id === item.category_id);
      const t = isVoucher
        ? { badgeBg: "#bfdbfe", badgeText: "#1e40af", border: "#2563eb" }
        : getCategoryTheme(catObj?.color);
      const displayName = (item.custom_name || "").trim() || item.category_name;
      const catNote = item.custom_name && item.custom_name !== item.category_name
        ? ` • ${escapeHtml(item.category_name)}`
        : "";
      const vatBadgeText = isVoucher ? "Mimo DPH" : `${item.vat_rate}%`;
      const vatSubText = isVoucher ? "Mimo DPH (poukaz)" : `DPH ${item.vat_rate} %`;
      const row = document.createElement("div");
      row.className = "cart-item";
      row.dataset.idx = idx;
      row.innerHTML = `
        <div class="cart-item-info">
          <div class="cart-item-title">
            <span class="cart-item-idx">#${idx + 1}</span>
            <span>${escapeHtml(displayName)}</span>
            <span class="vat-tag" style="background:${t.badgeBg};color:${t.badgeText};border-color:${t.border};">${vatBadgeText}</span>
          </div>
          <div class="cart-item-sub">
            ${item.quantity} ks × ${item.unit_price_kc.toLocaleString("cs-CZ")} Kč • ${vatSubText}${catNote}
          </div>
        </div>
        <div class="cart-item-right">
          <div class="cart-item-total">${lt.lineSub.toLocaleString("cs-CZ")} Kč</div>
          <button class="pos-btn item-act-btn del" title="Odebrat" data-act="del" data-idx="${idx}">×</button>
        </div>
      `;
      list.appendChild(row);
    });
    list.scrollTop = list.scrollHeight;
  }

  // Mini DPH lišta
  const vatParts = Object.keys(calc.byVat)
    .map(Number)
    .sort((a, b) => b - a)
    .map((r) => `${r}%: ${calc.byVat[r].toLocaleString("cs-CZ")} Kč`);
  if (calc.voucherSoldKc > 0) {
    vatParts.push(`Poukaz (mimo DPH): ${calc.voucherSoldKc.toLocaleString("cs-CZ")} Kč`);
  }
  $("#cart-vat-mini").textContent = vatParts.join("  •  ");

  $("#cart-total").textContent = `${calc.finalKc.toLocaleString("cs-CZ")} Kč`;

  // Mobilní spodní lišta košíku
  const mobCount = $("#mob-cart-count");
  const mobTotal = $("#mob-cart-total");
  const mobCash = $("#btn-mob-pay-cash");
  const mobCard = $("#btn-mob-pay-card");
  if (mobCount) {
    mobCount.textContent = `${state.cart.length} pol.`;
    mobTotal.textContent = `${calc.finalKc.toLocaleString("cs-CZ")} Kč`;
    mobCash.disabled = !hasItems || calc.finalKc <= 0;
    mobCard.disabled = !hasItems || calc.finalKc <= 0;
  }
  if (!hasItems && state.mobileCartOpen) {
    toggleMobileCartDrawer(false);
  }
}

function toggleMobileCartDrawer(open) {
  state.mobileCartOpen = open;
  const panel = $(".pos-receipt-panel");
  const backdrop = $("#mobile-cart-backdrop");
  if (panel) panel.classList.toggle("mobile-open", open);
  if (backdrop) backdrop.classList.toggle("hidden", !open);
}

function applyUiMode() {
  const pref = state.uiModePref;
  const w = window.innerWidth;
  const h = window.innerHeight;
  const shortLandscape = h < 520 && w > h;

  let isMobilePortrait = false;
  let isMobileLandscape = false;

  if (pref === "mobile") {
    if (shortLandscape) {
      isMobileLandscape = true;
    } else {
      isMobilePortrait = true;
    }
  } else if (pref === "tablet") {
    isMobilePortrait = false;
    isMobileLandscape = false;
  } else {
    if (shortLandscape) {
      isMobileLandscape = true;
    } else if (w < 820 || (w < 960 && h > w)) {
      isMobilePortrait = true;
    }
  }

  document.body.classList.toggle("mobile-ui", isMobilePortrait);
  document.body.classList.toggle("mobile-landscape", isMobileLandscape);
  if (!isMobilePortrait && state.mobileCartOpen) {
    toggleMobileCartDrawer(false);
  }
}

function cycleUiMode() {
  const currentlyMobile = document.body.classList.contains("mobile-ui");
  if (state.uiModePref === "auto") {
    state.uiModePref = currentlyMobile ? "tablet" : "mobile";
  } else if (state.uiModePref === "mobile") {
    state.uiModePref = "tablet";
  } else {
    state.uiModePref = "auto";
  }
  localStorage.setItem("pokladna_ui_mode", state.uiModePref);
  applyUiMode();
  const labels = {
    mobile: "📱 Mobilní zobrazení (vynuceno)",
    tablet: "🖥️ Tabletové zobrazení (vynuceno)",
    auto: "✨ Automatické zobrazení (podle displeje)",
  };
  showToast(labels[state.uiModePref]);
}

/* ==================== PLATBA HOTOVĚ & KARTOU ==================== */

function setPayButtonsDisabled(disabled) {
  $("#btn-cash-confirm-print").disabled = disabled;
  $("#btn-cash-confirm-noprint").disabled = disabled;
  $("#btn-card-confirm-print").disabled = disabled;
  $("#btn-card-confirm-noprint").disabled = disabled;
}

function openCashModal() {
  if (state.isSubmittingSale || state.cart.length === 0) return;
  setPayButtonsDisabled(false);
  renderCashModal();
  $("#modal-cash").classList.remove("hidden");
}

function renderCashModal() {
  const { finalKc, goodsKc, voucherAppliedKc, dueKc } = computeCartPreview();
  const dueText = `${dueKc.toLocaleString("cs-CZ")} Kč`;
  $("#cash-due-big").textContent = dueText;

  const vBtn = $("#btn-cash-voucher");
  const vLbl = $("#cash-voucher-btn-label");
  if (vBtn && vLbl) {
    vBtn.disabled = goodsKc <= 0;
    vBtn.classList.toggle("is-active", voucherAppliedKc > 0);
    vLbl.textContent =
      voucherAppliedKc > 0
        ? `Poukaz: -${voucherAppliedKc.toLocaleString("cs-CZ")} Kč (upravit)`
        : goodsKc <= 0
        ? "Poukaz nelze na poukaz"
        : "Uplatnit poukaz";
  }

  const subEl = $("#cash-due-sub");
  const lblEl = $("#cash-due-label");
  if (subEl) {
    if (voucherAppliedKc > 0) {
      subEl.textContent = `Nákup ${finalKc.toLocaleString("cs-CZ")} Kč − poukaz ${voucherAppliedKc.toLocaleString("cs-CZ")} Kč`;
      subEl.classList.remove("hidden");
      if (lblEl) lblEl.textContent = dueKc > 0 ? "Doplatek hotově" : "Doplatek (uhrazeno poukazem)";
    } else {
      subEl.classList.add("hidden");
      if (lblEl) lblEl.textContent = "K úhradě hotově";
    }
  }

  const printSub = $("#cash-print-sub");
  const noprintSub = $("#cash-noprint-sub");
  if (printSub && noprintSub) {
    if (dueKc === 0) {
      printSub.textContent = "účtenka (poukaz)";
      noprintSub.textContent = "jen uložit";
    } else {
      printSub.textContent = "účtenka + šuplík";
      noprintSub.textContent = "jen šuplík";
    }
  }

  $("#btn-cash-confirm-print").disabled = state.isSubmittingSale;
  $("#btn-cash-confirm-noprint").disabled = state.isSubmittingSale;
}

function renderCardModal() {
  const { finalKc, goodsKc, voucherAppliedKc, dueKc } = computeCartPreview();
  $("#card-due").textContent = `${dueKc.toLocaleString("cs-CZ")} Kč`;

  const vBtn = $("#btn-card-voucher");
  const vLbl = $("#card-voucher-btn-label");
  if (vBtn && vLbl) {
    vBtn.disabled = goodsKc <= 0;
    vBtn.classList.toggle("is-active", voucherAppliedKc > 0);
    vLbl.textContent =
      voucherAppliedKc > 0
        ? `Poukaz: -${voucherAppliedKc.toLocaleString("cs-CZ")} Kč (upravit)`
        : goodsKc <= 0
        ? "Poukaz nelze na poukaz"
        : "Uplatnit poukaz";
  }

  const subEl = $("#card-due-sub");
  const lblEl = $("#card-due-label");
  const hintEl = $("#card-pay-hint");
  if (voucherAppliedKc > 0) {
    if (subEl) {
      subEl.textContent = `Nákup ${finalKc.toLocaleString("cs-CZ")} Kč − poukaz ${voucherAppliedKc.toLocaleString("cs-CZ")} Kč`;
      subEl.classList.remove("hidden");
    }
    if (lblEl) lblEl.textContent = dueKc > 0 ? "Doplatek kartou" : "Doplatek (uhrazeno poukazem)";
    if (hintEl) {
      hintEl.textContent =
        dueKc === 0
          ? "Celý nákup je hrazen dárkovým poukazem – platební terminál není potřeba."
          : "Zadejte doplatek na platebním terminálu a po schválení platbu potvrďte.";
    }
  } else {
    if (subEl) subEl.classList.add("hidden");
    if (lblEl) lblEl.textContent = "K úhradě kartou";
    if (hintEl) hintEl.textContent = "Zadejte částku na platebním terminálu a po schválení platbu potvrďte.";
  }
}

function setVoucherStep(step) {
  state.voucherModalStep = step;
  const quickEl = $("#voucher-step-quick");
  const manualEl = $("#voucher-step-manual");
  const titleEl = $("#voucher-modal-title");
  const isManual = step === "manual";
  if (quickEl) quickEl.classList.toggle("hidden", isManual);
  if (manualEl) manualEl.classList.toggle("hidden", !isManual);
  if (titleEl) {
    titleEl.textContent = isManual ? "⌨️ ZADAT VÝŠI POUKAZU" : "💵 UPLATNIT POUKAZ";
  }
  renderVoucherModal();
}

function openVoucherModal(source) {
  const { goodsKc } = computeCartPreview();
  if (goodsKc <= 0) {
    showToast("Poukaz nelze uplatnit na nákup dárkového poukazu.", { error: true });
    return;
  }
  state.voucherModalSource = source;
  state.voucherModalInputStr = state.voucherRedeemedKc > 0 ? String(state.voucherRedeemedKc) : "";
  setVoucherStep("quick");
  $("#modal-voucher").classList.remove("hidden");
}

function renderVoucherModal() {
  const { finalKc, goodsKc } = computeCartPreview();
  const maxText = `${goodsKc.toLocaleString("cs-CZ")} Kč`;
  const quickMax = $("#voucher-max-due-quick");
  if (quickMax) quickMax.textContent = maxText;
  const clearBtn = $("#btn-voucher-clear");
  if (clearBtn) clearBtn.classList.toggle("hidden", state.voucherRedeemedKc <= 0);

  const entered = parseInt(state.voucherModalInputStr || "0", 10);
  const applied = Math.min(entered, goodsKc);
  $("#voucher-max-due").textContent = maxText;
  $("#voucher-input-display").textContent = `${entered.toLocaleString("cs-CZ")} Kč`;

  const warnEl = $("#voucher-cap-warn");
  if (warnEl) {
    if (entered > goodsKc) {
      const rem = Math.max(0, finalKc - applied);
      warnEl.textContent = `Na poukaz se nevrací – uplatní se max. ${applied.toLocaleString("cs-CZ")} Kč (doplatek ${rem.toLocaleString("cs-CZ")} Kč).`;
      warnEl.classList.remove("hidden");
    } else {
      warnEl.classList.add("hidden");
    }
  }
}

function applyVoucherAmount(enteredKc, showCapToast = false) {
  const { goodsKc } = computeCartPreview();
  const applied = Math.max(0, Math.min(enteredKc, goodsKc));
  state.voucherRedeemedKc = applied;
  closeModal("modal-voucher");
  if (state.voucherModalSource === "cash") {
    renderCashModal();
  } else if (state.voucherModalSource === "card") {
    renderCardModal();
  }
  if (showCapToast && enteredKc > goodsKc) {
    showToast(
      `Poukaz ${enteredKc.toLocaleString("cs-CZ")} Kč pokryl celý nákup (${applied.toLocaleString("cs-CZ")} Kč), na poukaz se nevrací.`
    );
  }
}

function confirmVoucherModal() {
  const entered = parseInt(state.voucherModalInputStr || "0", 10);
  applyVoucherAmount(entered, false);
}

async function submitSale(paymentMethod, cashTenderedKc = null, printReceipt = true) {
  if (state.isSubmittingSale || state.cart.length === 0) return;
  try {
    ensureAudioCtx();
  } catch (_) {}
  const { voucherAppliedKc, dueKc } = computeCartPreview();
  state.isSubmittingSale = true;
  setPayButtonsDisabled(true);
  closeModal("modal-cash");
  closeModal("modal-card");
  closeModal("modal-voucher");

  if (!state.cartRequestId) {
    state.cartRequestId = newRequestId();
  }

  const payload = {
    items: state.cart.map((it) => ({
      category_id: it.category_id,
      quantity: it.quantity,
      unit_price_kc: it.unit_price_kc,
      custom_name: (it.custom_name || "").trim() || null,
    })),
    payment_method: paymentMethod,
    cash_tendered_kc: dueKc === 0 ? null : cashTenderedKc,
    voucher_redeemed_kc: voucherAppliedKc,
    client_request_id: state.cartRequestId,
    print_receipt: printReceipt,
    order_id: state.cartOrderId || null,
  };

  const salePromise = (async () => {
    try {
      const receipt = await api("/api/receipts", {
        method: "POST",
        body: JSON.stringify(payload),
      });

      const linkedOrderId = state.cartOrderId;
      state.cart = [];
      state.cartOrderId = null;
      state.voucherRedeemedKc = 0;
      state.cartRequestId = null;
      renderCart();
      setTimeout(() => refreshEetStatus(), 900);
      if (linkedOrderId) {
        refreshOrders({ fromPoll: false });
      }

      if ($("#view-receipts").classList.contains("active")) {
        loadReceipts();
      } else if ($("#view-reports").classList.contains("active")) {
        loadReports();
      }

      if (!receipt.duplicate_ignored) {
        if (
          paymentMethod === "cash" &&
          Number(receipt.cash_paid_halere || 0) > 0 &&
          state.settings.show_post_sale_cash !== false
        ) {
          openCashDoneModal(receipt, "cash");
        } else if (
          paymentMethod === "card" &&
          Number(receipt.card_paid_halere || 0) > 0 &&
          state.settings.show_post_sale_card !== false
        ) {
          openCashDoneModal(receipt, "card");
        }
      }

      const changeNote =
        paymentMethod === "cash" && receipt.cash_change_halere > 0
          ? ` • Vrátit: ${fmtKcWhole(receipt.cash_change_halere)}`
          : "";
      const savedLine = `Doklad ${receipt.receipt_no} uložen${changeNote}`;
      const openPreview = () => {
        closeModal("modal-cash-done");
        openReceiptPreviewModal(receipt);
      };
      if (receipt.print_result?.status === "error") {
        showPrintErrorToast(savedLine, {
          duration: 7500,
          actionLabel: "Náhled účtenky",
          onAction: openPreview,
        });
      } else {
        playCashRegisterSound();
        showToast(savedLine, {
          duration: 6500,
          actionLabel: "Náhled účtenky",
          onAction: openPreview,
        });
      }
    } catch (err) {
      showToast(err.message, { error: true });
    } finally {
      state.isSubmittingSale = false;
      state.pendingSalePromise = null;
      setPayButtonsDisabled(false);
    }
  })();

  state.pendingSalePromise = salePromise;
  await salePromise;
}

/* ==================== NÁHLED DOKLADU / STORNO / KOPIE ==================== */

function openReceiptPreviewModal(receipt) {
  $("#preview-title").textContent = `Doklad ${receipt.receipt_no}`;
  $("#preview-paper").textContent = receipt.preview_text || "";
  const eetBox = $("#preview-eet-box");
  if (eetBox) {
    const eet = receipt.eet;
    if (!eet || eet.status === "DISABLED") {
      eetBox.classList.add("hidden");
      eetBox.classList.remove("is-err");
      eetBox.innerHTML = "";
    } else {
      eetBox.classList.remove("hidden");
      eetBox.classList.toggle("is-err", eet.status === "ERROR");
      const envTag = eet.is_test || eet.env === "playground" ? " (Playground)" : "";
      if (eet.status === "SENT") {
        eetBox.innerHTML = `<strong>EET 2.0${envTag}:</strong> Odesláno • POK: <code>${escapeHtml(eet.pok || "-")}</code>`;
      } else if (eet.status === "PENDING") {
        const errPart = eet.last_error ? ` • Poslední pokus: ${escapeHtml(eet.last_error)}` : "";
        eetBox.innerHTML = `<strong>EET 2.0${envTag}:</strong> Čeká ve frontě (pokusů: ${eet.attempt_count || 0})${errPart}`;
      } else {
        eetBox.innerHTML = `<strong>EET 2.0${envTag}:</strong> Chyba – ${escapeHtml(eet.last_error || "Neznámá chyba")}`;
      }
    }
  }
  const actions = $("#preview-actions");
  actions.innerHTML = "";

  if (receipt.eet && (receipt.eet.status === "PENDING" || receipt.eet.status === "ERROR")) {
    const btnRetryEet = document.createElement("button");
    btnRetryEet.className = "pos-btn btn-secondary";
    btnRetryEet.textContent = "Odeslat do EET nyní";
    btnRetryEet.onclick = async () => {
      try {
        const res = await api(`/api/receipts/${receipt.id}/eet/retry`, { method: "POST" });
        if (res.eet_status) renderEetStatus(res.eet_status);
        openReceiptPreviewModal(res.receipt);
        if ($("#view-receipts").classList.contains("active")) loadReceipts();
        showToast(res.receipt?.eet?.status === "SENT" ? "Doklad odeslán do EET" : "Doklad zařazen k odeslání");
      } catch (err) {
        showToast(err.message, { error: true });
      }
    };
    actions.appendChild(btnRetryEet);
  }

  const btnCopy = document.createElement("button");
  btnCopy.className = "pos-btn btn-secondary";
  btnCopy.textContent = "Tisk kopie";
  btnCopy.onclick = async () => {
    try {
      const res = await api(`/api/receipts/${receipt.id}/reprint`, { method: "POST" });
      $("#preview-paper").textContent = res.preview_text;
      if (res.status === "error") {
        showPrintErrorToast();
      } else {
        showToast("Kopie připravena / vytištěna");
      }
    } catch (err) {
      showToast(err.message, { error: true });
    }
  };
  actions.appendChild(btnCopy);

  if (receipt.storno_of_id) {
    const btnOrig = document.createElement("button");
    btnOrig.className = "pos-btn btn-secondary";
    btnOrig.textContent = `Původní (${receipt.storno_of_no || ""})`;
    btnOrig.onclick = async () => {
      try {
        const orig = await api(`/api/receipts/${receipt.storno_of_id}`);
        openReceiptPreviewModal(orig);
      } catch (err) {
        showToast(err.message, { error: true });
      }
    };
    actions.appendChild(btnOrig);
  }

  if (receipt.storno_by_id) {
    const btnStornoLink = document.createElement("button");
    btnStornoLink.className = "pos-btn btn-secondary";
    btnStornoLink.textContent = `Storno (${receipt.storno_by_no || ""})`;
    btnStornoLink.onclick = async () => {
      try {
        const st = await api(`/api/receipts/${receipt.storno_by_id}`);
        openReceiptPreviewModal(st);
      } catch (err) {
        showToast(err.message, { error: true });
      }
    };
    actions.appendChild(btnStornoLink);
  }

  if (receipt.doc_type === "SALE" && !receipt.is_stornoed) {
    const btnStorno = document.createElement("button");
    btnStorno.className = "pos-btn btn-danger";
    btnStorno.textContent = "Stornovat doklad";
    btnStorno.onclick = () => {
      closeModal("modal-preview");
      openStornoModal(receipt);
    };
    actions.appendChild(btnStorno);
  }

  const btnClose = document.createElement("button");
  btnClose.className = "pos-btn btn-primary";
  btnClose.textContent = "Zavřít";
  btnClose.onclick = () => closeModal("modal-preview");
  actions.appendChild(btnClose);

  $("#modal-preview").classList.remove("hidden");
}

function openStornoModal(receipt) {
  state.stornoReceiptId = receipt.id;
  $("#storno-desc").textContent = `Vystaví záporný storno doklad k ${receipt.receipt_no} na částku -${fmtKcWhole(
    receipt.total_halere
  )}. Původní doklad zůstane nezměněný v historii.`;
  const warnEl = $("#storno-date-warn");
  if (warnEl) {
    if (receipt.business_date && state.today && receipt.business_date !== state.today) {
      warnEl.textContent = `Pozor: Stornujete doklad z jiného dne (${receipt.business_date}). Storno se zaúčtuje do dnešního dne (${state.today}) s vazbou na původní doklad a původní uzávěrka zůstane zachována.`;
      warnEl.classList.remove("hidden");
    } else {
      warnEl.classList.add("hidden");
    }
  }
  const hasCash = Math.abs(Number(receipt.cash_paid_halere || 0)) > 0;
  const pSub = $("#storno-print-sub");
  const npSub = $("#storno-noprint-sub");
  if (pSub) pSub.textContent = hasCash ? "doklad + šuplík" : "vytiskne storno";
  if (npSub) npSub.textContent = hasCash ? "jen šuplík" : "uloží bez papíru";
  $("#storno-reason").value = "";
  $("#modal-storno").classList.remove("hidden");
}

async function confirmStorno(printReceipt = true) {
  if (state.isSubmittingStorno) return;
  const id = state.stornoReceiptId;
  const reason = $("#storno-reason").value.trim();
  let pin = state.unlockedPin;

  if (state.settings.pin_protect_storno) {
    closeModal("modal-storno");
    pin = await askPin("PIN pro storno dokladu");
    if (!pin) return;
  } else {
    closeModal("modal-storno");
  }

  state.isSubmittingStorno = true;
  try {
    const storno = await api(`/api/receipts/${id}/storno`, {
      method: "POST",
      headers: pin ? { "X-POS-PIN": pin } : {},
      body: JSON.stringify({ reason, print_receipt: printReceipt }),
    });
    if (storno.print_result?.status === "error") {
      showPrintErrorToast(`Vystaveno storno ${storno.receipt_no}`, {
        actionLabel: "Náhled storna",
        onAction: () => openReceiptPreviewModal(storno),
      });
    } else {
      showToast(`Vystaveno storno ${storno.receipt_no}`, {
        actionLabel: "Náhled storna",
        onAction: () => openReceiptPreviewModal(storno),
      });
    }
    setTimeout(() => refreshEetStatus(), 900);
    if ($("#view-receipts").classList.contains("active")) {
      loadReceipts();
    }
  } catch (err) {
    showToast(err.message, { error: true });
  } finally {
    state.isSubmittingStorno = false;
  }
}

/* ==================== DOKLADY ==================== */

function setReceiptsRange(range) {
  $$("#view-receipts .btn-chip").forEach((b) => b.classList.toggle("active", b.dataset.range === range));
  const now = new Date();
  const fmtDate = (d) =>
    `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;

  if (range === "today") {
    const t = fmtDate(now);
    $("#rec-date-from").value = t;
    $("#rec-date-to").value = t;
  } else if (range === "yesterday") {
    const y = new Date(now);
    y.setDate(y.getDate() - 1);
    const ys = fmtDate(y);
    $("#rec-date-from").value = ys;
    $("#rec-date-to").value = ys;
  } else if (range === "month") {
    const first = new Date(now.getFullYear(), now.getMonth(), 1);
    $("#rec-date-from").value = fmtDate(first);
    $("#rec-date-to").value = fmtDate(now);
  }
  loadReceipts();
}

function formatPaymentShort(r) {
  const v = Number(r.voucher_redeemed_halere || 0);
  const c = Number(r.cash_paid_halere || 0);
  const k = Number(r.card_paid_halere || 0);
  if (v !== 0) {
    if (c === 0 && k === 0) return "Poukaz";
    if (c !== 0) return "Poukaz + Hot.";
    return "Poukaz + Karta";
  }
  return r.payment_method === "cash" ? "Hotově" : "Karta";
}

async function loadReceipts() {
  const df = $("#rec-date-from").value;
  const dt = $("#rec-date-to").value;
  const q = $("#rec-search").value.trim();
  const params = new URLSearchParams();
  if (df) params.set("date_from", df);
  if (dt) params.set("date_to", dt);
  if (q) params.set("search", q);

  const data = await api(`/api/receipts?${params.toString()}`);
  const s = data.summary;
  const vSold = Number(s.voucher_sold_halere || 0);
  const vRed = Number(s.voucher_redeemed_halere || 0);
  const goodsH = Number(s.goods_total_halere ?? s.total_halere ?? 0);
  const voucherKpi =
    vSold !== 0 || vRed !== 0
      ? `<div class="kpi-card"><span>Poukazy (prod. / uplat.)</span><strong>${fmtKcWhole(vSold)} / ${fmtKcWhole(vRed)}</strong></div>`
      : "";
  $("#rec-summary-strip").innerHTML = `
    <div class="kpi-card"><span>Tržba zboží (DPH)</span><strong>${fmtKcWhole(goodsH)}</strong></div>
    <div class="kpi-card"><span>Hotovost</span><strong>${fmtKcWhole(s.cash_halere)}</strong></div>
    <div class="kpi-card"><span>Karta</span><strong>${fmtKcWhole(s.card_halere)}</strong></div>
    ${voucherKpi}
    <div class="kpi-card"><span>Prodejů / Storen</span><strong>${s.sale_count} / ${s.storno_count}</strong></div>
  `;

  const tbody = $("#receipts-tbody");
  if (!data.receipts.length) {
    tbody.innerHTML = `<tr><td colspan="8" style="text-align:center;color:var(--muted);padding:24px;">Žádné doklady za zvolené období</td></tr>`;
    return;
  }
  tbody.innerHTML = "";
  for (const r of data.receipts) {
    const tr = document.createElement("tr");
    let statusBadge = `<span class="badge badge-ok">Platný</span>`;
    if (r.doc_type === "STORNO") {
      statusBadge = `<span class="badge badge-storno">Storno (${escapeHtml(r.storno_of_no || "")})</span>`;
    } else if (r.is_stornoed) {
      statusBadge = `<span class="badge badge-muted">Stornováno</span>`;
    }
    let eetBadge = `<span class="badge badge-muted">–</span>`;
    if (r.eet_status === "SENT") {
      eetBadge = `<span class="badge badge-ok" title="POK: ${escapeHtml(r.eet_pok || "")}">${r.eet_is_test ? "PG OK" : "EET OK"}</span>`;
    } else if (r.eet_status === "PENDING") {
      eetBadge = `<span class="badge badge-warn" title="${escapeHtml(r.eet_error || "Ve frontě")}">Fronta</span>`;
    } else if (r.eet_status === "ERROR") {
      eetBadge = `<span class="badge badge-err" title="${escapeHtml(r.eet_error || "Chyba")}">Chyba</span>`;
    }
    tr.innerHTML = `
      <td><strong>${escapeHtml(r.receipt_no)}</strong></td>
      <td>${fmtTime(r.created_at_local)}</td>
      <td>${r.doc_type === "SALE" ? "Prodej" : "Storno"}</td>
      <td>${formatPaymentShort(r)}</td>
      <td>${escapeHtml(r.items_preview || "-")}</td>
      <td class="num">${fmtKcWhole(r.total_halere)}</td>
      <td>${statusBadge}</td>
      <td>${eetBadge}</td>
    `;
    tr.onclick = async () => {
      const detail = await api(`/api/receipts/${r.id}`);
      openReceiptPreviewModal(detail);
    };
    tbody.appendChild(tr);
  }
}

/* ==================== UZÁVĚRKY ==================== */

function reportsPinHeaders() {
  return state.unlockedReportsPin ? { "X-POS-PIN": state.unlockedReportsPin } : {};
}

function setReportsLockedUI(locked) {
  const lockedEl = $("#reports-locked");
  const contentEl = $("#reports-content");
  if (lockedEl) lockedEl.classList.toggle("hidden", !locked);
  if (contentEl) contentEl.classList.toggle("hidden", locked);
}

async function openReportsView() {
  if (state.settings.pin_protect_zreport && !state.unlockedReportsPin) {
    setReportsLockedUI(true);
    const pin = await askPin("PIN pro vstup do Uzávěrek");
    if (!pin) return;
    state.unlockedReportsPin = pin;
  }
  await loadReports();
}

async function loadReports() {
  if (state.settings.pin_protect_zreport && !state.unlockedReportsPin) {
    setReportsLockedUI(true);
    return;
  }
  const params = new URLSearchParams({ mode: state.reportMode });
  if (state.reportMode === "custom") {
    if ($("#rep-date-from").value) params.set("date_from", $("#rep-date-from").value);
    if ($("#rep-date-to").value) params.set("date_to", $("#rep-date-to").value);
  }

  let summary;
  let zList;
  try {
    [summary, zList] = await Promise.all([
      api(`/api/reports/summary?${params.toString()}`, { headers: reportsPinHeaders() }),
      api("/api/reports/z", { headers: reportsPinHeaders() }),
    ]);
  } catch (err) {
    if (state.settings.pin_protect_zreport) {
      state.unlockedReportsPin = null;
      setReportsLockedUI(true);
    }
    showToast(err.message, { error: true });
    return;
  }
  setReportsLockedUI(false);

  const vSoldRep = Number(summary.voucher_sold_halere || 0);
  const vRedRep = Number(summary.voucher_redeemed_halere || 0);
  const goodsRep = Number(summary.goods_total_halere ?? summary.total_halere ?? 0);
  const voucherRepKpi =
    vSoldRep !== 0 || vRedRep !== 0
      ? `<div class="kpi-card"><span>Poukazy (prod. / uplat.)</span><strong>${fmtKcWhole(vSoldRep)} / ${fmtKcWhole(vRedRep)}</strong></div>`
      : "";
  $("#rep-kpi-grid").innerHTML = `
    <div class="kpi-card"><span>Tržba zboží (${escapeHtml(summary.period_label)})</span><strong>${fmtKcWhole(goodsRep)}</strong></div>
    <div class="kpi-card"><span>Hotovost</span><strong>${fmtKcWhole(summary.cash_halere)}</strong></div>
    <div class="kpi-card"><span>Platební karta</span><strong>${fmtKcWhole(summary.card_halere)}</strong></div>
    ${voucherRepKpi}
    <div class="kpi-card"><span>Prodeje / Storna</span><strong>${summary.sale_count} / ${summary.storno_count}</strong></div>
  `;

  const vatBody = $("#rep-vat-tbody");
  vatBody.innerHTML = summary.vat_summary.length
    ? summary.vat_summary
        .map(
          (v) => `
          <tr>
            <td><strong>${v.vat_rate} %</strong></td>
            <td class="num">${fmtKcDec(v.net_halere)}</td>
            <td class="num">${fmtKcDec(v.vat_halere)}</td>
            <td class="num">${fmtKcDec(v.gross_halere)}</td>
          </tr>`
        )
        .join("")
    : `<tr><td colspan="4" style="text-align:center;color:var(--muted);">Zatím bez zdanitelných tržeb</td></tr>`;

  const catBody = $("#rep-cat-tbody");
  catBody.innerHTML = summary.category_summary.length
    ? summary.category_summary
        .map(
          (c) => `
          <tr>
            <td>${escapeHtml(c.category_name)}</td>
            <td>${Number(c.category_id) === VOUCHER_CATEGORY_ID ? "Mimo DPH" : `${c.vat_rate} %`}</td>
            <td class="num">${c.quantity}</td>
            <td class="num">${fmtKcWhole(c.total_halere)}</td>
          </tr>`
        )
        .join("")
    : `<tr><td colspan="4" style="text-align:center;color:var(--muted);">Zatím bez položek</td></tr>`;

  state.zReportsCache = zList.z_reports || [];
  renderZReportsTable();
}

function renderZReportsTable() {
  const zBody = $("#z-reports-tbody");
  zBody.innerHTML = "";
  const filtered = state.zReportsCache.filter((z) => {
    const kind = z.report_kind || "DAILY";
    if (state.zKindFilter === "ALL") return true;
    return kind === state.zKindFilter;
  });

  if (!filtered.length) {
    zBody.innerHTML = `<tr><td colspan="4" style="text-align:center;color:var(--muted);">Žádná Z-uzávěrka v této kategorii</td></tr>`;
  } else {
    for (const z of filtered) {
      const tr = document.createElement("tr");
      const isMonthly = z.report_kind === "MONTHLY";
      const kindBadge = isMonthly
        ? `<span class="badge badge-ok">Měsíční</span>`
        : `<span class="badge badge-muted">Denní</span>`;
      const periodText = z.period_key || fmtTime(z.created_at_local);
      tr.innerHTML = `
        <td><strong>${escapeHtml(z.report_no)}</strong></td>
        <td>${kindBadge} <span style="margin-left:4px;">${escapeHtml(periodText)}</span></td>
        <td class="num">${fmtKcWhole(z.total_halere)}</td>
        <td class="z-act-col"><button type="button" class="pos-btn btn-z-email" title="Odeslat uzávěrku e-mailem">✉ Odeslat</button></td>
      `;
      const emailBtn = tr.querySelector(".btn-z-email");
      if (emailBtn) {
        emailBtn.onclick = (ev) => {
          ev.stopPropagation();
          openZEmailModal(z);
        };
      }
      tr.onclick = async () => {
        try {
          const detail = await api(`/api/reports/z/${z.id}`, { headers: reportsPinHeaders() });
          const title = isMonthly ? `Měsíční Z-uzávěrka ${detail.report_no}` : `Denní Z-uzávěrka ${detail.report_no}`;
          openSimplePreviewModal(
            title,
            detail.preview_text,
            async () => {
              const rep = await api(`/api/reports/z/${z.id}/reprint`, {
                method: "POST",
                headers: reportsPinHeaders(),
              });
              $("#preview-paper").textContent = rep.preview_text;
              if (rep.status === "error") {
                showPrintErrorToast();
              } else {
                showToast("Kopie Z-uzávěrky vytištěna / připravena");
              }
            },
            () => openZEmailModal(z)
          );
        } catch (err) {
          showToast(err.message, { error: true });
        }
      };
      zBody.appendChild(tr);
    }
  }
}

function openZEmailModal(z) {
  state.emailZReport = z;
  const isMonthly = z.report_kind === "MONTHLY";
  const kindLabel = isMonthly ? "Měsíční Z-uzávěrka" : "Denní Z-uzávěrka";
  const periodText = z.period_key ? ` (${z.period_key})` : "";
  $("#z-email-desc").textContent = `${kindLabel} ${z.report_no}${periodText} bude odeslána e-mailem.`;
  const input = $("#z-email-input");
  input.value = (state.settings?.report_email_2 || "").trim();
  const btn = $("#btn-z-email-confirm");
  btn.disabled = false;
  btn.textContent = "Odeslat e-mail";
  $("#modal-z-email").classList.remove("hidden");
  setTimeout(() => {
    input.focus();
    input.select();
  }, 40);
}

async function confirmZEmail() {
  if (state.isSendingZEmail || !state.emailZReport) return;
  const input = $("#z-email-input");
  const recipient = input.value.trim();
  if (!recipient || !recipient.includes("@")) {
    showToast("Zadejte platnou e-mailovou adresu.", { error: true });
    input.focus();
    return;
  }

  const z = state.emailZReport;
  const btn = $("#btn-z-email-confirm");
  state.isSendingZEmail = true;
  btn.disabled = true;
  btn.textContent = "Odesílám…";
  try {
    const res = await api(`/api/reports/z/${z.id}/email`, {
      method: "POST",
      headers: reportsPinHeaders(),
      body: JSON.stringify({ recipient }),
    });
    closeModal("modal-z-email");
    if (res.queued) {
      showToast("Internet/SMTP nedostupné – uzávěrka uložena do fronty a odešle se automaticky.", { duration: 6000 });
      refreshEetStatus();
    } else {
      showToast(`Odesláno na: ${res.recipients.join(", ")}`);
    }
  } catch (err) {
    showToast(err.message, { error: true });
    btn.disabled = false;
    btn.textContent = "Odeslat e-mail";
  } finally {
    state.isSendingZEmail = false;
  }
}

function openSimplePreviewModal(title, text, onReprint = null, onEmail = null, reprintLabel = "Tisk kopie") {
  $("#preview-title").textContent = title;
  $("#preview-paper").textContent = text;
  const eetBox = $("#preview-eet-box");
  if (eetBox) {
    eetBox.classList.add("hidden");
    eetBox.innerHTML = "";
  }
  const actions = $("#preview-actions");
  actions.innerHTML = "";
  if (onEmail) {
    const be = document.createElement("button");
    be.className = "pos-btn btn-secondary";
    be.textContent = "Poslat e-mailem";
    be.onclick = onEmail;
    actions.appendChild(be);
  }
  if (onReprint) {
    const b = document.createElement("button");
    b.className = "pos-btn btn-secondary";
    b.textContent = reprintLabel;
    b.onclick = onReprint;
    actions.appendChild(b);
  }
  const close = document.createElement("button");
  close.className = "pos-btn btn-primary";
  close.textContent = "Zavřít";
  close.onclick = () => closeModal("modal-preview");
  actions.appendChild(close);
  $("#modal-preview").classList.remove("hidden");
}

/* ==================== NASTAVENÍ ==================== */

function isSettingsViewOpen() {
  const view = $("#view-settings");
  const content = $("#settings-content");
  return !!(view && view.classList.contains("active") && content && !content.classList.contains("hidden"));
}

function collectSettingsPayload() {
  const categories = $$("#settings-categories .cat-edit-row").map((row) => ({
    id: parseInt(row.dataset.catId, 10),
    name: row.querySelector(".cat-name").value.trim(),
    vat_rate: parseInt(row.querySelector(".cat-vat").value, 10),
    color: row.querySelector(".cat-color").value,
  }));

  return {
    shop_name: $("#set-shop-name").value.trim(),
    shop_owner: $("#set-shop-owner").value.trim(),
    shop_premise: $("#set-shop-premise").value.trim(),
    shop_address: $("#set-shop-address").value.trim(),
    shop_phone: $("#set-shop-phone").value.trim(),
    shop_ico: $("#set-shop-ico").value.trim(),
    shop_dic: $("#set-shop-dic").value.trim(),
    receipt_footer: $("#set-receipt-footer").value.trim(),
    printer_mode: $("#set-printer-mode").value,
    printer_device: $("#set-printer-device").value.trim(),
    printer_codepage: $("#set-printer-codepage").value.trim(),
    printer_width: parseInt($("#set-printer-width").value || "42", 10),
    screensaver_minutes: parseInt($("#set-screensaver-min").value || "0", 10),
    battery_warn_percent: parseInt($("#set-battery-warn-pct").value || "0", 10),
    show_post_sale_cash: $("#set-show-post-sale-cash").checked,
    show_post_sale_card: $("#set-show-post-sale-card").checked,
    post_sale_card_seconds: Math.min(120, Math.max(3, parseInt($("#set-post-sale-card-sec").value || "20", 10) || 20)),
    pin_protect_app: $("#set-pin-app").checked,
    pin_protect_settings: $("#set-pin-settings").checked,
    pin_protect_storno: $("#set-pin-storno").checked,
    pin_protect_zreport: $("#set-pin-reports").checked,
    report_email_1: $("#set-email-1").value.trim(),
    report_email_2: $("#set-email-2").value.trim(),
    stats_email_enabled: $("#set-stats-email-enabled").checked,
    smtp_host: $("#set-smtp-host").value.trim(),
    smtp_port: parseInt($("#set-smtp-port").value || "465", 10),
    smtp_user: $("#set-smtp-user").value.trim(),
    smtp_password: $("#set-smtp-pass").value,
    eet_enabled: $("#set-eet-enabled").checked,
    eet_auto_renew: $("#set-eet-auto-renew").checked,
    eet_env: $("#set-eet-env").value,
    eet_eic: $("#set-eet-eic").value.trim(),
    eet_id_jednotky: $("#set-eet-id-jednotky").value.trim(),
    eet_id_pokl: $("#set-eet-id-pokl").value.trim(),
    eet_renew_days_before: parseInt($("#set-eet-renew-days").value || "21", 10),
    eet_cert_password: $("#set-eet-cert-pass").value,
    orders_beta_enabled: $("#set-orders-beta-enabled").checked,
    orders_cloud_url: $("#set-orders-cloud-url").value.trim(),
    orders_api_token: $("#set-orders-api-token").value,
    wisp_ap_1_ssid: $("#set-wisp-1-ssid").value.trim(),
    wisp_ap_1_psk: $("#set-wisp-1-psk").value,
    wisp_ap_2_ssid: $("#set-wisp-2-ssid").value.trim(),
    wisp_ap_2_psk: $("#set-wisp-2-psk").value,
    wisp_ap_3_ssid: $("#set-wisp-3-ssid").value.trim(),
    wisp_ap_3_psk: $("#set-wisp-3-psk").value,
    wisp_ap_4_ssid: $("#set-wisp-4-ssid").value.trim(),
    wisp_ap_4_psk: $("#set-wisp-4-psk").value,
    camera_enabled: $("#set-camera-enabled").checked,
    camera_host: $("#set-camera-host").value.trim(),
    camera_user: $("#set-camera-user").value.trim() || "admin",
    camera_password: $("#set-camera-password").value,
    camera_pre_roll_s: parseInt($("#set-camera-pre-roll").value || "5", 10),
    camera_post_roll_s: parseInt($("#set-camera-post-roll").value || "8", 10),
    camera_retention_days: parseInt($("#set-camera-retention-days").value || "14", 10),
    camera_max_gb: parseInt($("#set-camera-max-gb").value || "20", 10),
    categories,
  };
}

function hasUnsavedSettings() {
  if (!isSettingsViewOpen() || state.settingsSnapshot === null) return false;
  return JSON.stringify(collectSettingsPayload()) !== state.settingsSnapshot;
}

function updateSettingsDirtyUI() {
  const dirty = hasUnsavedSettings();
  const bar = $("#settings-save-bar");
  const badge = $("#settings-dirty-badge");
  if (bar) bar.classList.toggle("is-dirty", dirty);
  if (badge) badge.classList.toggle("hidden", !dirty);
}

function markSettingsClean() {
  state.settingsSnapshot = JSON.stringify(collectSettingsPayload());
  updateSettingsDirtyUI();
}

function askUnsavedSettings() {
  return new Promise((resolve) => {
    state.unsavedSettingsResolver = resolve;
    $("#modal-unsaved-settings").classList.remove("hidden");
  });
}

async function openSettingsView() {
  if (state.settings.pin_protect_settings && !state.unlockedPin) {
    state.settingsSnapshot = null;
    updateSettingsDirtyUI();
    $("#settings-locked").classList.remove("hidden");
    $("#settings-content").classList.add("hidden");
    const pin = await askPin("PIN pro vstup do Nastavení");
    if (!pin) return;
    state.unlockedPin = pin;
  }
  await loadSettingsForm();
}

async function loadSettingsForm() {
  try {
    const data = await api("/api/settings", {
      headers: state.unlockedPin ? { "X-POS-PIN": state.unlockedPin } : {},
    });
    $("#settings-locked").classList.add("hidden");
    $("#settings-content").classList.remove("hidden");

    const s = data.settings;
    $("#set-shop-name").value = s.shop_name || "";
    $("#set-shop-owner").value = s.shop_owner || "";
    $("#set-shop-premise").value = s.shop_premise || "";
    $("#set-shop-address").value = s.shop_address || "";
    $("#set-shop-phone").value = s.shop_phone || "";
    $("#set-shop-ico").value = s.shop_ico || "";
    $("#set-shop-dic").value = s.shop_dic || "";
    $("#set-receipt-footer").value = s.receipt_footer || "";
    $("#set-printer-mode").value = s.printer_mode || "mock";
    $("#set-printer-device").value = s.printer_device || "/dev/epson-tm-t88v";
    $("#set-printer-codepage").value = s.printer_codepage || "cp852";
    const pwSel = $("#set-printer-width");
    const pwVal = String(s.printer_width || 42);
    pwSel.value = [...pwSel.options].some((o) => o.value === pwVal) ? pwVal : "42";
    $("#set-screensaver-min").value = String(s.screensaver_minutes ?? 5);
    $("#set-battery-warn-pct").value = String(s.battery_warn_percent ?? 50);
    $("#set-show-post-sale-cash").checked = s.show_post_sale_cash !== false;
    $("#set-show-post-sale-card").checked = s.show_post_sale_card !== false;
    $("#set-post-sale-card-sec").value = String(s.post_sale_card_seconds ?? 20);
    refreshBatteryStatus();
    updateBatteryHint();
    $("#set-pin-app").checked = !!s.pin_protect_app;
    $("#set-pin-settings").checked = !!s.pin_protect_settings;
    $("#set-pin-storno").checked = !!s.pin_protect_storno;
    $("#set-pin-reports").checked = !!s.pin_protect_zreport;

    $("#set-email-1").value = s.report_email_1 || "";
    $("#set-email-2").value = s.report_email_2 || "";
    $("#set-stats-email-enabled").checked = s.stats_email_enabled !== false;
    $("#set-smtp-host").value = s.smtp_host || "";
    $("#set-smtp-port").value = s.smtp_port || 465;
    $("#set-smtp-user").value = s.smtp_user || "";
    $("#set-smtp-pass").value = "";
    $("#smtp-pass-hint").textContent = s.smtp_password_set ? "SMTP heslo je uložené" : "SMTP heslo zatím není nastaveno";

    $("#set-eet-enabled").checked = !!s.eet_enabled;
    $("#set-eet-auto-renew").checked = s.eet_auto_renew !== false;
    $("#set-eet-env").value = s.eet_env || "playground";
    $("#set-eet-eic").value = s.eet_eic || "";
    $("#set-eet-id-jednotky").value = s.eet_id_jednotky || "11";
    $("#set-eet-id-pokl").value = s.eet_id_pokl || "POKLADNA-1";
    $("#set-eet-renew-days").value = s.eet_renew_days_before || 21;
    $("#set-eet-cert-pass").value = "";
    if (data.eet_status) renderEetStatus(data.eet_status);

    $("#set-orders-beta-enabled").checked = s.orders_beta_enabled !== false;
    $("#set-orders-cloud-url").value = s.orders_cloud_url || "";
    $("#set-orders-api-token").value = "";
    const tokHint = $("#orders-token-hint");
    if (tokHint) {
      tokHint.textContent = s.orders_api_token_set
        ? "API token je uložený"
        : "API token zatím není nastaven (po nasazení Cloudflare Workeru vložte URL i token)";
    }

    for (let i = 1; i <= 4; i++) {
      const ssidEl = $(`#set-wisp-${i}-ssid`);
      const pskEl = $(`#set-wisp-${i}-psk`);
      if (ssidEl) ssidEl.value = s[`wisp_ap_${i}_ssid`] || "";
      if (pskEl) {
        pskEl.value = "";
        pskEl.placeholder = s[`wisp_ap_${i}_psk_set`]
          ? "uloženo (prázdné = zachovat)"
          : "zadejte heslo Wi-Fi";
      }
    }
    const wispHint = $("#wisp-router-hint");
    if (wispHint) {
      wispHint.textContent = s.wisp_router_token_set
        ? "Synchronizace s routerem je aktivní (chráněno tokenem + IP routeru)."
        : "Token pro router zatím není nastaven.";
    }

    $("#set-camera-enabled").checked = s.camera_enabled === true;
    $("#set-camera-host").value = s.camera_host || "";
    $("#set-camera-user").value = s.camera_user || "admin";
    $("#set-camera-password").value = "";
    $("#set-camera-pre-roll").value = String(s.camera_pre_roll_s ?? 5);
    $("#set-camera-post-roll").value = String(s.camera_post_roll_s ?? 8);
    $("#set-camera-retention-days").value = String(s.camera_retention_days ?? 14);
    $("#set-camera-max-gb").value = String(s.camera_max_gb ?? 20);
    const camHint = $("#camera-pass-hint");
    if (camHint) {
      camHint.textContent = s.camera_password_set
        ? "Heslo kamery je uložené lokálně v DB pokladny (prázdné pole = zachovat)."
        : "Heslo kamery zatím není nastaveno.";
    }
    const camTestRes = $("#camera-test-result");
    if (camTestRes) camTestRes.textContent = "";

    const catWrap = $("#settings-categories");
    catWrap.innerHTML = "";
    for (const c of data.categories) {
      const row = document.createElement("div");
      row.className = "cat-edit-row";
      row.dataset.catId = c.id;
      row.innerHTML = `
        <input type="color" class="cat-color" value="${escapeHtml(c.color)}" />
        <input type="text" class="cat-name" value="${escapeHtml(c.name)}" />
        <select class="cat-vat">
          <option value="21" ${c.vat_rate === 21 ? "selected" : ""}>21 %</option>
          <option value="12" ${c.vat_rate === 12 ? "selected" : ""}>12 %</option>
          <option value="0" ${c.vat_rate === 0 ? "selected" : ""}>0 %</option>
        </select>
      `;
      catWrap.appendChild(row);
    }

    $("#db-wal-info").textContent = `SQLite režim: ${String(data.journal_mode || "").toUpperCase()}`;
    renderBackupList(data.backups || []);
    markSettingsClean();
  } catch (err) {
    state.unlockedPin = null;
    state.settingsSnapshot = null;
    updateSettingsDirtyUI();
    $("#settings-locked").classList.remove("hidden");
    $("#settings-content").classList.add("hidden");
    showToast(err.message, { error: true });
  }
}

function renderBackupList(backups) {
  const ul = $("#backup-list");
  if (!backups.length) {
    ul.innerHTML = `<li>Zatím žádná záloha</li>`;
    return;
  }
  ul.innerHTML = backups
    .slice(0, 8)
    .map(
      (b) =>
        `<li><span>${escapeHtml(b.filename)}</span><span>${Math.round(b.size_bytes / 1024)} KB</span></li>`
    )
    .join("");
}

async function saveSettings() {
  if (state.isSavingSettings) return false;
  state.isSavingSettings = true;
  const saveBtn = $("#btn-save-settings");
  if (saveBtn) saveBtn.disabled = true;

  const payload = collectSettingsPayload();

  try {
    await api("/api/settings", {
      method: "PUT",
      headers: state.unlockedPin ? { "X-POS-PIN": state.unlockedPin } : {},
      body: JSON.stringify(payload),
    });
    if (payload.pin_protect_app) {
      sessionStorage.setItem("pokladna_session_unlocked", "1");
    }
    await bootstrap();
    for (const id of ["#set-smtp-pass", "#set-eet-cert-pass", "#set-orders-api-token", "#set-camera-password"]) {
      const el = $(id);
      if (el) el.value = "";
    }
    if (payload.camera_password) {
      const camHint = $("#camera-pass-hint");
      if (camHint) camHint.textContent = "Heslo kamery je uložené lokálně v DB pokladny (prázdné pole = zachovat).";
    }
    if (payload.smtp_password) {
      const hint = $("#smtp-pass-hint");
      if (hint) hint.textContent = "SMTP heslo je uložené";
    }
    if (payload.orders_api_token) {
      const tokHint = $("#orders-token-hint");
      if (tokHint) tokHint.textContent = "API token je uložený";
    }
    for (let i = 1; i <= 4; i++) {
      const pskEl = $(`#set-wisp-${i}-psk`);
      if (pskEl) {
        if (payload[`wisp_ap_${i}_psk`]) {
          pskEl.placeholder = "uloženo (prázdné = zachovat)";
        }
        pskEl.value = "";
      }
    }
    markSettingsClean();
    showToast("Nastavení uloženo");
    return true;
  } catch (err) {
    showToast(err.message, { error: true });
    return false;
  } finally {
    state.isSavingSettings = false;
    if (saveBtn) saveBtn.disabled = false;
  }
}

/* ==================== NAVIGACE & EVENTY ==================== */

async function switchView(viewName, opts = {}) {
  const alreadyInSettings = !!$("#view-settings")?.classList.contains("active");
  if (viewName === "settings" && alreadyInSettings && hasUnsavedSettings()) {
    return;
  }
  if (!opts.force && viewName !== "settings" && hasUnsavedSettings()) {
    if (state.unsavedSettingsResolver) return;
    const choice = await askUnsavedSettings();
    if (choice === "stay") return;
    if (choice === "save") {
      const ok = await saveSettings();
      if (!ok) return;
    }
  }

  $$(".nav-tab").forEach((b) => b.classList.toggle("active", b.dataset.view === viewName));
  $$(".view").forEach((v) => v.classList.toggle("active", v.id === `view-${viewName}`));
  if (viewName !== "settings") {
    state.unlockedPin = null;
    state.settingsSnapshot = null;
    updateSettingsDirtyUI();
  }
  if (viewName !== "reports") {
    state.unlockedReportsPin = null;
  }
  if (state.pendingSalePromise && (viewName === "receipts" || viewName === "reports")) {
    await state.pendingSalePromise;
  }
  if (viewName !== "camera") {
    stopCameraViewActivity();
  }
  if (viewName === "orders") refreshOrders({ fromPoll: false });
  if (viewName === "receipts") loadReceipts();
  if (viewName === "reports") openReportsView();
  if (viewName === "camera") loadCameraView();
  if (viewName === "settings") openSettingsView();
}

function wireEvents() {
  $$(".nav-tab").forEach((b) => (b.onclick = () => switchView(b.dataset.view)));

  // Numpad + tlačítko prodeje poukazu
  $$(".num-btn[data-key]").forEach((b) => (b.onclick = () => handleCalcKey(b.dataset.key)));
  const btnAddVoucher = $("#btn-add-voucher");
  if (btnAddVoucher) btnAddVoucher.onclick = () => addVoucherToCart();

  // Košík item akce (klepnutí na × smaže, klepnutí na řádek upraví název/poznámku)
  $("#cart-items").addEventListener("click", (e) => {
    const delBtn = e.target.closest(".item-act-btn");
    if (delBtn) {
      const idx = parseInt(delBtn.dataset.idx, 10);
      if (delBtn.dataset.act === "del") {
        state.cart.splice(idx, 1);
        if (state.cart.length === 0) state.cartRequestId = null;
        renderCart();
      }
      return;
    }
    const row = e.target.closest(".cart-item");
    if (!row) return;
    const idx = parseInt(row.dataset.idx, 10);
    const item = state.cart[idx];
    if (!item) return;
    state.editItemIdx = idx;
    $("#edit-item-meta").textContent = `Kategorie: ${item.category_name} (DPH ${item.vat_rate} %) • ${item.quantity} × ${item.unit_price_kc.toLocaleString("cs-CZ")} Kč`;
    $("#edit-item-name").value = (item.custom_name || "").trim() || item.category_name;
    $("#modal-edit-item").classList.remove("hidden");
    setTimeout(() => {
      const inp = $("#edit-item-name");
      inp.focus();
      inp.select();
    }, 60);
  });

  $("#btn-edit-item-reset").onclick = () => {
    const item = state.cart[state.editItemIdx];
    if (!item) return;
    item.custom_name = "";
    closeModal("modal-edit-item");
    renderCart();
  };

  $("#btn-edit-item-save").onclick = () => {
    const item = state.cart[state.editItemIdx];
    if (!item) return;
    const val = $("#edit-item-name").value.trim();
    item.custom_name = val && val !== item.category_name ? val : "";
    closeModal("modal-edit-item");
    renderCart();
  };

  $("#edit-item-name").addEventListener("keydown", (e) => {
    if (e.key === "Enter") $("#btn-edit-item-save").click();
  });

  $("#btn-clear-cart").onclick = () => {
    state.cart = [];
    state.voucherRedeemedKc = 0;
    state.cartRequestId = null;
    renderCart();
  };

  // Platba hotově
  $("#btn-pay-cash").onclick = () => {
    toggleMobileCartDrawer(false);
    openCashModal();
  };
  $("#btn-mob-pay-cash").onclick = () => {
    toggleMobileCartDrawer(false);
    openCashModal();
  };
  const triggerCashConfirm = (withPrint) => {
    const { dueKc } = computeCartPreview();
    submitSale("cash", dueKc === 0 ? null : dueKc, withPrint);
  };
  $("#btn-cash-confirm-print").onclick = () => triggerCashConfirm(true);
  $("#btn-cash-confirm-noprint").onclick = () => triggerCashConfirm(false);

  // Uplatnění poukazu (otevíráno z modálu Hotově i Kartou – 2 kroky)
  $("#btn-cash-voucher").onclick = () => openVoucherModal("cash");
  $("#btn-card-voucher").onclick = () => openVoucherModal("card");
  $$(".voucher-nom-btn[data-vquick]").forEach((b) => {
    b.onclick = () => {
      playClickSound(680, 0.025);
      const val = parseInt(b.dataset.vquick, 10) || 0;
      applyVoucherAmount(val, true);
    };
  });
  $("#btn-voucher-manual-open").onclick = () => {
    playClickSound(640, 0.02);
    setVoucherStep("manual");
  };
  $("#btn-voucher-manual-back").onclick = () => {
    playClickSound(600, 0.02);
    setVoucherStep("quick");
  };
  $("#btn-voucher-manual-clear").onclick = () => {
    state.voucherModalInputStr = "";
    renderVoucherModal();
  };
  $("#btn-voucher-full").onclick = () => {
    const { goodsKc } = computeCartPreview();
    state.voucherModalInputStr = String(goodsKc);
    renderVoucherModal();
  };
  $("#btn-voucher-clear").onclick = () => {
    state.voucherModalInputStr = "";
    applyVoucherAmount(0, false);
  };
  $$(".cnum-btn[data-vkey]").forEach((b) => {
    b.onclick = () => {
      playClickSound(640, 0.02);
      const k = b.dataset.vkey;
      if (k === "BACK") {
        state.voucherModalInputStr = state.voucherModalInputStr.slice(0, -1);
      } else if (state.voucherModalInputStr.length < 7) {
        if (state.voucherModalInputStr === "" && k === "0") return;
        state.voucherModalInputStr += k;
      }
      renderVoucherModal();
    };
  });
  $("#btn-voucher-apply-confirm").onclick = confirmVoucherModal;

  // Platba kartou
  const openCardModal = () => {
    if (state.isSubmittingSale || state.cart.length === 0) return;
    toggleMobileCartDrawer(false);
    setPayButtonsDisabled(false);
    renderCardModal();
    $("#modal-card").classList.remove("hidden");
  };
  $("#btn-pay-card").onclick = openCardModal;
  $("#btn-mob-pay-card").onclick = openCardModal;

  // Mobilní šuplík účtenky + dvojklik na 🌸 záhlaví
  $("#btn-mobile-open-cart").onclick = () => toggleMobileCartDrawer(!state.mobileCartOpen);
  $("#btn-close-mobile-cart").onclick = () => toggleMobileCartDrawer(false);
  $("#mobile-cart-backdrop").onclick = () => toggleMobileCartDrawer(false);

  let lastBrandTap = 0;
  $("#brand-toggle").addEventListener("click", () => {
    const now = Date.now();
    if (now - lastBrandTap < 420) {
      lastBrandTap = 0;
      playClickSound(840, 0.04);
      cycleUiMode();
    } else {
      lastBrandTap = now;
    }
  });
  window.addEventListener("resize", applyUiMode);
  $("#btn-card-confirm-print").onclick = () => submitSale("card", null, true);
  $("#btn-card-confirm-noprint").onclick = () => submitSale("card", null, false);

  // Ruční zamknutí pokladny (při zapnutém PIN pro vstup)
  const lockBtn = $("#btn-lock-app");
  if (lockBtn) {
    lockBtn.onclick = async () => {
      sessionStorage.removeItem("pokladna_session_unlocked");
      state.unlockedPin = null;
      state.unlockedReportsPin = null;
      await switchView("pos", { force: true });
      await ensureAppSessionUnlocked();
    };
  }

  // Ruční šuplík
  $("#btn-manual-drawer").onclick = async () => {
    try {
      const res = await api("/api/drawer/open", { method: "POST" });
      if (res.status === "error") {
        showPrintErrorToast();
      } else {
        showToast(
          res.driver === "mock"
            ? "Šuplík (náhledový režim – impulz odeslán)"
            : "Pokladní zásuvka otevřena"
        );
      }
    } catch (err) {
      showToast(err.message, { error: true });
    }
  };

  // Storno potvrzení
  $("#btn-storno-confirm-print").onclick = () => confirmStorno(true);
  $("#btn-storno-confirm-noprint").onclick = () => confirmStorno(false);

  // Odeslání Z-uzávěrky e-mailem
  $("#btn-z-email-confirm").onclick = confirmZEmail;
  $("#z-email-input").addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      confirmZEmail();
    }
  });

  // Doklady filtry & CSV
  $$("#view-receipts .btn-chip").forEach((b) => (b.onclick = () => setReceiptsRange(b.dataset.range)));
  $("#btn-rec-filter").onclick = loadReceipts;
  $("#btn-rec-export-csv").onclick = () => {
    const params = new URLSearchParams();
    if ($("#rec-date-from").value) params.set("date_from", $("#rec-date-from").value);
    if ($("#rec-date-to").value) params.set("date_to", $("#rec-date-to").value);
    window.location.href = `/api/export/csv?${params.toString()}`;
  };

  // Uzávěrky
  $$("#view-reports .btn-chip").forEach((b) => {
    b.onclick = () => {
      state.reportMode = b.dataset.repMode;
      $$("#view-reports .btn-chip").forEach((x) => x.classList.toggle("active", x === b));
      const isCustom = state.reportMode === "custom";
      $("#rep-date-from").classList.toggle("hidden", !isCustom);
      $("#rep-date-to").classList.toggle("hidden", !isCustom);
      $("#btn-rep-apply").classList.toggle("hidden", !isCustom);
      if (isCustom && !$("#rep-date-from").value) {
        $("#rep-date-from").value = state.today;
        $("#rep-date-to").value = state.today;
      }
      loadReports();
    };
  });
  $("#btn-rep-apply").onclick = loadReports;

  $$(".z-kind-btn").forEach((b) => {
    b.onclick = () => {
      state.zKindFilter = b.dataset.zkind;
      $$(".z-kind-btn").forEach((x) => x.classList.toggle("active", x === b));
      renderZReportsTable();
    };
  });

  $("#btn-print-x").onclick = async () => {
    const params = new URLSearchParams({ mode: state.reportMode });
    if (state.reportMode === "custom") {
      if ($("#rep-date-from").value) params.set("date_from", $("#rep-date-from").value);
      if ($("#rep-date-to").value) params.set("date_to", $("#rep-date-to").value);
    }
    const qs = params.toString();
    let summary;
    try {
      summary = await api(`/api/reports/summary?${qs}`, { headers: reportsPinHeaders() });
    } catch (err) {
      showToast(err.message, { error: true });
      return;
    }
    const modalTitle =
      state.reportMode === "open_shift"
        ? "Průběžná X-uzávěrka"
        : `Přehled tržeb (${summary.period_label})`;
    openSimplePreviewModal(
      modalTitle,
      summary.preview_text,
      async () => {
        try {
          const res = await api(`/api/reports/x/print?${qs}`, {
            method: "POST",
            headers: reportsPinHeaders(),
          });
          if (res.status === "error") {
            showPrintErrorToast();
          } else {
            showToast("Přehled odeslán na tiskárnu");
          }
        } catch (err) {
          showToast(err.message, { error: true });
        }
      },
      null,
      "Vytisknout"
    );
  };

  $("#btn-export-rep-csv").onclick = () => {
    const params = new URLSearchParams();
    const now = new Date();
    const fmt = (d) =>
      `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
    if (state.reportMode === "today") {
      params.set("date_from", state.today);
      params.set("date_to", state.today);
    } else if (state.reportMode === "month") {
      params.set("date_from", fmt(new Date(now.getFullYear(), now.getMonth(), 1)));
      params.set("date_to", state.today);
    } else if (state.reportMode === "custom") {
      if ($("#rep-date-from").value) params.set("date_from", $("#rep-date-from").value);
      if ($("#rep-date-to").value) params.set("date_to", $("#rep-date-to").value);
    }
    window.location.href = `/api/export/csv?${params.toString()}`;
  };

  const btnCreateZ = $("#btn-create-z");
  if (btnCreateZ) {
    btnCreateZ.onclick = async () => {
      if (!confirm("Vytvořit denní Z-uzávěrku a uzavřít aktuální směnu?")) return;
      let pin = state.unlockedPin;
      if (state.settings.pin_protect_zreport) {
        pin = await askPin("PIN pro Z-uzávěrku");
        if (!pin) return;
      }
      try {
        const z = await api("/api/reports/z", {
          method: "POST",
          headers: pin ? { "X-POS-PIN": pin } : {},
        });
        if (z.print_result?.status === "error") {
          showPrintErrorToast(`Z-uzávěrka ${z.report_no} vytvořena`);
        } else {
          showToast(`Z-uzávěrka ${z.report_no} vytvořena`);
        }
        openSimplePreviewModal(`Denní Z-uzávěrka ${z.report_no}`, z.preview_text);
        loadReports();
      } catch (err) {
        showToast(err.message, { error: true });
      }
    };
  }

  // Uzávěrky + Nastavení unlock
  const btnUnlockReports = $("#btn-unlock-reports");
  if (btnUnlockReports) btnUnlockReports.onclick = openReportsView;
  $("#btn-unlock-settings").onclick = openSettingsView;
  $("#btn-save-settings").onclick = saveSettings;
  const settingsContent = $("#settings-content");
  if (settingsContent) {
    settingsContent.addEventListener("input", updateSettingsDirtyUI);
    settingsContent.addEventListener("change", updateSettingsDirtyUI);
  }
  const btnUnsavedSave = $("#btn-unsaved-save");
  if (btnUnsavedSave) {
    btnUnsavedSave.onclick = () => {
      const r = state.unsavedSettingsResolver;
      state.unsavedSettingsResolver = null;
      closeModal("modal-unsaved-settings");
      if (r) r("save");
    };
  }
  const btnUnsavedDiscard = $("#btn-unsaved-discard");
  if (btnUnsavedDiscard) {
    btnUnsavedDiscard.onclick = () => {
      const r = state.unsavedSettingsResolver;
      state.unsavedSettingsResolver = null;
      closeModal("modal-unsaved-settings");
      if (r) r("discard");
    };
  }
  window.addEventListener("beforeunload", (e) => {
    if (hasUnsavedSettings()) {
      e.preventDefault();
      e.returnValue = "";
    }
  });
  $("#btn-test-print").onclick = async () => {
    try {
      const res = await api("/api/printer/test", {
        method: "POST",
        headers: state.unlockedPin ? { "X-POS-PIN": state.unlockedPin } : {},
      });
      openSimplePreviewModal("Testovací tisk", res.preview_text);
      if (res.status === "error") {
        showPrintErrorToast();
      }
    } catch (err) {
      showToast(err.message, { error: true });
    }
  };
  $("#btn-test-drawer").onclick = () => $("#btn-manual-drawer").click();

  $("#btn-test-email").onclick = async () => {
    try {
      const res = await api("/api/email/test", {
        method: "POST",
        headers: state.unlockedPin ? { "X-POS-PIN": state.unlockedPin } : {},
      });
      showToast(`Testovací e-mail odeslán na: ${res.recipients.join(", ")}`);
    } catch (err) {
      showToast(err.message, { error: true });
    }
  };

  $("#btn-test-stats-email").onclick = async () => {
    const btn = $("#btn-test-stats-email");
    btn.disabled = true;
    try {
      const res = await api("/api/email/stats-preview", {
        method: "POST",
        headers: state.unlockedPin ? { "X-POS-PIN": state.unlockedPin } : {},
      });
      showToast(`Náhled statistiky (${res.period}) odeslán na: ${res.recipients.join(", ")}`);
    } catch (err) {
      showToast(err.message, { error: true });
    } finally {
      btn.disabled = false;
    }
  };

  $("#btn-change-pin").onclick = async () => {
    const cur = $("#pin-current").value.trim();
    const nw = $("#pin-new").value.trim();
    try {
      await api("/api/settings/pin", {
        method: "PUT",
        body: JSON.stringify({ current_pin: cur, new_pin: nw }),
      });
      state.unlockedPin = nw;
      $("#pin-current").value = "";
      $("#pin-new").value = "";
      showToast("PIN byl úspěšně změněn");
    } catch (err) {
      showToast(err.message, { error: true });
    }
  };

  $("#btn-backup-now").onclick = async () => {
    try {
      const res = await api("/api/backups/create", {
        method: "POST",
        headers: state.unlockedPin ? { "X-POS-PIN": state.unlockedPin } : {},
      });
      renderBackupList(res.backups || []);
      showToast(`Záloha vytvořena: ${res.backup.filename}`);
    } catch (err) {
      showToast(err.message, { error: true });
    }
  };

  // EET 2.0 akce v Nastavení
  $("#btn-eet-upload-cert").onclick = async () => {
    const fileInput = $("#eet-cert-file");
    const passInput = $("#eet-cert-upload-pass");
    const file = fileInput?.files?.[0];
    if (!file) {
      showToast("Vyberte prosím soubor .p12", { error: true });
      return;
    }
    const pwd = passInput.value;
    if (!pwd) {
      showToast("Zadejte prosím heslo k souboru .p12", { error: true });
      return;
    }
    const fd = new FormData();
    fd.append("file", file);
    fd.append("password", pwd);
    try {
      const resp = await fetch("/api/eet/cert/upload", {
        method: "POST",
        headers: state.unlockedPin ? { "X-POS-PIN": state.unlockedPin } : {},
        body: fd,
      });
      const data = await resp.json();
      if (!resp.ok) throw new Error(data.detail || `Chyba ${resp.status}`);
      fileInput.value = "";
      passInput.value = "";
      if (data.cert?.eic) $("#set-eet-eic").value = data.cert.eic;
      if (data.eet_status) renderEetStatus(data.eet_status);
      showToast(`Certifikát nahrán (EIČ ${data.cert?.eic || "?"}, platnost ${data.cert?.days_remaining} dnů)`);
    } catch (err) {
      showToast(err.message, { error: true });
    }
  };

  $("#btn-eet-verify").onclick = async () => {
    try {
      const res = await api("/api/eet/verify", {
        method: "POST",
        headers: state.unlockedPin ? { "X-POS-PIN": state.unlockedPin } : {},
      });
      if (res.response?.ok) {
        showToast(`EET ověření OK (${res.env}): ${res.response.error_message || "Spojení funkční"}`);
      } else {
        showToast(`EET ověření selhalo: ${res.response?.error_message || "Neznámá chyba"}`, { error: true });
      }
    } catch (err) {
      showToast(err.message, { error: true });
    }
  };

  $("#btn-eet-process-queue").onclick = async () => {
    try {
      const res = await api("/api/eet/queue/process", { method: "POST" });
      if (res.eet_status) renderEetStatus(res.eet_status);
      showToast(`Fronta zpracována: odesláno ${res.sent}, čeká ${res.retried}, chyb ${res.errors}`);
    } catch (err) {
      showToast(err.message, { error: true });
    }
  };

  $("#btn-eet-renew-cert").onclick = async () => {
    if (!confirm("Spustit nyní obnovu pokladního certifikátu přes CAEET API?")) return;
    try {
      const res = await api("/api/eet/cert/renew?force=true", {
        method: "POST",
        headers: state.unlockedPin ? { "X-POS-PIN": state.unlockedPin } : {},
      });
      if (res.eet_status) renderEetStatus(res.eet_status);
      if (res.renewed) {
        showToast(`Certifikát obnoven (platnost ${res.cert?.days_remaining} dnů)`);
      } else {
        showToast(`Obnova neproběhla: ${res.error || res.reason || "Neznámý důvod"}`, { error: true });
      }
    } catch (err) {
      showToast(err.message, { error: true });
    }
  };

  // Beta online objednávky
  const btnOrdersSync = $("#btn-orders-sync");
  if (btnOrdersSync) {
    btnOrdersSync.onclick = async () => {
      try {
        btnOrdersSync.disabled = true;
        const data = await api("/api/orders/sync", { method: "POST" });
        applyOrdersPayload(data, { fromPoll: false });
        if (data.sync_result?.error) {
          showToast(`Synchronizace: ${data.sync_result.error}`, { error: true });
        } else if (data.sync_result?.skipped) {
          showToast("Cloud web zatím není v Nastavení připojen");
        } else {
          showToast(`Načteno z webu (nových: ${data.new_count || 0})`);
        }
      } catch (err) {
        showToast(err.message, { error: true });
      } finally {
        btnOrdersSync.disabled = false;
      }
    };
  }

  const btnOrdersDemo = $("#btn-orders-demo");
  if (btnOrdersDemo) {
    btnOrdersDemo.onclick = async () => {
      try {
        await api("/api/orders/demo", { method: "POST" });
        await refreshOrders({ fromPoll: true });
        showToast("Vytvořena testovací objednávka");
      } catch (err) {
        showToast(err.message, { error: true });
      }
    };
  }

  const btnOrdersMute = $("#btn-orders-mute");
  if (btnOrdersMute) {
    btnOrdersMute.onclick = () => {
      state.ordersMutedCount = state.ordersNewCount;
      btnOrdersMute.classList.add("hidden");
      showToast("Zvukové upozornění ztišeno do příchodu další objednávky");
    };
  }

  $$("#orders-busy-btns .busy-btn").forEach((btn) => {
    btn.onclick = async () => {
      const level = btn.dataset.busy;
      try {
        const res = await api("/api/orders/busy", {
          method: "POST",
          body: JSON.stringify({ busy_level: level }),
        });
        state.ordersBusyLevel = res.busy_level || level;
        renderOrdersBusyButtons();
        showToast(
          res.cloud_synced
            ? "Vytížení uloženo a propsáno na veřejný web"
            : "Vytížení uloženo lokálně (web zatím není připojen)"
        );
      } catch (err) {
        showToast(err.message, { error: true });
      }
    };
  });

  $$("#orders-filter-row .filter-chip").forEach((btn) => {
    btn.onclick = () => {
      state.ordersFilter = btn.dataset.of || "ALL";
      $$("#orders-filter-row .filter-chip").forEach((b) =>
        b.classList.toggle("active", b.dataset.of === state.ordersFilter)
      );
      renderOrdersList();
    };
  });

  // PIN pad & zavírání modálů
  $$(".pin-btn").forEach((b) => {
    b.onclick = () => {
      playClickSound(600, 0.02);
      handlePinKey(b.dataset.pkey);
    };
  });
  $$("[data-close]").forEach((b) => (b.onclick = () => closeModal(b.dataset.close)));

  const outboxBadge = $("#outbox-badge");
  if (outboxBadge) {
    outboxBadge.onclick = () => openOutboxDetailModal();
  }
  const networkBadge = $("#network-badge");
  if (networkBadge) {
    networkBadge.onclick = () => openNetworkDetailModal();
  }

  // Spořič obrazovky: ruční spuštění klepnutím na hodiny, probuzení lehkým potažením (touch i pointer) nebo dvojklikem
  $("#live-clock").onclick = () => showScreensaver();
  const ssEl = $("#screensaver");
  let swipeStart = null;
  let blockClicksUntil = 0;
  let lastSsTap = 0;

  const wakeScreensaverSafe = (e) => {
    swipeStart = null;
    blockClicksUntil = Date.now() + 450;
    if (e && e.cancelable) e.preventDefault();
    if (e) e.stopPropagation();
    hideScreensaver();
  };

  ssEl.addEventListener(
    "touchstart",
    (e) => {
      if (!state.screensaverActive) return;
      const t = e.touches[0];
      if (t) swipeStart = { x: t.clientX, y: t.clientY };
      if (e.cancelable) e.preventDefault();
      e.stopPropagation();
    },
    { passive: false }
  );
  ssEl.addEventListener(
    "touchmove",
    (e) => {
      if (!state.screensaverActive || !swipeStart) return;
      const t = e.touches[0];
      if (!t) return;
      const dist = Math.hypot(t.clientX - swipeStart.x, t.clientY - swipeStart.y);
      if (dist >= 16) {
        wakeScreensaverSafe(e);
      }
    },
    { passive: false }
  );
  ssEl.addEventListener(
    "touchend",
    (e) => {
      if (!state.screensaverActive) return;
      swipeStart = null;
      const now = Date.now();
      if (now - lastSsTap < 400) {
        lastSsTap = 0;
        wakeScreensaverSafe(e);
      } else {
        lastSsTap = now;
      }
    },
    { passive: false }
  );

  ssEl.addEventListener(
    "pointerdown",
    (e) => {
      if (!state.screensaverActive || e.pointerType === "touch") return;
      swipeStart = { x: e.clientX, y: e.clientY };
      e.preventDefault();
      e.stopPropagation();
    },
    { passive: false }
  );
  ssEl.addEventListener(
    "pointermove",
    (e) => {
      if (!state.screensaverActive || !swipeStart || e.pointerType === "touch") return;
      const dist = Math.hypot(e.clientX - swipeStart.x, e.clientY - swipeStart.y);
      if (dist >= 18) {
        wakeScreensaverSafe(e);
      }
    },
    { passive: false }
  );
  ssEl.addEventListener("pointerup", (e) => {
    if (!state.screensaverActive || e.pointerType === "touch") return;
    swipeStart = null;
    const now = Date.now();
    if (now - lastSsTap < 400) {
      lastSsTap = 0;
      wakeScreensaverSafe(e);
    } else {
      lastSsTap = now;
    }
  });
  ssEl.addEventListener(
    "click",
    (e) => {
      if (e.target.closest("#screensaver-order-alert")) {
        e.preventDefault();
        e.stopPropagation();
        hideScreensaver();
        switchView("orders");
        return;
      }
      e.preventDefault();
      e.stopPropagation();
    },
    true
  );
  document.addEventListener(
    "click",
    (e) => {
      if (Date.now() < blockClicksUntil) {
        e.preventDefault();
        e.stopPropagation();
      }
    },
    true
  );

  ["pointerdown", "keydown", "touchstart"].forEach((evt) => {
    document.addEventListener(
      evt,
      () => {
        if (!state.screensaverActive) resetIdleTimer();
      },
      { passive: true }
    );
  });

  // Celá obrazovka + obnovení stránky (levý horní roh)
  const fsBtn = $("#btn-fullscreen");
  const syncFullscreenUI = () => {
    const active = !!(document.fullscreenElement || document.webkitFullscreenElement);
    fsBtn.classList.toggle("is-fullscreen", active);
    updateReloadBadge();
    fsBtn.querySelector(".icon-fs-enter").classList.toggle("hidden", active);
    fsBtn.querySelector(".icon-fs-exit").classList.toggle("hidden", !active);
  };
  fsBtn.onclick = async () => {
    playClickSound(720);
    const isFully = /Fully/i.test(navigator.userAgent) || typeof window.fully !== "undefined";
    if (isFully || state.pendingUiReload) {
      window.location.reload();
      return;
    }
    const active = !!(document.fullscreenElement || document.webkitFullscreenElement);
    if (!active) {
      try {
        const el = document.documentElement;
        if (el.requestFullscreen) {
          await el.requestFullscreen();
          return;
        }
        if (el.webkitRequestFullscreen) {
          el.webkitRequestFullscreen();
          return;
        }
      } catch (_) {}
      window.location.reload();
    } else {
      try {
        if (document.exitFullscreen) await document.exitFullscreen();
        else if (document.webkitExitFullscreen) document.webkitExitFullscreen();
      } catch (_) {}
      window.location.reload();
    }
  };
  document.addEventListener("fullscreenchange", syncFullscreenUI);
  document.addEventListener("webkitfullscreenchange", syncFullscreenUI);
  syncFullscreenUI();
}

async function ensureAppSessionUnlocked() {
  if (!state.settings.pin_protect_app) return;
  if (sessionStorage.getItem("pokladna_session_unlocked") === "1") return;
  hideScreensaver();
  const pin = await askPin("Vstup do pokladny – zadejte PIN", { required: true });
  if (pin) {
    sessionStorage.setItem("pokladna_session_unlocked", "1");
  }
}

document.addEventListener("DOMContentLoaded", async () => {
  initUiVersion();
  applyUiMode();
  wireEvents();
  updateClock();
  try {
    const restoreSs = sessionStorage.getItem(UI_RELOAD_SS_KEY);
    if (restoreSs) {
      sessionStorage.removeItem(UI_RELOAD_SS_KEY);
      showScreensaver({ restoreDimmed: restoreSs === "dimmed" });
    }
  } catch (_) {}
  refreshBatteryStatus();
  setInterval(updateClock, 15000);
  setInterval(refreshEetStatus, 30000);
  setInterval(() => refreshOrders({ fromPoll: true }), 15000);
  try {
    await bootstrap();
    await ensureAppSessionUnlocked();
  } catch (err) {
    showToast(`Nepodařilo se načíst pokladnu: ${err.message}`, { error: true });
  }
});

/* ==================== EET 2.0 STAV A NOTIFIKACE NA SPOŘIČI ==================== */

async function refreshEetStatus() {
  try {
    const status = await api("/api/eet/status");
    renderEetStatus(status);
  } catch (_) {}
}

let batteryManagerPromise = null;

function updateBatteryHint() {
  const hint = $("#battery-status-hint");
  if (!hint) return;
  const b = state.batteryStatus;
  if (!b) {
    hint.textContent = "Toto zařízení: prohlížeč stav baterie nehlásí.";
    return;
  }
  const chargeText = b.charging ? "nabíjí se" : "nenabíjí se";
  const srcText = b.source === "fully" ? "Fully Kiosk" : "Web API";
  hint.textContent = `Toto zařízení: ${b.level} % (${chargeText}) • zdroj: ${srcText}`;
}

async function refreshBatteryStatus() {
  try {
    // 1. Fully Kiosk Browser (spolehlivé i na HTTP bez HTTPS)
    if (typeof window.fully !== "undefined" && typeof window.fully.getBatteryLevel === "function") {
      const lvl = Number(window.fully.getBatteryLevel());
      if (Number.isFinite(lvl) && lvl >= 0 && lvl <= 100) {
        let charging = false;
        if (typeof window.fully.isPlugged === "function") {
          charging = !!window.fully.isPlugged();
        }
        state.batteryStatus = { level: Math.round(lvl), charging, source: "fully" };
        updateBatteryHint();
        renderScreensaverAlerts();
        return;
      }
    }
    // 2. Fallback: Web Battery Status API (mobil / notebook, kde prohlížeč API dovolí)
    if (navigator.getBattery && typeof navigator.getBattery === "function") {
      if (!batteryManagerPromise) {
        batteryManagerPromise = navigator
          .getBattery()
          .then((bat) => {
            const sync = () => {
              const lvl = Math.round((bat.level ?? 1) * 100);
              state.batteryStatus = { level: lvl, charging: !!bat.charging, source: "web" };
              updateBatteryHint();
              renderScreensaverAlerts();
            };
            bat.addEventListener("levelchange", sync);
            bat.addEventListener("chargingchange", sync);
            sync();
            return bat;
          })
          .catch(() => null);
      } else {
        const bat = await batteryManagerPromise;
        if (bat) {
          state.batteryStatus = {
            level: Math.round((bat.level ?? 1) * 100),
            charging: !!bat.charging,
            source: "web",
          };
          updateBatteryHint();
          renderScreensaverAlerts();
        }
      }
    } else {
      updateBatteryHint();
    }
  } catch (_) {}
}

function renderScreensaverAlerts() {
  const ssBox = $("#screensaver-eet-alerts");
  if (!ssBox) return;
  const alerts = [
    ...(state.eetStatus?.screensaver_alerts || []),
    ...(state.outboxStatus?.screensaver_alerts || []),
  ];
  if (state.networkStatus?.alert) {
    const mins = Number(state.networkStatus.offline_minutes || 0);
    alerts.push({
      red: `Bez internetu (${mins} min)`,
      blue: "Restartujte router paskalwlan, případně zapněte hotspot na mobilním telefonu",
    });
  }
  const batteryThreshold = Number(state.settings.battery_warn_percent ?? 50);
  if (
    batteryThreshold > 0 &&
    state.batteryStatus &&
    typeof state.batteryStatus.level === "number" &&
    state.batteryStatus.level < batteryThreshold &&
    !state.batteryStatus.charging
  ) {
    alerts.push({
      red: `Nízký stav baterie (${state.batteryStatus.level} %)`,
      blue: "Připojte zařízení k nabíječce",
    });
  }
  if (!alerts.length) {
    ssBox.classList.add("hidden");
    ssBox.innerHTML = "";
  } else {
    ssBox.classList.remove("hidden");
    ssBox.innerHTML = alerts
      .map(
        (a) =>
          `<div class="ss-alert-line"><span class="ss-alert-red">${escapeHtml(a.red)}</span>` +
          (a.blue ? `<span class="ss-alert-blue">${escapeHtml(a.blue)}</span>` : "") +
          `</div>`
      )
      .join("");
  }
}

function renderNetworkStatus(ns) {
  state.networkStatus = ns || null;
  const badge = $("#network-badge");
  if (badge) {
    if (ns && ns.alert) {
      const mins = Number(ns.offline_minutes || 0);
      badge.textContent = `⚠ Offline (${mins} min)`;
      badge.classList.remove("hidden");
    } else {
      badge.classList.add("hidden");
    }
  }
  renderScreensaverAlerts();
}

function openNetworkDetailModal() {
  const mins = Number(state.networkStatus?.offline_minutes || 0);
  openSimplePreviewModal(
    "Bez připojení k internetu",
    [
      `Pokladna je bez připojení k internetu již ${mins} min.`,
      "",
      "Restartujte router paskalwlan, případně zapněte hotspot na mobilním telefonu.",
      "",
      "Prodej v hotovosti i tisk účtenek fungují dál offline.",
    ].join("\n"),
    null,
    null,
    null
  );
}

function renderOutboxStatus(ob) {
  state.outboxStatus = ob || null;
  const badge = $("#outbox-badge");
  if (badge) {
    const overdue = Number(ob?.overdue_total || 0);
    if (overdue > 0) {
      badge.textContent = `⚠ Fronta (${overdue})`;
      badge.classList.remove("hidden");
    } else {
      badge.classList.add("hidden");
    }
  }
  renderScreensaverAlerts();
}

function openOutboxDetailModal() {
  const ob = state.outboxStatus;
  if (!ob) return;
  const lines = [];
  if (ob.pending_emails && ob.pending_emails.length) {
    lines.push("NEODESLANÉ E-MAILY VE FRONTĚ:");
    lines.push("------------------------------------------");
    for (const em of ob.pending_emails) {
      lines.push(`• ${em.label}`);
      lines.push(`  Komu: ${(em.recipients || []).join(", ")}`);
      lines.push(`  Čeká: ${em.age_hours} h (pokusů: ${em.attempt_count})`);
      if (em.last_error) lines.push(`  Chyba: ${em.last_error}`);
      lines.push("");
    }
  }
  if (ob.gdrive && ob.gdrive.status === "error") {
    lines.push("ZÁLOHA DATABÁZE NA GOOGLE DRIVE:");
    lines.push("------------------------------------------");
    lines.push(`• Upload selhává již ${ob.gdrive.age_hours} h`);
    if (ob.gdrive.last_error) lines.push(`  Chyba: ${ob.gdrive.last_error}`);
    lines.push("");
  }
  if (!lines.length) {
    lines.push("Fronta je prázdná, vše bylo úspěšně odesláno.");
  } else {
    lines.push("Pokladna se pokouší odeslání automaticky opakovat.");
  }
  openSimplePreviewModal(
    "Fronta odchozích úloh",
    lines.join("\n"),
    async () => {
      try {
        const res = await api("/api/outbox/process", { method: "POST" });
        if (res.outbox_status) renderOutboxStatus(res.outbox_status);
        const sent = res.email?.sent || 0;
        showToast(sent > 0 ? `Odesláno e-mailů: ${sent}` : "Pokus o odeslání dokončen");
        closeModal("modal-preview");
      } catch (err) {
        showToast(err.message, { error: true });
      }
    },
    null,
    "Zkusit odeslat nyní"
  );
}

function renderEetStatus(st) {
  state.eetStatus = st;
  if (st && st.outbox_status) {
    state.outboxStatus = st.outbox_status;
  }
  if (st && st.network_status) {
    state.networkStatus = st.network_status;
  }

  // 1. Horní lišta: stavový odznak
  const badge = $("#eet-badge");
  if (badge) {
    if (!st || !st.enabled) {
      badge.classList.add("hidden");
    } else {
      badge.classList.remove("hidden");
      const envLabel = st.env === "production" ? "EET" : "EET PG";
      if (st.error_count > 0 || st.cert_error || st.cert?.is_expired) {
        badge.textContent = `${envLabel}: Chyba (${st.error_count || "cert"})`;
        badge.className = "status-pill pill-err";
      } else if (st.pending_count > 0) {
        badge.textContent = `${envLabel}: ${st.pending_count} ve frontě`;
        badge.className = "status-pill pill-warn";
      } else if (st.cert && st.cert.days_remaining <= 30) {
        badge.textContent = `${envLabel}: Cert ${st.cert.days_remaining} d`;
        badge.className = "status-pill pill-warn";
      } else {
        badge.textContent = `${envLabel}: OK`;
        badge.className = "status-pill pill-ok";
      }
    }
  }

  // 2. Horní lišta outbox (> 6 h), offline stav (>= 15 min) + spořič obrazovky nad hodinami
  renderOutboxStatus(state.outboxStatus);
  renderNetworkStatus(state.networkStatus);

  // 3. Info box certifikátu v Nastavení
  const certBox = $("#eet-cert-info");
  if (certBox && st) {
    const parts = [];
    if (st.cert) {
      const validTo = fmtTime(st.cert.not_valid_after_utc);
      parts.push(
        `<strong>Certifikát:</strong> EIČ <code>${escapeHtml(st.cert.eic)}</code> • ` +
          `platný do <strong>${escapeHtml(validTo)}</strong> (zbývá <strong>${st.cert.days_remaining} dnů</strong>)`
      );
    } else if (st.cert_error) {
      parts.push(`<strong>Chyba certifikátu:</strong> ${escapeHtml(st.cert_error)}`);
    } else {
      parts.push("Certifikát zatím není nahraný.");
    }
    parts.push(
      `<strong>Fronta:</strong> odesláno ${st.sent_count || 0}, čeká ${st.pending_count || 0}, chyb ${st.error_count || 0}`
    );
    if (st.last_renew_status === "error" && st.last_renew_error) {
      parts.push(`<strong>Poslední obnova selhala:</strong> ${escapeHtml(st.last_renew_error)}`);
    } else if (st.last_renew_status === "ok" && st.last_renew_at) {
      parts.push(`<strong>Poslední automatická obnova:</strong> OK (${fmtTime(st.last_renew_at)})`);
    }
    certBox.innerHTML = parts.join("<br/>");
    certBox.classList.toggle("is-error", !!(st.cert_error || st.cert?.is_expired || st.last_renew_status === "error"));
  }
}

/* ==================== BETA ONLINE OBJEDNÁVKY ==================== */

const ORDER_STATUS_LABELS = {
  NEW: "Nová",
  ACCEPTED: "Přijatá",
  COMPLETED: "Vydaná",
  REJECTED: "Odmítnutá",
};

async function refreshOrders({ fromPoll = false } = {}) {
  if (state.settings.orders_beta_enabled === false) {
    updateOrdersAlertUI(0, []);
    return;
  }
  try {
    const data = await api("/api/orders");
    applyOrdersPayload(data, { fromPoll });
  } catch (_) {}
}

function applyOrdersPayload(data, { fromPoll = false } = {}) {
  const prevNew = state.ordersNewCount;
  const newCount = Number(data.new_count || 0);
  state.orders = data.orders || [];
  state.ordersNewCount = newCount;
  if (data.busy_level) state.ordersBusyLevel = data.busy_level;
  state.ordersSyncMeta = {
    cloud_configured: !!data.cloud_configured,
    cloud_url: data.cloud_url || "",
    last_sync_at: data.last_sync_at || "",
    last_sync_error: data.last_sync_error || "",
  };

  if (newCount === 0) {
    state.ordersMutedCount = 0;
  }

  // Zvukové upozornění: při nárůstu nových objednávek, nebo jemná připomínka každých 60 s pokud není ztišeno
  const nowMs = Date.now();
  const shouldRing =
    newCount > 0 &&
    ((fromPoll && newCount > prevNew) ||
      (fromPoll && newCount > state.ordersMutedCount && nowMs - state.ordersLastSoundAt >= 60000));

  if (shouldRing) {
    state.ordersLastSoundAt = nowMs;
    playOrderChime();
    if (!state.screensaverActive && !$("#view-orders").classList.contains("active")) {
      showToast(`🔔 Nová online objednávka! (čeká: ${newCount})`, {
        duration: 7000,
        actionLabel: "Otevřít",
        onAction: () => switchView("orders"),
      });
    }
  }

  updateOrdersAlertUI(newCount, state.orders);
  renderOrdersBusyButtons();
  renderOrdersSyncStatus();
  if ($("#view-orders").classList.contains("active")) {
    renderOrdersList();
  }
}

function updateOrdersAlertUI(newCount, orders) {
  const navBadge = $("#orders-nav-badge");
  if (navBadge) {
    navBadge.textContent = String(newCount);
    navBadge.classList.toggle("hidden", newCount <= 0);
  }
  const muteBtn = $("#btn-orders-mute");
  if (muteBtn) {
    muteBtn.classList.toggle("hidden", newCount <= 0 || newCount <= state.ordersMutedCount);
  }
  const ssAlert = $("#screensaver-order-alert");
  if (ssAlert) {
    if (newCount > 0) {
      const firstNew = (orders || []).find((o) => o.status === "NEW");
      $("#ss-order-title").textContent =
        newCount === 1 ? "NOVÁ OBJEDNÁVKA" : `NOVÉ OBJEDNÁVKY (${newCount})`;
      $("#ss-order-sub").textContent = firstNew
        ? `${firstNew.order_code} · ${firstNew.bouquet_label} (${firstNew.size_code}) · klepnutím otevřete`
        : "Klepnutím otevřete seznam objednávek";
      ssAlert.classList.remove("hidden");
    } else {
      ssAlert.classList.add("hidden");
    }
  }
}

function renderOrdersBusyButtons() {
  $$("#orders-busy-btns .busy-btn").forEach((b) =>
    b.classList.toggle("active", b.dataset.busy === state.ordersBusyLevel)
  );
}

function renderOrdersSyncStatus() {
  const el = $("#orders-sync-status");
  if (!el) return;
  const m = state.ordersSyncMeta;
  if (!m.cloud_configured) {
    el.textContent = "Veřejný web zatím není propojen — nastavte URL a API token v Nastavení (můžete použít 🧪 Testovací objednávku)";
    return;
  }
  if (m.last_sync_error) {
    el.textContent = `⚠ Chyba spojení s webem: ${m.last_sync_error}`;
    return;
  }
  const t = m.last_sync_at ? fmtTime(m.last_sync_at) : "čeká na první načtení";
  el.textContent = `Napojeno na ${m.cloud_url} · poslední kontrola: ${t}`;
}

function renderOrdersList() {
  const wrap = $("#orders-list");
  if (!wrap) return;
  const list =
    state.ordersFilter === "ALL"
      ? state.orders
      : state.orders.filter((o) => o.status === state.ordersFilter);

  if (!list.length) {
    wrap.innerHTML = `<div class="card" style="grid-column:1/-1;text-align:center;color:#64748b;padding:32px;">Žádné objednávky v tomto filtru.</div>`;
    return;
  }

  wrap.innerHTML = list
    .map((o) => {
      const deliv =
        o.delivery_type === "delivery"
          ? `🚗 Rozvoz (${o.delivery_zone_label || "pásmo"})`
          : "🏪 Osobní vyzvednutí";
      return `
      <div class="order-card status-${escapeHtml(o.status)}" data-order-id="${o.id}">
        <div class="order-card-head">
          <span class="order-code">${escapeHtml(o.order_code)}</span>
          <span class="order-status-pill st-${escapeHtml(o.status)}">${escapeHtml(ORDER_STATUS_LABELS[o.status] || o.status)}</span>
        </div>
        <div class="order-card-main">${escapeHtml(o.bouquet_label)} · ${escapeHtml(o.size_label)} · ${escapeHtml(o.color_label)}</div>
        <div class="order-card-meta">
          <span>📅 Termín: <strong>${escapeHtml(o.pickup_date)} ${escapeHtml(o.pickup_time)}</strong></span>
          <span>${escapeHtml(deliv)}</span>
          <span>👤 ${escapeHtml(o.customer_name)} · 📞 ${escapeHtml(o.customer_phone)}</span>
          ${o.note ? `<span>📝 ${escapeHtml(o.note.slice(0, 90))}${o.note.length > 90 ? "…" : ""}</span>` : ""}
        </div>
        <div class="order-card-foot">
          <span>${fmtTime(o.created_at_utc)}</span>
          <span>${Number(o.total_price_kc || 0).toLocaleString("cs-CZ")} Kč</span>
        </div>
      </div>`;
    })
    .join("");

  wrap.querySelectorAll(".order-card").forEach((card) => {
    card.onclick = () => {
      const id = parseInt(card.dataset.orderId, 10);
      const ord = state.orders.find((x) => x.id === id);
      if (ord) openOrderDetailModal(ord);
    };
  });
}

function openOrderDetailModal(order) {
  state.activeOrderDetail = order;
  $("#od-title").textContent = `Objednávka ${order.order_code} (${ORDER_STATUS_LABELS[order.status] || order.status})`;

  const deliveryHtml =
    order.delivery_type === "delivery"
      ? `Rozvoz – ${escapeHtml(order.delivery_zone_label || "")} (+${Number(order.delivery_price_kc || 0)} Kč)<br/>Adresa: <strong>${escapeHtml(order.delivery_address || "")}</strong>`
      : "Osobní vyzvednutí na prodejně (zdarma)";

  $("#od-body").innerHTML = `
    <dl class="od-grid">
      <dt>Vazba</dt><dd>${escapeHtml(order.bouquet_label)} · ${escapeHtml(order.size_label)} (${escapeHtml(order.size_dims || "")})</dd>
      <dt>Barva</dt><dd>${escapeHtml(order.color_label)}</dd>
      <dt>Termín</dt><dd>${escapeHtml(order.pickup_date)} kolem ${escapeHtml(order.pickup_time)}</dd>
      <dt>Předání</dt><dd>${deliveryHtml}</dd>
      <dt>Zákazník</dt><dd>${escapeHtml(order.customer_name)}</dd>
      <dt>Telefon</dt><dd>${escapeHtml(order.customer_phone)}</dd>
      <dt>E-mail</dt><dd>${escapeHtml(order.customer_email || "—")}</dd>
      <dt>Celkem</dt><dd>${Number(order.total_price_kc || 0).toLocaleString("cs-CZ")} Kč (vazba ${Number(order.bouquet_price_kc || 0)} Kč${order.delivery_price_kc ? ` + rozvoz ${order.delivery_price_kc} Kč` : ""})</dd>
    </dl>
    ${order.note ? `<div class="od-note-box"><strong>Poznámka zákazníka:</strong><br/>${escapeHtml(order.note)}</div>` : ""}
  `;

  $("#od-comment").value = order.staff_comment || "";

  const actions = $("#od-actions");
  actions.innerHTML = "";

  const addBtn = (label, cls, handler) => {
    const b = document.createElement("button");
    b.type = "button";
    b.className = `pos-btn ${cls}`;
    b.textContent = label;
    b.onclick = handler;
    actions.appendChild(b);
  };

  if (order.status === "NEW") {
    addBtn("✅ Přijmout", "btn-primary", () => decideOrder(order.id, "ACCEPTED"));
    addBtn("❌ Odmítnout", "btn-danger", () => decideOrder(order.id, "REJECTED"));
  } else if (order.status === "ACCEPTED") {
    addBtn("✔️ Označit jako vydané", "btn-primary", () => decideOrder(order.id, "COMPLETED"));
    addBtn("❌ Odmítnout", "btn-danger", () => decideOrder(order.id, "REJECTED"));
  }

  addBtn("🖨️ Lístek do dílny", "btn-secondary", () => printOrderTicket(order.id));
  if (order.status !== "REJECTED") {
    addBtn("🛒 Namarkovat do pokladny", "btn-secondary", () => loadOrderIntoCart(order));
  }
  addBtn("Zavřít", "btn-secondary", () => closeModal("modal-order-detail"));

  $("#modal-order-detail").classList.remove("hidden");
}

async function decideOrder(orderId, status) {
  const comment = ($("#od-comment").value || "").trim();
  if (status === "REJECTED" && !comment) {
    showToast("U odmítnutí prosím napište krátký komentář pro zákazníka", { error: true });
    $("#od-comment").focus();
    return;
  }
  try {
    const res = await api(`/api/orders/${orderId}/decision`, {
      method: "POST",
      body: JSON.stringify({ status, staff_comment: comment }),
    });
    closeModal("modal-order-detail");
    await refreshOrders({ fromPoll: false });
    const labels = {
      ACCEPTED: "Objednávka přijata",
      REJECTED: "Objednávka odmítnuta",
      COMPLETED: "Objednávka označena jako vydaná",
    };
    const mailInfo = res.email_result?.sent
      ? " • e-mail odeslán zákazníkovi"
      : res.email_result?.queued
      ? " • e-mail zařazen do fronty"
      : "";
    showToast(`${labels[status] || "Uloženo"}${mailInfo}`);
  } catch (err) {
    showToast(err.message, { error: true });
  }
}

async function printOrderTicket(orderId) {
  try {
    const res = await api(`/api/orders/${orderId}/print-ticket`, { method: "POST" });
    const title = res.driver === "mock" ? "Lístek do dílny (náhled)" : "Lístek do dílny";
    openSimplePreviewModal(title, res.preview_text || "");
    if (res.status === "error") {
      showPrintErrorToast(res.error_message || "Chyba tisku lístku");
    } else if (res.driver !== "mock") {
      showToast("Lístek do dílny vytištěn");
    }
  } catch (err) {
    showToast(err.message, { error: true });
  }
}

function loadOrderIntoCart(order) {
  if (state.cart.length > 0 && !confirm("V košíku už jsou položky. Přidat objednávku do aktuálního košíku?")) {
    return;
  }
  const catFlower = state.categories.find((c) => c.id === 1) || state.categories[0];
  const catOther = state.categories.find((c) => c.id === 4) || catFlower;

  if (catFlower && Number(order.bouquet_price_kc) > 0) {
    state.cart.push({
      category_id: catFlower.id,
      category_name: catFlower.name,
      vat_rate: catFlower.vat_rate,
      quantity: 1,
      unit_price_kc: Number(order.bouquet_price_kc),
      custom_name: `${order.bouquet_label} ${order.size_code} (${order.order_code})`.slice(0, 80),
    });
  }
  if (Number(order.delivery_price_kc) > 0 && catOther) {
    state.cart.push({
      category_id: catOther.id,
      category_name: catOther.name,
      vat_rate: catOther.vat_rate,
      quantity: 1,
      unit_price_kc: Number(order.delivery_price_kc),
      custom_name: `Rozvoz (${order.order_code})`.slice(0, 80),
    });
  }
  state.cartOrderId = order.id;
  state.cartRequestId = newRequestId();
  renderCart();
  closeModal("modal-order-detail");
  switchView("pos");
  showToast(`Objednávka ${order.order_code} namarkována do košíku`);
}

/* ==================== KAMERA PŘED VÝLOHOU (VIGI) ==================== */

let _cameraEventsCache = [];
let _cameraPollTimer = null;
let _cameraLiveActive = false;
let _cameraLiveMode = "split"; // "split" (horní 2/3 + spodní 2/3) | "full"
let _camZoom = { scale: 1, tx: 0, ty: 0, dragging: false, startX: 0, startY: 0 };

function applyCameraVideoZoom() {
  const video = $("#cam-modal-video");
  const wrap = $("#cam-modal-video-wrap");
  if (!video || !wrap) return;
  if (_camZoom.scale <= 1) {
    _camZoom.scale = 1;
    _camZoom.tx = 0;
    _camZoom.ty = 0;
  }
  video.style.transform = `translate(${_camZoom.tx}px, ${_camZoom.ty}px) scale(${_camZoom.scale})`;
  wrap.classList.toggle("is-zoomed", _camZoom.scale > 1);
  $$(".cam-zoom-btn").forEach((b) => {
    b.classList.toggle("active", parseFloat(b.dataset.zoom) === _camZoom.scale);
  });
}

function resetCameraVideoZoom() {
  _camZoom = { scale: 1, tx: 0, ty: 0, dragging: false, startX: 0, startY: 0 };
  applyCameraVideoZoom();
}

function startCameraLiveStream() {
  const img = $("#cam-live-img");
  const placeholder = $("#cam-live-placeholder");
  const title = $("#cam-live-title");
  const btn = $("#btn-cam-snapshot");
  const modeBtn = $("#btn-cam-mode");
  const pane = $("#cam-left-pane");
  if (!img) return;
  _cameraLiveActive = true;
  if (pane) {
    pane.classList.toggle("cam-mode-split", _cameraLiveMode === "split");
    pane.classList.toggle("cam-mode-full", _cameraLiveMode !== "split");
  }
  img.src = `/api/camera/stream?mode=${encodeURIComponent(_cameraLiveMode)}&t=${Date.now()}`;
  img.classList.remove("hidden");
  if (placeholder) placeholder.classList.add("hidden");
  if (title) title.textContent = _cameraLiveMode === "split" ? "🔴 Horní 2/3 | Spodní 2/3" : "🔴 Celý záběr";
  if (btn) btn.textContent = "⏹ Zastavit";
  if (modeBtn) modeBtn.textContent = _cameraLiveMode === "split" ? "1× Celý" : "2× Detail";
}

function stopCameraLiveStream() {
  const img = $("#cam-live-img");
  const placeholder = $("#cam-live-placeholder");
  const title = $("#cam-live-title");
  const btn = $("#btn-cam-snapshot");
  _cameraLiveActive = false;
  if (img) {
    img.removeAttribute("src");
    img.classList.add("hidden");
  }
  if (placeholder) placeholder.classList.remove("hidden");
  if (title) title.textContent = "📹 Živý náhled";
  if (btn) btn.textContent = "▶ Spustit";
}

function stopCameraViewActivity() {
  stopCameraLiveStream();
  if (_cameraPollTimer) {
    clearInterval(_cameraPollTimer);
    _cameraPollTimer = null;
  }
}

async function loadCameraView() {
  const dateEl = $("#cam-date");
  if (dateEl && !dateEl.value) {
    dateEl.value = state.today || new Date().toISOString().slice(0, 10);
  }
  startCameraLiveStream();
  await Promise.all([refreshCameraStatus(), loadCameraEvents()]);
  if (!_cameraPollTimer) {
    _cameraPollTimer = setInterval(() => {
      if ($("#view-camera")?.classList.contains("active")) {
        refreshCameraStatus();
        loadCameraEvents();
      } else {
        stopCameraViewActivity();
      }
    }, 6000);
  }
}

async function refreshCameraStatus() {
  const line = $("#cam-status-line");
  if (!line) return;
  try {
    const st = await api("/api/camera/status");
    const parts = [];
    if (!st.enabled) {
      parts.push("⏸ Nahrávání vypnuto v Nastavení");
    } else if (st.recording) {
      parts.push("🔴 Právě nahrává osobu");
    } else if (st.connected) {
      parts.push(`🟢 Připojeno (${st.host})`);
    } else {
      parts.push(`🟡 Připojuje se (${st.host || "bez IP"})`);
    }
    parts.push(`Záznamů: ${st.event_count} (${st.total_size_mb} MB / max ${st.max_gb} GB)`);
    if (st.last_error) {
      parts.push(`⚠ ${st.last_error}`);
    }
    line.textContent = parts.join(" • ");
  } catch (err) {
    line.textContent = `Chyba stavu kamery: ${err.message}`;
  }
}

async function loadCameraEvents() {
  const grid = $("#cam-events-grid");
  if (!grid) return;
  const dateVal = $("#cam-date")?.value || "";
  try {
    const q = dateVal ? `?date=${encodeURIComponent(dateVal)}` : "";
    const data = await api(`/api/camera/events${q}`);
    const events = data.events || [];
    _cameraEventsCache = events;
    if (!events.length) {
      const avail = (data.available_dates || []).slice(0, 5);
      const hint = avail.length
        ? ` Záznamy existují pro dny: ${avail.join(", ")}.`
        : " Zatím nebyl zachycen žádný pohyb osoby.";
      grid.innerHTML = `<div class="card muted-note" style="grid-column:1/-1;">Pro zvolený den (${escapeHtml(dateVal || "vše")}) nejsou žádné záznamy.${escapeHtml(hint)}</div>`;
      return;
    }
    grid.innerHTML = events
      .map((ev, idx) => {
        const timeStr = (ev.detected_at || "").slice(11, 19) || ev.event_id;
        const thumbUrl = ev.thumb
          ? `/api/camera/media/${encodeURIComponent(ev.event_id)}/${encodeURIComponent(ev.thumb)}`
          : "";
        const badges = [];
        if (ev.diff_changed) {
          badges.push(`<span class="cam-badge cam-badge-warn">Změna scény</span>`);
        }
        if (ev.smart_object_event) {
          badges.push(`<span class="cam-badge cam-badge-info">Objekt</span>`);
        }
        return `
          <button type="button" class="card cam-event-card" data-cam-idx="${idx}">
            <div class="cam-event-thumb">
              ${thumbUrl ? `<img src="${thumbUrl}" alt="${escapeHtml(timeStr)}" loading="lazy" />` : `<div class="cam-thumb-empty">📷</div>`}
              <span class="cam-event-dur">${escapeHtml(String(ev.clip_duration_s || 0))} s</span>
            </div>
            <div class="cam-event-info">
              <div class="cam-event-time">${escapeHtml(timeStr)}</div>
              <div class="cam-event-sub">${escapeHtml(String(ev.clip_size_mb || 0))} MB</div>
              ${badges.length ? `<div class="cam-event-badges">${badges.join("")}</div>` : ""}
            </div>
          </button>
        `;
      })
      .join("");
  } catch (err) {
    grid.innerHTML = `<div class="card muted-note" style="grid-column:1/-1;">Chyba načtení záznamů: ${escapeHtml(err.message)}</div>`;
  }
}

function openCameraEventModal(ev) {
  if (!ev) return;
  resetCameraVideoZoom();
  const title = $("#cam-modal-title");
  if (title) {
    title.textContent = `📷 ${(ev.detected_at || ev.event_id).replace("T", " ")}`;
  }
  const video = $("#cam-modal-video");
  if (video && ev.clip_file) {
    video.src = `/api/camera/media/${encodeURIComponent(ev.event_id)}/${encodeURIComponent(ev.clip_file)}`;
    video.load();
  }
  const metaEl = $("#cam-modal-meta");
  if (metaEl) {
    const diffText = ev.diff_changed
      ? `Změna scény (skóre ${ev.diff_score ?? "?"})`
      : `Beze změny scény (skóre ${ev.diff_score ?? "–"})`;
    metaEl.textContent = `Délka: ${ev.clip_duration_s} s • ${ev.clip_size_mb} MB • ${diffText}`;
  }
  const diffWrap = $("#cam-modal-diff-wrap");
  const diffImg = $("#cam-modal-diff-img");
  if (diffWrap && diffImg) {
    if (ev.diff_debug) {
      diffImg.src = `/api/camera/media/${encodeURIComponent(ev.event_id)}/${encodeURIComponent(ev.diff_debug)}`;
      diffWrap.classList.remove("hidden");
    } else {
      diffWrap.classList.add("hidden");
      diffImg.removeAttribute("src");
    }
  }
  const framesEl = $("#cam-modal-frames");
  if (framesEl) {
    const frames = ev.frames || [];
    framesEl.innerHTML = frames
      .map((f, i) => {
        const url = `/api/camera/media/${encodeURIComponent(ev.event_id)}/${encodeURIComponent(f)}`;
        return `<a href="${url}" target="_blank" rel="noopener"><img src="${url}" alt="Snímek ${i + 1}" loading="lazy" /></a>`;
      })
      .join("");
  }
  $("#modal-camera-event").classList.remove("hidden");
}

function toggleCameraLiveStream() {
  if (_cameraLiveActive) {
    stopCameraLiveStream();
  } else {
    startCameraLiveStream();
  }
}

async function testCameraConnectionFromSettings() {
  const resEl = $("#camera-test-result");
  const btn = $("#btn-camera-test");
  if (resEl) resEl.textContent = "Ověřuji spojení…";
  if (btn) btn.disabled = true;
  try {
    const data = await api("/api/camera/test", {
      method: "POST",
      headers: state.unlockedPin ? { "X-POS-PIN": state.unlockedPin } : {},
    });
    const label = [data.manufacturer, data.model].filter(Boolean).join(" ") || "Kamera";
    const msg = `✓ ${label} (${data.host}) • ffmpeg: ${data.ffmpeg_available ? "OK" : "chybí!"}`;
    if (resEl) resEl.textContent = msg;
    showToast(msg);
  } catch (err) {
    if (resEl) resEl.textContent = `✕ ${err.message}`;
    showToast(err.message, { error: true });
  } finally {
    if (btn) btn.disabled = false;
  }
}

(function wireCameraControls() {
  const dateEl = $("#cam-date");
  if (dateEl) dateEl.addEventListener("change", () => loadCameraEvents());
  const btnSnap = $("#btn-cam-snapshot");
  if (btnSnap) btnSnap.addEventListener("click", () => toggleCameraLiveStream());
  const btnMode = $("#btn-cam-mode");
  if (btnMode) {
    btnMode.addEventListener("click", () => {
      _cameraLiveMode = _cameraLiveMode === "split" ? "full" : "split";
      if (_cameraLiveActive) {
        startCameraLiveStream();
      } else {
        btnMode.textContent = _cameraLiveMode === "split" ? "1× Celý" : "2× Detail";
      }
    });
  }
  const btnLiveStart = $("#btn-cam-live-start");
  if (btnLiveStart) btnLiveStart.addEventListener("click", () => startCameraLiveStream());
  $$(".cam-zoom-btn[data-zoom]").forEach((b) => {
    b.addEventListener("click", (e) => {
      e.stopPropagation();
      _camZoom.scale = parseFloat(b.dataset.zoom) || 1;
      if (_camZoom.scale <= 1) {
        _camZoom.tx = 0;
        _camZoom.ty = 0;
      }
      applyCameraVideoZoom();
    });
  });
  const btnVideoFs = $("#btn-cam-video-fs");
  const btnFsExit = $("#btn-cam-fs-exit");
  const btnFsPlay = $("#btn-cam-fs-play");
  const camVideo = $("#cam-modal-video");
  const vWrap = $("#cam-modal-video-wrap");
  const syncFsPlayBtn = () => {
    if (!btnFsPlay || !camVideo) return;
    btnFsPlay.textContent = camVideo.paused ? "▶" : "⏸";
  };
  if (camVideo) {
    camVideo.addEventListener("play", syncFsPlayBtn);
    camVideo.addEventListener("pause", syncFsPlayBtn);
    camVideo.addEventListener("ended", syncFsPlayBtn);
  }
  if (btnFsPlay && camVideo) {
    btnFsPlay.addEventListener("click", (e) => {
      e.stopPropagation();
      if (camVideo.paused) {
        camVideo.play().catch(() => {});
      } else {
        camVideo.pause();
      }
    });
  }
  if (btnVideoFs && vWrap) {
    btnVideoFs.addEventListener("click", () => {
      if (document.fullscreenElement) {
        document.exitFullscreen?.();
      } else if (vWrap.requestFullscreen) {
        vWrap.requestFullscreen();
      }
    });
  }
  if (btnFsExit) {
    btnFsExit.addEventListener("click", (e) => {
      e.stopPropagation();
      if (document.fullscreenElement) document.exitFullscreen?.();
    });
  }
  if (vWrap) {
    vWrap.addEventListener("wheel", (e) => {
      e.preventDefault();
      const step = e.deltaY < 0 ? 0.5 : -0.5;
      _camZoom.scale = Math.max(1, Math.min(4, Math.round((_camZoom.scale + step) * 2) / 2));
      applyCameraVideoZoom();
    }, { passive: false });
    vWrap.addEventListener("pointerdown", (e) => {
      if (e.target.closest(".cam-fs-zoom-dock")) return;
      if (_camZoom.scale <= 1) return;
      // Nenechat pan blokovat ovládací lištu videa dole
      const rect = vWrap.getBoundingClientRect();
      if (e.clientY > rect.bottom - 48) return;
      _camZoom.dragging = true;
      _camZoom.startX = e.clientX - _camZoom.tx;
      _camZoom.startY = e.clientY - _camZoom.ty;
      vWrap.setPointerCapture(e.pointerId);
    });
    vWrap.addEventListener("pointermove", (e) => {
      if (!_camZoom.dragging) return;
      _camZoom.tx = e.clientX - _camZoom.startX;
      _camZoom.ty = e.clientY - _camZoom.startY;
      applyCameraVideoZoom();
    });
    const endDrag = () => { _camZoom.dragging = false; };
    vWrap.addEventListener("pointerup", endDrag);
    vWrap.addEventListener("pointercancel", endDrag);
  }
  const btnTest = $("#btn-camera-test");
  if (btnTest) btnTest.addEventListener("click", () => testCameraConnectionFromSettings());
  const grid = $("#cam-events-grid");
  if (grid) {
    grid.addEventListener("click", (e) => {
      const card = e.target.closest(".cam-event-card");
      if (!card) return;
      const idx = parseInt(card.dataset.camIdx, 10);
      if (!Number.isNaN(idx) && _cameraEventsCache[idx]) {
        openCameraEventModal(_cameraEventsCache[idx]);
      }
    });
  }
  const modal = $("#modal-camera-event");
  if (modal) {
    modal.addEventListener("click", (e) => {
      if (e.target.closest("[data-close='modal-camera-event']") || e.target === modal) {
        const v = $("#cam-modal-video");
        if (v) {
          v.pause();
          v.removeAttribute("src");
          v.load();
        }
      }
    });
  }
})();
