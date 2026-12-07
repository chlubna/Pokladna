/* Pokladna - dotykové rozhraní pro Redmi Pad SE */

const state = {
  categories: [],
  settings: {},
  today: "",
  // Kalkulačka
  calcQty: null,        // např. 3 při "3 × 65"
  calcInput: "",        // aktuální zadávané číslo (Kč nebo ks před ×)
  // Košík
  cart: [],             // [{ category_id, category_name, vat_rate, quantity, unit_price_kc, discount_type, discount_value }]
  cartDiscount: { type: "none", value: 0 },
  cartRequestId: null,  // idempotency klíč pro aktuální košík
  isSubmittingSale: false,
  isSubmittingStorno: false,
  isSubmittingZ: false,
  // Cash modal
  cashTenderedStr: "",
  // Discount modal target: "cart" nebo index položky
  discountTarget: "cart",
  discountModalType: "percent",
  // PIN session cache pro Nastavení
  unlockedPin: null,
  pinResolver: null,
  pinBuffer: "",
  // Reporty
  reportMode: "open_shift",
  stornoReceiptId: null,
};

const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => Array.from(document.querySelectorAll(sel));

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

function showToast(msg, opts = {}) {
  const el = document.createElement("div");
  el.className = `toast ${opts.error ? "error" : ""}`;
  el.innerHTML = `<span>${escapeHtml(msg)}</span>`;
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

function escapeHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

async function api(url, options = {}) {
  const headers = { "Content-Type": "application/json", ...(options.headers || {}) };
  const res = await fetch(url, { ...options, headers });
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
  if (id === "modal-pin" && state.pinResolver) {
    const r = state.pinResolver;
    state.pinResolver = null;
    r(null);
  }
}

/* ==================== BOOTSTRAP & CLOCK ==================== */

function updateClock() {
  const now = new Date();
  $("#live-clock").textContent = now.toLocaleTimeString("cs-CZ", {
    hour: "2-digit",
    minute: "2-digit",
  });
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

  renderCategories();
  renderCalc();
  renderCart();

  // Předvyplnit datum filtrů
  if (!$("#rec-date-from").value) {
    $("#rec-date-from").value = data.today;
    $("#rec-date-to").value = data.today;
  }
}

/* ==================== KALKULAČKA + KATEGORIE ==================== */

function renderCategories() {
  const grid = $("#category-grid");
  grid.innerHTML = "";
  for (const cat of state.categories) {
    const btn = document.createElement("button");
    btn.className = "cat-btn";
    btn.style.background = cat.color || "#1F5C43";
    btn.innerHTML = `
      <span class="cat-btn-name">${escapeHtml(cat.name)}</span>
      <span class="cat-btn-vat">DPH ${cat.vat_rate} %</span>
    `;
    btn.onclick = () => addEntryToCart(cat);
    grid.appendChild(btn);
  }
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
    state.calcQty = null;
    state.calcInput = "";
    renderCalc();
    return;
  }
  if (key === "BACK") {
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
    const qty = parseInt(state.calcInput || "0", 10);
    if (qty > 0 && qty <= 9999 && state.calcQty === null) {
      state.calcQty = qty;
      state.calcInput = "";
      renderCalc();
    }
    return;
  }
  if (key === "DISCOUNT") {
    if (state.cart.length === 0) {
      showToast("Nejdřív přidejte položku do účtenky.");
      return;
    }
    openDiscountModal("cart");
    return;
  }
  // Číslice 0-9 nebo 00
  if (state.calcInput.length >= 6) return;
  if (state.calcInput === "" && (key === "0" || key === "00")) return;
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
    const box = $("#calc-display-box");
    box.classList.add("shake");
    setTimeout(() => box.classList.remove("shake"), 260);
    return;
  }
  const qty = state.calcQty !== null ? state.calcQty : 1;
  if (!state.cartRequestId) {
    state.cartRequestId = newRequestId();
  }
  state.cart.push({
    category_id: category.id,
    category_name: category.name,
    vat_rate: category.vat_rate,
    quantity: qty,
    unit_price_kc: num,
    discount_type: "none",
    discount_value: 0,
  });
  state.calcQty = null;
  state.calcInput = "";
  renderCalc();
  renderCart();
}

/* ==================== KOŠÍK & VÝPOČTY ==================== */

function computeCartPreview() {
  let subtotalKc = 0;
  let afterItemsKc = 0;
  const lineTotals = [];

  for (const item of state.cart) {
    const lineSub = item.quantity * item.unit_price_kc;
    let dKc = 0;
    if (item.discount_type === "percent") {
      dKc = Math.round((lineSub * item.discount_value) / 100);
    } else if (item.discount_type === "amount") {
      dKc = Math.min(item.discount_value, lineSub);
    }
    const lineAfter = lineSub - dKc;
    subtotalKc += lineSub;
    afterItemsKc += lineAfter;
    lineTotals.push({ lineSub, dKc, lineAfter });
  }

  let cartDiscKc = 0;
  if (state.cartDiscount.type === "percent") {
    cartDiscKc = Math.round((afterItemsKc * state.cartDiscount.value) / 100);
  } else if (state.cartDiscount.type === "amount") {
    cartDiscKc = Math.min(state.cartDiscount.value, afterItemsKc);
  }

  const finalKc = Math.max(0, afterItemsKc - cartDiscKc);

  // Rychlý náhled podle sazeb DPH (před slevou košíku / orientačně)
  const byVat = {};
  state.cart.forEach((it, i) => {
    byVat[it.vat_rate] = (byVat[it.vat_rate] || 0) + lineTotals[i].lineAfter;
  });

  return { subtotalKc, afterItemsKc, cartDiscKc, finalKc, lineTotals, byVat };
}

function renderCart() {
  const list = $("#cart-items");
  const calc = computeCartPreview();
  const hasItems = state.cart.length > 0;

  $("#cart-count-badge").textContent =
    state.cart.length === 1 ? "1 položka" : `${state.cart.length} položek`;
  $("#btn-clear-cart").disabled = !hasItems;
  $("#btn-cart-discount").disabled = !hasItems;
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
      const row = document.createElement("div");
      row.className = "cart-item";
      const discText =
        lt.dKc > 0
          ? `<span class="disc-tag">-${item.discount_type === "percent" ? item.discount_value + "%" : lt.dKc + " Kč"}</span>`
          : "";
      row.innerHTML = `
        <div class="cart-item-info">
          <div class="cart-item-title">
            <span>${escapeHtml(item.category_name)}</span>
            <span class="vat-tag">${item.vat_rate}%</span>
          </div>
          <div class="cart-item-sub">
            ${item.quantity} × ${item.unit_price_kc.toLocaleString("cs-CZ")} Kč ${discText}
          </div>
        </div>
        <div class="cart-item-right">
          <div class="cart-item-total">${lt.lineAfter.toLocaleString("cs-CZ")} Kč</div>
          <button class="item-act-btn" title="Sleva na položku" data-act="disc" data-idx="${idx}">%</button>
          <button class="item-act-btn del" title="Odebrat" data-act="del" data-idx="${idx}">✕</button>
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
  $("#cart-vat-mini").textContent = vatParts.join("  •  ");

  // Sleva na nákup banner
  if (calc.cartDiscKc > 0) {
    $("#cart-discount-banner").classList.remove("hidden");
    const label =
      state.cartDiscount.type === "percent"
        ? `Sleva na nákup ${state.cartDiscount.value} % (-${calc.cartDiscKc.toLocaleString("cs-CZ")} Kč)`
        : `Sleva na nákup -${calc.cartDiscKc.toLocaleString("cs-CZ")} Kč`;
    $("#cart-discount-text").textContent = label;
  } else {
    $("#cart-discount-banner").classList.add("hidden");
  }

  if (calc.subtotalKc > calc.finalKc) {
    $("#cart-subtotal-strike").classList.remove("hidden");
    $("#cart-subtotal-strike").textContent = `${calc.subtotalKc.toLocaleString("cs-CZ")} Kč`;
  } else {
    $("#cart-subtotal-strike").classList.add("hidden");
  }
  $("#cart-total").textContent = `${calc.finalKc.toLocaleString("cs-CZ")} Kč`;
}

/* ==================== SLEVA MODAL ==================== */

function openDiscountModal(target) {
  state.discountTarget = target;
  const current =
    target === "cart"
      ? state.cartDiscount
      : { type: state.cart[target].discount_type, value: state.cart[target].discount_value };

  state.discountModalType = current.type === "amount" ? "amount" : "percent";
  $("#discount-modal-title").textContent =
    target === "cart" ? "Sleva na celý nákup" : `Sleva: ${state.cart[target].category_name}`;
  $("#discount-input").value = current.value > 0 ? String(current.value) : "";
  updateDiscountModalTypeUI();
  $("#modal-discount").classList.remove("hidden");
}

function updateDiscountModalTypeUI() {
  $$("#modal-discount .seg-btn").forEach((b) =>
    b.classList.toggle("active", b.dataset.dtype === state.discountModalType)
  );
  const presets = $("#discount-presets");
  if (state.discountModalType === "percent") {
    presets.innerHTML = [5, 10, 15, 20, 50]
      .map((v) => `<button class="preset-btn" data-dval="${v}">${v} %</button>`)
      .join("");
  } else {
    presets.innerHTML = [10, 20, 50, 100, 200]
      .map((v) => `<button class="preset-btn" data-dval="${v}">${v} Kč</button>`)
      .join("");
  }
}

function applyDiscount(clear = false) {
  const val = clear ? 0 : Math.max(0, parseInt($("#discount-input").value || "0", 10));
  const type = val > 0 ? state.discountModalType : "none";
  if (type === "percent" && val > 100) {
    showToast("Sleva nemůže být více než 100 %.", { error: true });
    return;
  }
  if (state.discountTarget === "cart") {
    state.cartDiscount = { type, value: val };
  } else {
    const it = state.cart[state.discountTarget];
    if (it) {
      it.discount_type = type;
      it.discount_value = val;
    }
  }
  closeModal("modal-discount");
  renderCart();
}

/* ==================== PLATBA HOTOVĚ & KARTOU ==================== */

function setPayButtonsDisabled(disabled) {
  $("#btn-cash-exact").disabled = disabled;
  $("#btn-cash-confirm").disabled = disabled;
  $("#btn-card-confirm").disabled = disabled;
}

function openCashModal() {
  if (state.isSubmittingSale || state.cart.length === 0) return;
  const { finalKc } = computeCartPreview();
  state.cashTenderedStr = "";
  setPayButtonsDisabled(false);
  $("#cash-due").textContent = `${finalKc.toLocaleString("cs-CZ")} Kč`;
  $("#btn-cash-exact").textContent = `Přesně — Zaplatit ${finalKc.toLocaleString("cs-CZ")} Kč`;
  renderCashModal();
  $("#modal-cash").classList.remove("hidden");
}

function renderCashModal() {
  const { finalKc } = computeCartPreview();
  const tendered = parseInt(state.cashTenderedStr || "0", 10);
  const change = tendered - finalKc;
  $("#cash-tendered").textContent = `${tendered.toLocaleString("cs-CZ")} Kč`;
  $("#cash-change").textContent =
    tendered === 0
      ? "0 Kč"
      : change >= 0
      ? `${change.toLocaleString("cs-CZ")} Kč`
      : `chybí ${Math.abs(change).toLocaleString("cs-CZ")} Kč`;
  $("#btn-cash-confirm").disabled = state.isSubmittingSale || (tendered > 0 && tendered < finalKc);
}

async function submitSale(paymentMethod, cashTenderedKc = null) {
  if (state.isSubmittingSale || state.cart.length === 0) return;
  state.isSubmittingSale = true;
  setPayButtonsDisabled(true);
  closeModal("modal-cash");
  closeModal("modal-card");

  if (!state.cartRequestId) {
    state.cartRequestId = newRequestId();
  }

  const payload = {
    items: state.cart.map((it) => ({
      category_id: it.category_id,
      quantity: it.quantity,
      unit_price_kc: it.unit_price_kc,
      discount_type: it.discount_type,
      discount_value: it.discount_value,
    })),
    payment_method: paymentMethod,
    cart_discount_type: state.cartDiscount.type,
    cart_discount_value: state.cartDiscount.value,
    cash_tendered_kc: cashTenderedKc,
    client_request_id: state.cartRequestId,
  };

  try {
    const receipt = await api("/api/receipts", {
      method: "POST",
      body: JSON.stringify(payload),
    });

    state.cart = [];
    state.cartDiscount = { type: "none", value: 0 };
    state.cartRequestId = null;
    renderCart();

    const changeNote =
      paymentMethod === "cash" && receipt.cash_change_halere > 0
        ? ` • Vrátit: ${fmtKcWhole(receipt.cash_change_halere)}`
        : "";
    const printWarn =
      receipt.print_result?.status === "error"
        ? ` (Pozor: chyba tisku: ${receipt.print_result.error_message})`
        : "";

    showToast(`Doklad ${receipt.receipt_no} uložen${changeNote}${printWarn}`, {
      error: receipt.print_result?.status === "error",
      duration: 6500,
      actionLabel: "Náhled účtenky",
      onAction: () => openReceiptPreviewModal(receipt),
    });
  } catch (err) {
    showToast(err.message, { error: true });
  } finally {
    state.isSubmittingSale = false;
    setPayButtonsDisabled(false);
  }
}

/* ==================== NÁHLED DOKLADU / STORNO / KOPIE ==================== */

function openReceiptPreviewModal(receipt) {
  $("#preview-title").textContent = `Doklad ${receipt.receipt_no}`;
  $("#preview-paper").textContent = receipt.preview_text || "";
  const actions = $("#preview-actions");
  actions.innerHTML = "";

  const btnCopy = document.createElement("button");
  btnCopy.className = "btn-secondary";
  btnCopy.textContent = "Tisk kopie";
  btnCopy.onclick = async () => {
    try {
      const res = await api(`/api/receipts/${receipt.id}/reprint`, { method: "POST" });
      $("#preview-paper").textContent = res.preview_text;
      showToast(res.status === "error" ? `Chyba tisku: ${res.error_message}` : "Kopie připravena / vytištěna", {
        error: res.status === "error",
      });
    } catch (err) {
      showToast(err.message, { error: true });
    }
  };
  actions.appendChild(btnCopy);

  if (receipt.doc_type === "SALE" && !receipt.is_stornoed) {
    const btnStorno = document.createElement("button");
    btnStorno.className = "btn-danger";
    btnStorno.textContent = "Stornovat doklad";
    btnStorno.onclick = () => {
      closeModal("modal-preview");
      openStornoModal(receipt);
    };
    actions.appendChild(btnStorno);
  }

  const btnClose = document.createElement("button");
  btnClose.className = "btn-primary";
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
  $("#storno-reason").value = "";
  $("#modal-storno").classList.remove("hidden");
}

async function confirmStorno() {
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
      body: JSON.stringify({ reason }),
    });
    showToast(`Vystaveno storno ${storno.receipt_no}`, {
      actionLabel: "Náhled storna",
      onAction: () => openReceiptPreviewModal(storno),
    });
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
  $("#rec-summary-strip").innerHTML = `
    <div class="kpi-card"><span>Celkem tržba</span><strong>${fmtKcWhole(s.total_halere)}</strong></div>
    <div class="kpi-card"><span>Hotovost</span><strong>${fmtKcWhole(s.cash_halere)}</strong></div>
    <div class="kpi-card"><span>Karta</span><strong>${fmtKcWhole(s.card_halere)}</strong></div>
    <div class="kpi-card"><span>Prodejů / Storen</span><strong>${s.sale_count} / ${s.storno_count}</strong></div>
  `;

  const tbody = $("#receipts-tbody");
  if (!data.receipts.length) {
    tbody.innerHTML = `<tr><td colspan="7" style="text-align:center;color:var(--muted);padding:24px;">Žádné doklady za zvolené období</td></tr>`;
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
    tr.innerHTML = `
      <td><strong>${escapeHtml(r.receipt_no)}</strong></td>
      <td>${fmtTime(r.created_at_local)}</td>
      <td>${r.doc_type === "SALE" ? "Prodej" : "Storno"}</td>
      <td>${r.payment_method === "cash" ? "Hotově" : "Karta"}</td>
      <td>${escapeHtml(r.items_preview || "-")}</td>
      <td class="num">${fmtKcWhole(r.total_halere)}</td>
      <td>${statusBadge}</td>
    `;
    tr.onclick = async () => {
      const detail = await api(`/api/receipts/${r.id}`);
      openReceiptPreviewModal(detail);
    };
    tbody.appendChild(tr);
  }
}

/* ==================== UZÁVĚRKY ==================== */

async function loadReports() {
  const params = new URLSearchParams({ mode: state.reportMode });
  if (state.reportMode === "custom") {
    if ($("#rep-date-from").value) params.set("date_from", $("#rep-date-from").value);
    if ($("#rep-date-to").value) params.set("date_to", $("#rep-date-to").value);
  }
  const [summary, zList] = await Promise.all([
    api(`/api/reports/summary?${params.toString()}`),
    api("/api/reports/z"),
  ]);

  $("#rep-kpi-grid").innerHTML = `
    <div class="kpi-card"><span>Tržba (${escapeHtml(summary.period_label)})</span><strong>${fmtKcWhole(summary.total_halere)}</strong></div>
    <div class="kpi-card"><span>Hotovost</span><strong>${fmtKcWhole(summary.cash_halere)}</strong></div>
    <div class="kpi-card"><span>Platební karta</span><strong>${fmtKcWhole(summary.card_halere)}</strong></div>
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
    : `<tr><td colspan="4" style="text-align:center;color:var(--muted);">Zatím bez tržeb</td></tr>`;

  const catBody = $("#rep-cat-tbody");
  catBody.innerHTML = summary.category_summary.length
    ? summary.category_summary
        .map(
          (c) => `
          <tr>
            <td>${escapeHtml(c.category_name)}</td>
            <td>${c.vat_rate} %</td>
            <td class="num">${c.quantity}</td>
            <td class="num">${fmtKcWhole(c.total_halere)}</td>
          </tr>`
        )
        .join("")
    : `<tr><td colspan="4" style="text-align:center;color:var(--muted);">Zatím bez položek</td></tr>`;

  const zBody = $("#z-reports-tbody");
  zBody.innerHTML = "";
  if (!zList.z_reports.length) {
    zBody.innerHTML = `<tr><td colspan="5" style="text-align:center;color:var(--muted);">Zatím žádná Z-uzávěrka</td></tr>`;
  } else {
    for (const z of zList.z_reports) {
      const tr = document.createElement("tr");
      tr.innerHTML = `
        <td><strong>${escapeHtml(z.report_no)}</strong></td>
        <td>${fmtTime(z.created_at_local)}</td>
        <td class="num">${fmtKcWhole(z.cash_halere)}</td>
        <td class="num">${fmtKcWhole(z.card_halere)}</td>
        <td class="num">${fmtKcWhole(z.total_halere)}</td>
      `;
      tr.onclick = async () => {
        const detail = await api(`/api/reports/z/${z.id}`);
        openSimplePreviewModal(`Z-uzávěrka ${detail.report_no}`, detail.preview_text, async () => {
          const rep = await api(`/api/reports/z/${z.id}/reprint`, { method: "POST" });
          $("#preview-paper").textContent = rep.preview_text;
          showToast("Kopie Z-uzávěrky vytištěna / připravena");
        });
      };
      zBody.appendChild(tr);
    }
  }
}

function openSimplePreviewModal(title, text, onReprint = null) {
  $("#preview-title").textContent = title;
  $("#preview-paper").textContent = text;
  const actions = $("#preview-actions");
  actions.innerHTML = "";
  if (onReprint) {
    const b = document.createElement("button");
    b.className = "btn-secondary";
    b.textContent = "Tisk kopie";
    b.onclick = onReprint;
    actions.appendChild(b);
  }
  const close = document.createElement("button");
  close.className = "btn-primary";
  close.textContent = "Zavřít";
  close.onclick = () => closeModal("modal-preview");
  actions.appendChild(close);
  $("#modal-preview").classList.remove("hidden");
}

/* ==================== NASTAVENÍ ==================== */

async function openSettingsView() {
  if (state.settings.pin_protect_settings && !state.unlockedPin) {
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
    $("#set-shop-premise").value = s.shop_premise || "";
    $("#set-shop-address").value = s.shop_address || "";
    $("#set-shop-ico").value = s.shop_ico || "";
    $("#set-shop-dic").value = s.shop_dic || "";
    $("#set-receipt-footer").value = s.receipt_footer || "";
    $("#set-printer-mode").value = s.printer_mode || "mock";
    $("#set-printer-device").value = s.printer_device || "/dev/usb/lp0";
    $("#set-printer-codepage").value = s.printer_codepage || "cp852";
    $("#set-printer-width").value = s.printer_width || 42;
    $("#set-pin-app").checked = !!s.pin_protect_app;
    $("#set-pin-settings").checked = !!s.pin_protect_settings;
    $("#set-pin-storno").checked = !!s.pin_protect_storno;
    $("#set-pin-zreport").checked = !!s.pin_protect_zreport;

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
  } catch (err) {
    state.unlockedPin = null;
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
  const categories = $$("#settings-categories .cat-edit-row").map((row) => ({
    id: parseInt(row.dataset.catId, 10),
    name: row.querySelector(".cat-name").value.trim(),
    vat_rate: parseInt(row.querySelector(".cat-vat").value, 10),
    color: row.querySelector(".cat-color").value,
  }));

  const payload = {
    shop_name: $("#set-shop-name").value.trim(),
    shop_premise: $("#set-shop-premise").value.trim(),
    shop_address: $("#set-shop-address").value.trim(),
    shop_ico: $("#set-shop-ico").value.trim(),
    shop_dic: $("#set-shop-dic").value.trim(),
    receipt_footer: $("#set-receipt-footer").value.trim(),
    printer_mode: $("#set-printer-mode").value,
    printer_device: $("#set-printer-device").value.trim(),
    printer_codepage: $("#set-printer-codepage").value.trim(),
    printer_width: parseInt($("#set-printer-width").value || "42", 10),
    pin_protect_app: $("#set-pin-app").checked,
    pin_protect_settings: $("#set-pin-settings").checked,
    pin_protect_storno: $("#set-pin-storno").checked,
    pin_protect_zreport: $("#set-pin-zreport").checked,
    categories,
  };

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
    showToast("Nastavení uloženo");
  } catch (err) {
    showToast(err.message, { error: true });
  }
}

/* ==================== NAVIGACE & EVENTY ==================== */

function switchView(viewName) {
  $$(".nav-tab").forEach((b) => b.classList.toggle("active", b.dataset.view === viewName));
  $$(".view").forEach((v) => v.classList.toggle("active", v.id === `view-${viewName}`));
  if (viewName !== "settings") {
    state.unlockedPin = null;
  }
  if (viewName === "receipts") loadReceipts();
  if (viewName === "reports") loadReports();
  if (viewName === "settings") openSettingsView();
}

function wireEvents() {
  $$(".nav-tab").forEach((b) => (b.onclick = () => switchView(b.dataset.view)));

  // Numpad
  $$(".num-btn").forEach((b) => (b.onclick = () => handleCalcKey(b.dataset.key)));

  // Košík item akce
  $("#cart-items").addEventListener("click", (e) => {
    const btn = e.target.closest(".item-act-btn");
    if (!btn) return;
    const idx = parseInt(btn.dataset.idx, 10);
    if (btn.dataset.act === "del") {
      state.cart.splice(idx, 1);
      if (state.cart.length === 0) state.cartDiscount = { type: "none", value: 0 };
      renderCart();
    } else if (btn.dataset.act === "disc") {
      openDiscountModal(idx);
    }
  });

  $("#btn-clear-cart").onclick = () => {
    state.cart = [];
    state.cartDiscount = { type: "none", value: 0 };
    state.cartRequestId = null;
    renderCart();
  };

  $("#btn-cart-discount").onclick = () => openDiscountModal("cart");
  $("#btn-remove-cart-discount").onclick = () => {
    state.cartDiscount = { type: "none", value: 0 };
    renderCart();
  };

  // Sleva modal
  $$("#modal-discount .seg-btn").forEach((b) => {
    b.onclick = () => {
      state.discountModalType = b.dataset.dtype;
      updateDiscountModalTypeUI();
    };
  });
  $("#discount-presets").addEventListener("click", (e) => {
    const btn = e.target.closest(".preset-btn");
    if (!btn) return;
    $("#discount-input").value = btn.dataset.dval;
  });
  $("#btn-discount-apply").onclick = () => applyDiscount(false);
  $("#btn-discount-clear").onclick = () => applyDiscount(true);

  // Platba hotově
  $("#btn-pay-cash").onclick = openCashModal;
  $("#btn-cash-exact").onclick = () => {
    const { finalKc } = computeCartPreview();
    submitSale("cash", finalKc);
  };
  $$(".bill-btn[data-bill]").forEach((b) => {
    b.onclick = () => {
      state.cashTenderedStr = b.dataset.bill;
      renderCashModal();
    };
  });
  $$(".bill-btn[data-add]").forEach((b) => {
    b.onclick = () => {
      const cur = parseInt(state.cashTenderedStr || "0", 10);
      state.cashTenderedStr = String(cur + parseInt(b.dataset.add, 10));
      renderCashModal();
    };
  });
  $("#btn-cash-clear").onclick = () => {
    state.cashTenderedStr = "";
    renderCashModal();
  };
  $$(".cnum-btn").forEach((b) => {
    b.onclick = () => {
      const k = b.dataset.ckey;
      if (k === "BACK") state.cashTenderedStr = state.cashTenderedStr.slice(0, -1);
      else if (state.cashTenderedStr.length < 7) state.cashTenderedStr += k;
      renderCashModal();
    };
  });
  $("#btn-cash-confirm").onclick = () => {
    const { finalKc } = computeCartPreview();
    const tendered = parseInt(state.cashTenderedStr || "0", 10);
    submitSale("cash", tendered > 0 ? tendered : finalKc);
  };

  // Platba kartou
  $("#btn-pay-card").onclick = () => {
    if (state.isSubmittingSale || state.cart.length === 0) return;
    setPayButtonsDisabled(false);
    const { finalKc } = computeCartPreview();
    $("#card-due").textContent = `${finalKc.toLocaleString("cs-CZ")} Kč`;
    $("#modal-card").classList.remove("hidden");
  };
  $("#btn-card-confirm").onclick = () => submitSale("card", null);

  // Ruční zamknutí pokladny (při zapnutém PIN pro vstup)
  const lockBtn = $("#btn-lock-app");
  if (lockBtn) {
    lockBtn.onclick = async () => {
      sessionStorage.removeItem("pokladna_session_unlocked");
      state.unlockedPin = null;
      switchView("pos");
      await ensureAppSessionUnlocked();
    };
  }

  // Ruční šuplík
  $("#btn-manual-drawer").onclick = async () => {
    try {
      const res = await api("/api/drawer/open", { method: "POST" });
      showToast(
        res.status === "error"
          ? `Šuplík se nepodařilo otevřít: ${res.error_message}`
          : res.driver === "mock"
          ? "Šuplík (náhledový režim – impulz odeslán)"
          : "Pokladní zásuvka otevřena",
        { error: res.status === "error" }
      );
    } catch (err) {
      showToast(err.message, { error: true });
    }
  };

  // Storno potvrzení
  $("#btn-storno-confirm").onclick = confirmStorno;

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

  $("#btn-print-x").onclick = async () => {
    const params = new URLSearchParams({ mode: state.reportMode });
    if (state.reportMode === "custom") {
      if ($("#rep-date-from").value) params.set("date_from", $("#rep-date-from").value);
      if ($("#rep-date-to").value) params.set("date_to", $("#rep-date-to").value);
    }
    const res = await api(`/api/reports/x/print?${params.toString()}`, { method: "POST" });
    openSimplePreviewModal("Průběžná X-uzávěrka", res.preview_text);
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

  $("#btn-create-z").onclick = async () => {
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
      showToast(`Z-uzávěrka ${z.report_no} vytvořena`);
      openSimplePreviewModal(`Denní Z-uzávěrka ${z.report_no}`, z.preview_text);
      loadReports();
    } catch (err) {
      showToast(err.message, { error: true });
    }
  };

  // Nastavení
  $("#btn-unlock-settings").onclick = openSettingsView;
  $("#btn-save-settings").onclick = saveSettings;
  $("#btn-test-print").onclick = async () => {
    try {
      const res = await api("/api/printer/test", {
        method: "POST",
        headers: state.unlockedPin ? { "X-POS-PIN": state.unlockedPin } : {},
      });
      openSimplePreviewModal("Testovací tisk", res.preview_text);
    } catch (err) {
      showToast(err.message, { error: true });
    }
  };
  $("#btn-test-drawer").onclick = () => $("#btn-manual-drawer").click();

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

  // PIN pad & zavírání modálů
  $$(".pin-btn").forEach((b) => (b.onclick = () => handlePinKey(b.dataset.pkey)));
  $$("[data-close]").forEach((b) => (b.onclick = () => closeModal(b.dataset.close)));

  // Celá obrazovka + obnovení stránky (levý horní roh)
  const fsBtn = $("#btn-fullscreen");
  const syncFullscreenUI = () => {
    const active = !!(document.fullscreenElement || document.webkitFullscreenElement);
    fsBtn.classList.toggle("is-fullscreen", active);
    fsBtn.title = active ? "Ukončit celou obrazovku a obnovit" : "Celá obrazovka / Obnovit";
    fsBtn.querySelector(".icon-fs-enter").classList.toggle("hidden", active);
    fsBtn.querySelector(".icon-fs-exit").classList.toggle("hidden", !active);
  };
  fsBtn.onclick = async () => {
    try {
      const active = !!(document.fullscreenElement || document.webkitFullscreenElement);
      if (!active) {
        const el = document.documentElement;
        if (el.requestFullscreen) await el.requestFullscreen();
        else if (el.webkitRequestFullscreen) el.webkitRequestFullscreen();
      } else {
        if (document.exitFullscreen) await document.exitFullscreen();
        else if (document.webkitExitFullscreen) document.webkitExitFullscreen();
      }
    } catch (_) {
      // Ve Fully Kiosk Browseru je fullscreen řešen nativně, ignorujeme případnou chybu API
    }
    window.location.reload();
  };
  document.addEventListener("fullscreenchange", syncFullscreenUI);
  document.addEventListener("webkitfullscreenchange", syncFullscreenUI);
  syncFullscreenUI();
}

async function ensureAppSessionUnlocked() {
  if (!state.settings.pin_protect_app) return;
  if (sessionStorage.getItem("pokladna_session_unlocked") === "1") return;
  const pin = await askPin("Vstup do pokladny – zadejte PIN", { required: true });
  if (pin) {
    sessionStorage.setItem("pokladna_session_unlocked", "1");
  }
}

document.addEventListener("DOMContentLoaded", async () => {
  wireEvents();
  updateClock();
  setInterval(updateClock, 15000);
  try {
    await bootstrap();
    await ensureAppSessionUnlocked();
  } catch (err) {
    showToast(`Nepodařilo se načíst pokladnu: ${err.message}`, { error: true });
  }
});
