/**
 * Lokální vývojový HTTP server pro Cloudflare Worker (web-orders/src/worker.js).
 * Používá vestavěný Node.js `node:sqlite` + `node:http` (0 externích závislostí,
 * nepotřebuje workerd.exe) a spouští přímo produkční `web-orders/src/worker.js`
 * proti lokální SQLite databázi a statickým souborům v `web-orders/public/`.
 */
import http from "node:http";
import fs from "node:fs";
import path from "node:path";
import { DatabaseSync } from "node:sqlite";
import { fileURLToPath, pathToFileURL } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const projectRoot = path.resolve(__dirname, "..");
const publicDir = path.join(projectRoot, "web-orders", "public");
const workerPath = path.join(projectRoot, "web-orders", "src", "worker.js");

const bindHost = process.env.LOCAL_WEB_HOST || "127.0.0.1";
const port = Number(process.env.LOCAL_WEB_PORT || "8787");
const dbPath = process.env.LOCAL_WEB_DB_PATH || path.join(projectRoot, ".local-test", "data", "web_orders.db");
const posApiToken = process.env.POS_API_TOKEN || "local-dev-token";

fs.mkdirSync(path.dirname(dbPath), { recursive: true });
const sqlite = new DatabaseSync(dbPath);
sqlite.exec("PRAGMA journal_mode = WAL;");

function createD1Adapter(db) {
  class D1Statement {
    constructor(sql, params = []) {
      this.sql = sql;
      this.params = params;
    }
    bind(...params) {
      return new D1Statement(this.sql, params);
    }
    async first(colName) {
      const stmt = db.prepare(this.sql);
      const row = stmt.get(...this.params);
      if (!row) return null;
      return colName ? row[colName] : row;
    }
    async all() {
      const stmt = db.prepare(this.sql);
      const results = stmt.all(...this.params);
      return { success: true, results, meta: {} };
    }
    async run() {
      const stmt = db.prepare(this.sql);
      const info = stmt.run(...this.params);
      return {
        success: true,
        results: [],
        meta: {
          last_row_id: Number(info.lastInsertRowid ?? 0),
          changes: Number(info.changes ?? 0),
        },
      };
    }
  }

  return {
    prepare(sql) {
      return new D1Statement(sql);
    },
    async exec(sql) {
      db.exec(sql);
      return { count: 1, duration: 0 };
    },
    async batch(statements) {
      const out = [];
      db.exec("BEGIN");
      try {
        for (const s of statements) {
          out.push(await s.run());
        }
        db.exec("COMMIT");
      } catch (err) {
        db.exec("ROLLBACK");
        throw err;
      }
      return out;
    },
  };
}

const MIME_TYPES = {
  ".html": "text/html; charset=utf-8",
  ".css": "text/css; charset=utf-8",
  ".js": "application/javascript; charset=utf-8",
  ".mjs": "application/javascript; charset=utf-8",
  ".json": "application/json; charset=utf-8",
  ".png": "image/png",
  ".jpg": "image/jpeg",
  ".jpeg": "image/jpeg",
  ".webp": "image/webp",
  ".svg": "image/svg+xml",
  ".ico": "image/x-icon",
  ".woff2": "font/woff2",
  ".ttf": "font/ttf",
};

function createAssetsAdapter(rootDir) {
  return {
    async fetch(request) {
      const url = new URL(request.url);
      let reqPath = decodeURIComponent(url.pathname);
      if (reqPath === "/" || reqPath === "") reqPath = "/index.html";
      const safePath = path.normalize(reqPath).replace(/^(\.\.[/\\])+/, "");
      let filePath = path.join(rootDir, safePath);
      if (!filePath.startsWith(rootDir)) {
        return new Response("Forbidden", { status: 403 });
      }
      if (fs.existsSync(filePath) && fs.statSync(filePath).isDirectory()) {
        filePath = path.join(filePath, "index.html");
      }
      if (!fs.existsSync(filePath)) {
        return new Response("Not Found", { status: 404 });
      }
      const ext = path.extname(filePath).toLowerCase();
      const body = fs.readFileSync(filePath);
      return new Response(body, {
        status: 200,
        headers: {
          "Content-Type": MIME_TYPES[ext] || "application/octet-stream",
          "Cache-Control": "no-cache",
        },
      });
    },
  };
}

const env = {
  DB: createD1Adapter(sqlite),
  ASSETS: createAssetsAdapter(publicDir),
  POS_API_TOKEN: posApiToken,
};

const { default: worker } = await import(pathToFileURL(workerPath).href);

const server = http.createServer(async (req, res) => {
  try {
    const chunks = [];
    for await (const chunk of req) chunks.push(chunk);
    const rawBody = Buffer.concat(chunks);

    const origin = `http://${req.headers.host || `${bindHost}:${port}`}`;
    const headers = new Headers();
    for (const [k, v] of Object.entries(req.headers)) {
      if (v !== undefined) headers.set(k, Array.isArray(v) ? v.join(", ") : v);
    }

    const method = req.method || "GET";
    const init = { method, headers };
    if (!["GET", "HEAD"].includes(method.toUpperCase()) && rawBody.length > 0) {
      init.body = rawBody;
    }

    const webReq = new Request(new URL(req.url || "/", origin), init);
    const webRes = await worker.fetch(webReq, env);

    res.statusCode = webRes.status;
    webRes.headers.forEach((value, key) => {
      res.setHeader(key, value);
    });
    const arrBuf = await webRes.arrayBuffer();
    res.end(Buffer.from(arrBuf));
  } catch (err) {
    console.error("[local-worker] Error:", err);
    res.statusCode = 500;
    res.setHeader("Content-Type", "application/json; charset=utf-8");
    res.end(JSON.stringify({ error: String(err) }));
  }
});

server.listen(port, bindHost, () => {
  console.log(`[local-worker] Web objednavek bezi na http://${bindHost}:${port} (DB: ${dbPath})`);
});
