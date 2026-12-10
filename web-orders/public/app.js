(() => {
  const DEFAULT_CATALOG = {
    bouquets: [
      {
        code: "kulata",
        label: "Kulatá kytice",
        short: "Klasická bohatá kytice vázaná dokulata z čerstvých sezónních květin.",
        image: "/images/kulata.jpg",
      },
      {
        code: "jednostranna",
        label: "Jednostranná kytice",
        short: "Výpravná vyšší kytice vázaná čelně, ideální pro slavnostní předání.",
        image: "/images/jednostranna.jpg",
      },
      {
        code: "nastul",
        label: "Vazba na stůl",
        short: "Nízké aranžmá do nádoby / vypichovaná vazba přímo na slavnostní stůl.",
        image: "/images/nastul.jpg",
      },
    ],
    sizes: [
      { code: "S", label: "Malá (S)", price_kc: 300, dims: "cca 20–25 cm" },
      { code: "M", label: "Střední (M)", price_kc: 600, dims: "cca 30–35 cm" },
      { code: "L", label: "Velká (L)", price_kc: 1000, dims: "cca 40–45 cm" },
    ],
    colors: [
      {
        code: "bila",
        label: "Bílá & zelená",
        desc: "Čistá, jemná a nadčasová elegance",
        swatches: ["#f8fafc", "#d9e7dc", "#4b7f52"],
      },
      {
        code: "ruzova",
        label: "Růžová & pastel",
        desc: "Romantické jemné tóny růžové, krémové a meruňkové",
        swatches: ["#fce7f3", "#f472b6", "#fbbf9a"],
      },
      {
        code: "pestra",
        label: "Pestrá & sezónní",
        desc: "Veselá kombinace toho nejčerstvějšího, co dnes máme",
        swatches: ["#f59e0b", "#e11d48", "#8b5cf6"],
      },
    ],
    delivery_zones: [
      { code: "zone1", label: "Pásmo 1 – město a okolí", price_kc: 100 },
      { code: "zone2", label: "Pásmo 2 – do 10 km", price_kc: 200 },
      { code: "zone3", label: "Pásmo 3 – do 20 km", price_kc: 350 },
    ],
  };

  const state = {
    catalog: DEFAULT_CATALOG,
    bouquet_type: "kulata",
    size_code: "M",
    color_code: "ruzova",
    delivery_type: "pickup",
    delivery_zone: "zone1",
    statusInfo: null,
  };

  const $ = (id) => document.getElementById(id);

  function fmtKc(kc) {
    return `${Number(kc || 0).toLocaleString("cs-CZ")} Kč`;
  }

  function escapeHtml(s) {
    return String(s ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function setDefaultDate(todayIso) {
    const inp = $("inp-date");
    const base = todayIso || new Date().toISOString().slice(0, 10);
    inp.min = base;
    if (!inp.value) {
      inp.value = base;
    }
  }

  function renderBouquets() {
    const grid = $("bouquet-grid");
    grid.innerHTML = state.catalog.bouquets
      .map(
        (b) => `
      <button type="button" class="bouquet-card ${state.bouquet_type === b.code ? "selected" : ""}" data-bouquet="${b.code}">
        <div class="bouquet-img-wrap">
          <img src="${b.image}" alt="${escapeHtml(b.label)}" loading="lazy" />
          <span class="vzor-tag">Ilustrační vzor</span>
        </div>
        <div class="bouquet-body">
          <strong>${escapeHtml(b.label)}</strong>
          <p>${escapeHtml(b.short)}</p>
        </div>
      </button>`
      )
      .join("");

    grid.querySelectorAll("[data-bouquet]").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.bouquet_type = btn.dataset.bouquet;
        renderBouquets();
        updateSummary();
      });
    });
  }

  function renderSizes() {
    const grid = $("size-grid");
    grid.innerHTML = state.catalog.sizes
      .map(
        (s) => `
      <button type="button" class="choice-tile ${state.size_code === s.code ? "selected" : ""}" data-size="${s.code}">
        <div class="choice-top">
          <strong>${escapeHtml(s.label)}</strong>
          <span class="choice-price">${fmtKc(s.price_kc)}</span>
        </div>
        <span class="choice-meta">Orientační rozměr: ${escapeHtml(s.dims)}</span>
      </button>`
      )
      .join("");

    grid.querySelectorAll("[data-size]").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.size_code = btn.dataset.size;
        renderSizes();
        updateSummary();
      });
    });
  }

  function renderColors() {
    const grid = $("color-grid");
    grid.innerHTML = state.catalog.colors
      .map(
        (c) => `
      <button type="button" class="choice-tile ${state.color_code === c.code ? "selected" : ""}" data-color="${c.code}">
        <div class="swatches">
          ${(c.swatches || []).map((hex) => `<span class="swatch" style="background:${hex}"></span>`).join("")}
        </div>
        <strong>${escapeHtml(c.label)}</strong>
        <span class="choice-meta">${escapeHtml(c.desc)}</span>
      </button>`
      )
      .join("");

    grid.querySelectorAll("[data-color]").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.color_code = btn.dataset.color;
        renderColors();
        updateSummary();
      });
    });
  }

  function renderZones() {
    const grid = $("zone-grid");
    grid.innerHTML = state.catalog.delivery_zones
      .map(
        (z) => `
      <button type="button" class="choice-tile ${state.delivery_zone === z.code ? "selected" : ""}" data-zone="${z.code}">
        <div class="choice-top">
          <strong>${escapeHtml(z.label)}</strong>
        </div>
        <span class="choice-price">+${fmtKc(z.price_kc)}</span>
      </button>`
      )
      .join("");

    grid.querySelectorAll("[data-zone]").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.delivery_zone = btn.dataset.zone;
        renderZones();
        updateSummary();
      });
    });
  }

  function updateSummary() {
    const b = state.catalog.bouquets.find((x) => x.code === state.bouquet_type) || state.catalog.bouquets[0];
    const s = state.catalog.sizes.find((x) => x.code === state.size_code) || state.catalog.sizes[1];
    const c = state.catalog.colors.find((x) => x.code === state.color_code) || state.catalog.colors[0];
    const z = state.catalog.delivery_zones.find((x) => x.code === state.delivery_zone) || state.catalog.delivery_zones[0];

    const deliveryPrice = state.delivery_type === "delivery" ? z.price_kc : 0;
    const total = s.price_kc + deliveryPrice;

    $("sum-title").textContent = `${b.label} · ${s.label} · ${c.label}`;
    $("sum-sub").textContent =
      state.delivery_type === "delivery"
        ? `Rozvoz (${z.label}, +${fmtKc(z.price_kc)}) · Rozměr ${s.dims}`
        : `Osobní vyzvednutí na prodejně (zdarma) · Rozměr ${s.dims}`;
    $("sum-price").textContent = fmtKc(total);
  }

  function renderStatusBanner(info) {
    const banner = $("status-banner");
    banner.classList.remove("status-calm", "status-normal", "status-peak", "status-closed");
    if (!info.is_open) {
      banner.classList.add("status-closed");
      $("status-title").textContent = "Mimo otevírací dobu — objednávku zařadíme do fronty";
      $("status-sub").textContent =
        "Obsluha je na prodejně Po–Pá 8:00–17:00 a So 8:00–11:00. Ozveme se hned po otevření.";
      return;
    }
    const lvl = info.busy_level || "normal";
    banner.classList.add(`status-${lvl}`);
    $("status-title").textContent = info.badge_text || "Prodejna je otevřena";
    $("status-sub").textContent =
      "Objednávku v prodejně ručně potvrzujeme. Pokud je zrovna fronta, může reakce chvilku trvat.";
  }

  async function loadStatus() {
    try {
      const res = await fetch("/api/status", { cache: "no-store" });
      if (!res.ok) throw new Error("status failed");
      const data = await res.json();
      state.statusInfo = data;
      if (data.catalog) {
        state.catalog = data.catalog;
        renderBouquets();
        renderSizes();
        renderColors();
        renderZones();
        updateSummary();
      }
      renderStatusBanner(data);
      setDefaultDate(data.local_date);
    } catch {
      $("status-title").textContent = "Otevírací doba: Po–Pá 8:00–17:00, So 8:00–11:00";
      setDefaultDate();
    }
  }

  function showError(msg) {
    const box = $("form-error");
    if (!msg) {
      box.classList.add("hidden");
      box.textContent = "";
      return;
    }
    box.textContent = msg;
    box.classList.remove("hidden");
  }

  function showSuccess(data) {
    const ord = data.order;
    $("order-form").classList.add("hidden");
    $("order-success").classList.remove("hidden");
    $("ok-code").textContent = ord.order_code;
    $("ok-email").textContent = ord.customer_email;
    $("ok-estimate").textContent = `Očekávaná doba reakce našeho květinářství: ${data.response_estimate_text || ord.response_estimate_text}.`;

    const rows = [
      ["Vazba", `${ord.bouquet_label} (${ord.size_label}, ${ord.size_dims})`],
      ["Barevné ladění", ord.color_label],
      [
        "Předání",
        ord.delivery_type === "delivery"
          ? `Rozvoz – ${ord.delivery_zone_label} (${ord.delivery_address})`
          : "Osobní vyzvednutí na prodejně",
      ],
      ["Termín", `${ord.pickup_date} kolem ${ord.pickup_time}`],
      ["Kontakt", `${ord.customer_name} · ${ord.customer_phone}`],
    ];
    if (ord.note) rows.push(["Poznámka", ord.note]);
    rows.push(["Orientační cena celkem", fmtKc(ord.total_price_kc)]);

    $("ok-summary").innerHTML = rows
      .map(([k, v]) => `<div class="ok-row"><span>${escapeHtml(k)}</span><span>${escapeHtml(v)}</span></div>`)
      .join("");
    window.scrollTo({ top: 0, behavior: "smooth" });
  }

  function initEvents() {
    document.querySelectorAll("[data-delivery]").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.delivery_type = btn.dataset.delivery;
        document.querySelectorAll("[data-delivery]").forEach((b) =>
          b.classList.toggle("active", b.dataset.delivery === state.delivery_type)
        );
        $("delivery-fields").classList.toggle("hidden", state.delivery_type !== "delivery");
        updateSummary();
      });
    });

    $("order-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      showError("");
      const btn = $("btn-submit");
      btn.disabled = true;
      btn.textContent = "Odesílám objednávku…";

      const payload = {
        bouquet_type: state.bouquet_type,
        size_code: state.size_code,
        color_code: state.color_code,
        delivery_type: state.delivery_type,
        delivery_zone: state.delivery_type === "delivery" ? state.delivery_zone : null,
        delivery_address: state.delivery_type === "delivery" ? $("inp-address").value.trim() : "",
        pickup_date: $("inp-date").value,
        pickup_time: $("inp-time").value,
        customer_name: $("inp-name").value.trim(),
        customer_phone: $("inp-phone").value.trim(),
        customer_email: $("inp-email").value.trim(),
        note: $("inp-note").value.trim(),
        website: $("inp-website").value.trim(),
      };

      try {
        const res = await fetch("/api/orders", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        });
        const data = await res.json();
        if (!res.ok) {
          showError(data.error || "Nepodařilo se odeslat objednávku. Zkontrolujte prosím vyplněné údaje.");
          return;
        }
        showSuccess(data);
      } catch {
        showError("Nepodařilo se spojit se serverem. Zkuste to prosím za chvilku znovu.");
      } finally {
        btn.disabled = false;
        btn.textContent = "Odeslat nezávaznou objednávku";
      }
    });

    $("btn-new-order").addEventListener("click", () => {
      $("order-form").reset();
      setDefaultDate(state.statusInfo?.local_date);
      $("order-success").classList.add("hidden");
      $("order-form").classList.remove("hidden");
      updateSummary();
      window.scrollTo({ top: 0, behavior: "smooth" });
    });
  }

  renderBouquets();
  renderSizes();
  renderColors();
  renderZones();
  updateSummary();
  setDefaultDate();
  initEvents();
  loadStatus();
})();
