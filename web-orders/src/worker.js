/**
 * Cloudflare Worker: Online objednávkový systém pro květinářství (PoC / Beta).
 * Obsluhuje veřejný web (ASSETS) + REST API nad D1 databází (binding DB)
 * a synchronizační API pro lokální pokladnu (secret POS_API_TOKEN).
 */

const CATALOG = {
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
    { code: "zone1", label: "Pásmo 1 – město a nejbližší okolí (vzor)", price_kc: 100 },
    { code: "zone2", label: "Pásmo 2 – okolí do 10 km (vzor)", price_kc: 200 },
    { code: "zone3", label: "Pásmo 3 – okolí do 20 km (vzor)", price_kc: 350 },
  ],
};

const BUSY_META = {
  calm: {
    level: "calm",
    label: "Klidný provoz",
    response_text: "obvykle do 30 minut",
    badge_text: "Klidný provoz — reakce obvykle do 30 min",
  },
  normal: {
    level: "normal",
    label: "Běžný provoz",
    response_text: "obvykle do 1 hodiny",
    badge_text: "Běžný provoz — reakce obvykle do 1 hod",
  },
  peak: {
    level: "peak",
    label: "Velký nápor / špička",
    response_text: "vzhledem k frontě na prodejně až do 3 hodin",
    badge_text: "Velký provoz na prodejně — reakce může trvat až 3 hod",
  },
};

let schemaInitialized = false;

async function ensureSchema(db) {
  if (schemaInitialized) return;
  await db.batch([
    db.prepare(`
      CREATE TABLE IF NOT EXISTS shop_status (
        id INTEGER PRIMARY KEY CHECK (id = 1),
        busy_level TEXT NOT NULL DEFAULT 'normal',
        updated_at TEXT NOT NULL
      )
    `),
    db.prepare(`
      CREATE TABLE IF NOT EXISTS orders (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        order_code TEXT NOT NULL UNIQUE,
        bouquet_type TEXT NOT NULL,
        bouquet_label TEXT NOT NULL,
        size_code TEXT NOT NULL,
        size_label TEXT NOT NULL,
        size_dims TEXT NOT NULL DEFAULT '',
        color_code TEXT NOT NULL,
        color_label TEXT NOT NULL,
        bouquet_price_kc INTEGER NOT NULL,
        delivery_type TEXT NOT NULL DEFAULT 'pickup',
        delivery_zone TEXT,
        delivery_zone_label TEXT,
        delivery_price_kc INTEGER NOT NULL DEFAULT 0,
        delivery_address TEXT,
        total_price_kc INTEGER NOT NULL,
        pickup_date TEXT NOT NULL,
        pickup_time TEXT NOT NULL,
        customer_name TEXT NOT NULL,
        customer_phone TEXT NOT NULL,
        customer_email TEXT NOT NULL,
        note TEXT NOT NULL DEFAULT '',
        busy_level_at_order TEXT NOT NULL DEFAULT 'normal',
        response_estimate_text TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'NEW',
        staff_comment TEXT NOT NULL DEFAULT '',
        created_at_utc TEXT NOT NULL,
        updated_at_utc TEXT NOT NULL
      )
    `),
    db.prepare(`
      INSERT OR IGNORE INTO shop_status (id, busy_level, updated_at)
      VALUES (1, 'normal', datetime('now'))
    `),
  ]);
  schemaInitialized = true;
}

function getPragueTimeInfo(now = new Date()) {
  const parts = new Intl.DateTimeFormat("en-GB", {
    timeZone: "Europe/Prague",
    weekday: "short",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  }).formatToParts(now);

  const map = {};
  for (const p of parts) {
    if (p.type !== "literal") map[p.type] = p.value;
  }
  const weekday = map.weekday; // Mon, Tue, Wed, Thu, Fri, Sat, Sun
  const hour = Number(map.hour);
  const minute = Number(map.minute);
  const mins = hour * 60 + minute;

  let isOpen = false;
  if (["Mon", "Tue", "Wed", "Thu", "Fri"].includes(weekday)) {
    isOpen = mins >= 8 * 60 && mins < 17 * 60;
  } else if (weekday === "Sat") {
    isOpen = mins >= 8 * 60 && mins < 11 * 60;
  }

  return {
    is_open: isOpen,
    weekday,
    local_date: `${map.year}-${map.month}-${map.day}`,
    local_time: `${map.hour}:${map.minute}`,
    opening_hours_text: "Po–Pá 8:00–17:00, So 8:00–11:00 (Ne zavřeno)",
  };
}

function jsonResponse(data, status = 200) {
  return new Response(JSON.stringify(data), {
    status,
    headers: {
      "Content-Type": "application/json; charset=utf-8",
      "Cache-Control": "no-store",
    },
  });
}

function checkPosAuth(request, env) {
  const expected = (env.POS_API_TOKEN || "").trim();
  if (!expected) {
    return { ok: false, status: 503, error: "POS_API_TOKEN není na serveru nastaven." };
  }
  const auth = request.headers.get("Authorization") || "";
  const token = auth.startsWith("Bearer ") ? auth.slice(7).trim() : "";
  if (!token || token !== expected) {
    return { ok: false, status: 401, error: "Neplatný přístupový token pokladny." };
  }
  return { ok: true };
}

function cleanStr(val, maxLen = 200) {
  return String(val ?? "").trim().slice(0, maxLen);
}

async function getBusyLevel(db) {
  const row = await db.prepare("SELECT busy_level, updated_at FROM shop_status WHERE id = 1").first();
  const level = row && BUSY_META[row.busy_level] ? row.busy_level : "normal";
  return { level, updated_at: row?.updated_at || new Date().toISOString() };
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    const path = url.pathname;

    if (!path.startsWith("/api/")) {
      return env.ASSETS.fetch(request);
    }

    if (!env.DB) {
      return jsonResponse(
        {
          error:
            "Databáze D1 (binding DB) zatím není připojená k Workeru. Přidejte ji v Cloudflare Workers → Settings → Bindings.",
        },
        503
      );
    }

    try {
      await ensureSchema(env.DB);
    } catch (err) {
      return jsonResponse({ error: `Chyba inicializace D1 databáze: ${err.message}` }, 500);
    }

    // 1. Health check
    if (path === "/api/health" && request.method === "GET") {
      return jsonResponse({ ok: true, service: "kvetinarstvi-objednavky-beta" });
    }

    // 2. Veřejný stav provozu + katalog
    if (path === "/api/status" && request.method === "GET") {
      const timeInfo = getPragueTimeInfo();
      const busy = await getBusyLevel(env.DB);
      const meta = BUSY_META[busy.level];
      const estimateText = timeInfo.is_open
        ? meta.response_text
        : "hned po otevření prodejny (Po–Pá 8–17, So 8–11)";
      return jsonResponse({
        ...timeInfo,
        busy_level: busy.level,
        busy_updated_at: busy.updated_at,
        busy_label: meta.label,
        response_estimate_text: estimateText,
        badge_text: timeInfo.is_open
          ? meta.badge_text
          : "Právě máme zavřeno — objednávku přijmeme do fronty a ozveme se po otevření",
        catalog: CATALOG,
      });
    }

    // 3. Odeslání nové objednávky z webu
    if (path === "/api/orders" && request.method === "POST") {
      let body;
      try {
        body = await request.json();
      } catch {
        return jsonResponse({ error: "Neplatný formát požadavku." }, 400);
      }

      // Honeypot proti spam botům
      if (cleanStr(body.website, 100) !== "") {
        return jsonResponse({ error: "Požadavek byl vyhodnocen jako spam." }, 400);
      }

      const bouquet = CATALOG.bouquets.find((b) => b.code === body.bouquet_type);
      const size = CATALOG.sizes.find((s) => s.code === body.size_code);
      const color = CATALOG.colors.find((c) => c.code === body.color_code);
      if (!bouquet || !size || !color) {
        return jsonResponse({ error: "Vyberte prosím platný druh vazby, velikost a barvu." }, 400);
      }

      const deliveryType = body.delivery_type === "delivery" ? "delivery" : "pickup";
      let deliveryZone = null;
      let deliveryZoneLabel = "";
      let deliveryPriceKc = 0;
      let deliveryAddress = "";

      if (deliveryType === "delivery") {
        const z = CATALOG.delivery_zones.find((item) => item.code === body.delivery_zone);
        if (!z) {
          return jsonResponse({ error: "Vyberte prosím rozvozové pásmo." }, 400);
        }
        deliveryZone = z.code;
        deliveryZoneLabel = z.label;
        deliveryPriceKc = z.price_kc;
        deliveryAddress = cleanStr(body.delivery_address, 240);
        if (deliveryAddress.length < 5) {
          return jsonResponse({ error: "Vyplňte prosím adresu pro rozvoz." }, 400);
        }
      }

      const pickupDate = cleanStr(body.pickup_date, 20);
      const pickupTime = cleanStr(body.pickup_time, 20);
      const customerName = cleanStr(body.customer_name, 100);
      const customerPhone = cleanStr(body.customer_phone, 40);
      const customerEmail = cleanStr(body.customer_email, 160);
      const note = cleanStr(body.note, 500);

      if (!/^\d{4}-\d{2}-\d{2}$/.test(pickupDate)) {
        return jsonResponse({ error: "Vyberte prosím platné datum vyzvednutí / doručení." }, 400);
      }
      if (!pickupTime) {
        return jsonResponse({ error: "Vyplňte prosím přibližný čas." }, 400);
      }
      if (customerName.length < 2) {
        return jsonResponse({ error: "Vyplňte prosím své jméno." }, 400);
      }
      if (customerPhone.replace(/\D/g, "").length < 9) {
        return jsonResponse({ error: "Vyplňte prosím platné telefonní číslo." }, 400);
      }
      if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(customerEmail)) {
        return jsonResponse({ error: "Vyplňte prosím platnou e-mailovou adresu." }, 400);
      }

      const timeInfo = getPragueTimeInfo();
      const busy = await getBusyLevel(env.DB);
      const meta = BUSY_META[busy.level];
      const estimateText = timeInfo.is_open
        ? meta.response_text
        : "hned po otevření prodejny (Po–Pá 8–17, So 8–11)";

      const totalPriceKc = size.price_kc + deliveryPriceKc;
      const nowIso = new Date().toISOString();
      const tempCode = `TMP-${crypto.randomUUID().slice(0, 8)}`;

      const ins = await env.DB.prepare(`
        INSERT INTO orders (
          order_code, bouquet_type, bouquet_label, size_code, size_label, size_dims,
          color_code, color_label, bouquet_price_kc,
          delivery_type, delivery_zone, delivery_zone_label, delivery_price_kc, delivery_address,
          total_price_kc, pickup_date, pickup_time,
          customer_name, customer_phone, customer_email, note,
          busy_level_at_order, response_estimate_text, status, staff_comment,
          created_at_utc, updated_at_utc
        ) VALUES (
          ?, ?, ?, ?, ?, ?,
          ?, ?, ?,
          ?, ?, ?, ?, ?,
          ?, ?, ?,
          ?, ?, ?, ?,
          ?, ?, 'NEW', '',
          ?, ?
        )
      `)
        .bind(
          tempCode,
          bouquet.code,
          bouquet.label,
          size.code,
          size.label,
          size.dims,
          color.code,
          color.label,
          size.price_kc,
          deliveryType,
          deliveryZone,
          deliveryZoneLabel,
          deliveryPriceKc,
          deliveryAddress,
          totalPriceKc,
          pickupDate,
          pickupTime,
          customerName,
          customerPhone,
          customerEmail,
          note,
          busy.level,
          estimateText,
          nowIso,
          nowIso
        )
        .run();

      const newId = Number(ins.meta?.last_row_id || 0);
      const orderCode = `OBJ-${String(newId).padStart(3, "0")}`;
      await env.DB.prepare("UPDATE orders SET order_code = ? WHERE id = ?")
        .bind(orderCode, newId)
        .run();

      const created = await env.DB.prepare("SELECT * FROM orders WHERE id = ?").bind(newId).first();
      return jsonResponse(
        {
          ok: true,
          order: created,
          is_open: timeInfo.is_open,
          response_estimate_text: estimateText,
        },
        201
      );
    }

    // 4. POS API — stažení objednávek pro pokladnu
    if (path === "/api/pos/orders" && request.method === "GET") {
      const auth = checkPosAuth(request, env);
      if (!auth.ok) return jsonResponse({ error: auth.error }, auth.status);

      const limit = Math.min(200, Math.max(1, Number(url.searchParams.get("limit") || 100)));
      const rows = await env.DB.prepare(
        "SELECT * FROM orders ORDER BY id DESC LIMIT ?"
      )
        .bind(limit)
        .all();
      const busy = await getBusyLevel(env.DB);
      return jsonResponse({
        ok: true,
        busy_level: busy.level,
        orders: rows.results || [],
      });
    }

    // 5. POS API — změna stavu objednávky z pokladny
    const statusMatch = path.match(/^\/api\/pos\/orders\/([A-Za-z0-9_-]+)\/status$/);
    if (statusMatch && request.method === "POST") {
      const auth = checkPosAuth(request, env);
      if (!auth.ok) return jsonResponse({ error: auth.error }, auth.status);

      const orderCode = statusMatch[1];
      let body;
      try {
        body = await request.json();
      } catch {
        return jsonResponse({ error: "Neplatný JSON." }, 400);
      }

      const newStatus = String(body.status || "").toUpperCase();
      if (!["NEW", "ACCEPTED", "REJECTED", "COMPLETED"].includes(newStatus)) {
        return jsonResponse({ error: "Neplatný stav objednávky." }, 400);
      }
      const comment = cleanStr(body.staff_comment, 400);
      const nowIso = new Date().toISOString();

      const res = await env.DB.prepare(
        "UPDATE orders SET status = ?, staff_comment = ?, updated_at_utc = ? WHERE order_code = ?"
      )
        .bind(newStatus, comment, nowIso, orderCode)
        .run();

      if (!res.meta?.changes) {
        return jsonResponse({ error: "Objednávka nenalezena." }, 404);
      }
      const updated = await env.DB.prepare("SELECT * FROM orders WHERE order_code = ?")
        .bind(orderCode)
        .first();
      return jsonResponse({ ok: true, order: updated });
    }

    // 6. POS API — změna vytížení prodejny z pokladny
    if (path === "/api/pos/busy" && request.method === "POST") {
      const auth = checkPosAuth(request, env);
      if (!auth.ok) return jsonResponse({ error: auth.error }, auth.status);

      let body;
      try {
        body = await request.json();
      } catch {
        return jsonResponse({ error: "Neplatný JSON." }, 400);
      }
      const level = String(body.busy_level || "");
      if (!BUSY_META[level]) {
        return jsonResponse({ error: "Neplatná úroveň vytížení (calm | normal | peak)." }, 400);
      }
      const nowIso = new Date().toISOString();
      await env.DB.prepare(
        "UPDATE shop_status SET busy_level = ?, updated_at = ? WHERE id = 1"
      )
        .bind(level, nowIso)
        .run();

      return jsonResponse({ ok: true, busy_level: level, updated_at: nowIso });
    }

    return jsonResponse({ error: "Neznámý API endpoint." }, 404);
  },
};
