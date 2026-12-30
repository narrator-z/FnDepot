#!/usr/bin/env node
// Agents Anywhere 轻量反向代理（仅 Node 内置模块，无第三方依赖）
// 1) 按路径分发到 web / control / router，支持多端口监听；
// 2) 跨 origin 会话同步：同一实例的多个入口共享同一登录态与浏览器客户端身份（配对统一），
//    地址栏保持用户访问的原始 origin，不做 302 跳转。
import http from "node:http";
import https from "node:https";
import net from "node:net";
import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";

const etcDir = process.env.TRIM_PKGETC || path.join(import.meta.dirname, "..", "etc");
const cfg = JSON.parse(fs.readFileSync(path.join(etcDir, "proxy.json"), "utf8"));
const allowedOrigins = new Set(Array.isArray(cfg.allowedOrigins) ? cfg.allowedOrigins : []);
const tickets = new Map(); // one-time, <=30s, in-memory only
const TICKET_TTL_MS = 30_000;
const SYNC_CONFIG_PATH = "/__aa/sync/config";
const SYNC_TICKET_PATH = "/__aa/sync/ticket";
const SYNC_EXCHANGE_PATH = "/__aa/sync/exchange";

function pruneTickets() {
  const now = Date.now();
  for (const [k, v] of tickets) if (v.expiresAt <= now) tickets.delete(k);
}

function originOfHost(host, proto) {
  if (!host) return "";
  const raw = String(host).trim();
  let hostname, port;
  if (raw.startsWith("[")) {
    const idx = raw.indexOf("]");
    hostname = raw.slice(1, idx);
    port = raw.slice(idx + 2).replace(/^:/, "");
  } else {
    const parts = raw.split(":");
    hostname = parts[0];
    port = parts[1] || "";
  }
  const h = hostname.includes(":") ? "[" + hostname + "]" : hostname;
  const p = port || (proto === "https" ? "443" : "80");
  const d = proto === "https" ? "443" : "80";
  return proto + "://" + h + (p === d ? "" : ":" + p);
}

function requestOrigin(req) {
  const proto = String(req.headers["x-forwarded-proto"] || (cfg.tlsMode === "http" ? "http" : "https"))
    .split(",")[0].trim();
  const host = String(req.headers["x-forwarded-host"] || req.headers.host || "").split(",")[0].trim();
  return originOfHost(host, proto);
}

function readBody(req, maxBytes = 64 * 1024) {
  return new Promise((resolve, reject) => {
    let size = 0;
    const chunks = [];
    req.on("data", (c) => {
      size += c.length;
      if (size > maxBytes) { reject(new Error("payload too large")); req.destroy(); return; }
      chunks.push(c);
    });
    req.on("end", () => resolve(Buffer.concat(chunks).toString("utf8")));
    req.on("error", reject);
  });
}

function sendJson(res, status, obj, extra = {}) {
  const body = JSON.stringify(obj);
  res.writeHead(status, Object.assign({
    "Content-Type": "application/json; charset=utf-8",
    "Content-Length": Buffer.byteLength(body),
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
  }, extra));
  res.end(body);
}

function sendText(res, status, text) {
  res.writeHead(status, { "Content-Type": "text/plain; charset=utf-8", "Content-Length": Buffer.byteLength(text) });
  res.end(text);
}

function controlGet(path, token) {
  return new Promise((resolve) => {
    const r = http.request(
      { host: "127.0.0.1", port: cfg.controlPort, method: "GET", path,
        headers: token ? { Authorization: "Bearer " + token } : {} },
      (up) => {
        let body = "";
        up.setEncoding("utf8");
        up.on("data", (d) => { body += d; if (body.length > 512 * 1024) up.destroy(); });
        up.on("end", () => {
          try { resolve({ status: up.statusCode || 0, json: JSON.parse(body) }); }
          catch { resolve({ status: up.statusCode || 0, json: null }); }
        });
      },
    );
    r.setTimeout(6000, () => r.destroy());
    r.on("error", () => resolve({ status: 0, json: null }));
    r.end();
  });
}

function safeJsonScript(value) {
  return JSON.stringify(value).replace(/</g, "\\u003c").replace(/>/g, "\\u003e").replace(/&/g, "\\u0026");
}

// 在所有入口的页面里注入同步脚本：读取本 origin 的会话与客户端身份，
// 向其它允许入口签发一次性 ticket 并静默写入其 IndexedDB。
const BOOTSTRAP = String.raw`<script id="aa-origin-sync">
(async function () {
  function cfg() { return fetch('/__aa/sync/config', { cache: 'no-store' }).then(function (r) { return r.json(); }); }
  function openDb() {
    return new Promise(function (res, rej) {
      var q = indexedDB.open('aa-v3-vault', 2);
      q.onupgradeneeded = function () {
        var stores = ['meta','account_sessions','device_trust','session_cache','assistant_conversations','assistant_keys','assistant_vfs','account_providers'];
        for (var i = 0; i < stores.length; i++) if (!q.result.objectStoreNames.contains(stores[i])) q.result.createObjectStore(stores[i]);
      };
      q.onsuccess = function () { res(q.result); };
      q.onerror = function () { rej(q.error); };
    });
  }
  function get(db, store, key) {
    return new Promise(function (res, rej) {
      var r = db.transaction(store, 'readonly').objectStore(store).get(key);
      r.onsuccess = function () { res(r.result); }; r.onerror = function () { rej(r.error); };
    });
  }
  async function broadcast() {
    try {
      var c = await cfg();
      if (!c.sync || !c.allowedOrigins || c.allowedOrigins.length < 2) return;
      var db = await openDb();
      var active = await get(db, 'meta', 'active_account_id');
      var session = active ? await get(db, 'account_sessions', active) : null;
      if (!session || !session.accessToken) return;
      var me = await fetch('/api/control/auth/me', { headers: { Authorization: 'Bearer ' + session.accessToken }, cache: 'no-store' });
      if (me.status === 401 || me.status === 403) {
        var tx = db.transaction(['account_sessions', 'meta'], 'readwrite');
        tx.objectStore('account_sessions').delete(active);
        tx.objectStore('meta').delete('active_account_id');
        return;
      }
      if (!me.ok) return;
      var identity = await get(db, 'meta', 'client_identity');
      var stamp = (session.loginEpoch || '') + ':' + String(session.accessToken).slice(0, 12);
      for (var i = 0; i < c.allowedOrigins.length; i++) {
        var origin = c.allowedOrigins[i];
        if (origin === location.origin) continue;
        var flag = 'aa.sync.sent.' + btoa(origin).replace(/[^a-zA-Z0-9]/g, '');
        try {
          var last = localStorage.getItem(flag);
          if (last && last.indexOf(stamp) === 0 && Date.now() - Number(last.split('|')[1]) < 60000) continue;
        } catch (e) {}
        var resp = await fetch('/__aa/sync/ticket', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', Authorization: 'Bearer ' + session.accessToken },
          body: JSON.stringify({ refreshToken: session.refreshToken || null, expiresAt: session.expiresAt || 0,
            authMode: session.authMode || 'local', loginEpoch: session.loginEpoch || null, clientIdentity: identity || null })
        });
        if (!resp.ok) continue;
        var ticket = await resp.text();
        try { localStorage.setItem(flag, stamp + '|' + Date.now()); } catch (e) {}
        var frame = document.createElement('iframe');
        frame.style.display = 'none';
        frame.src = origin + '/__aa/sync/exchange?ticket=' + encodeURIComponent(ticket);
        document.body.appendChild(frame);
        setTimeout(function () { frame.remove(); }, 6000);
      }
    } catch (e) {}
  }
  setTimeout(broadcast, 1200);
  setTimeout(broadcast, 4000);
  document.addEventListener('visibilitychange', function () { if (!document.hidden) broadcast(); });
})();
</script>`;

function exchangeHtml(payload) {
  // 目标 origin 上写入与上游相同的 IndexedDB（aa-v3-vault），保持同一 loginEpoch 与 clientIdentity。
  const script = String.raw`(async function () {
    var data = JSON_SCRIPT_PLACEHOLDER;
    function openDb() {
      return new Promise(function (res, rej) {
        var q = indexedDB.open('aa-v3-vault', 2);
        q.onupgradeneeded = function () {
          var stores = ['meta','account_sessions','device_trust','session_cache','assistant_conversations','assistant_keys','assistant_vfs','account_providers'];
          for (var i = 0; i < stores.length; i++) if (!q.result.objectStoreNames.contains(stores[i])) q.result.createObjectStore(stores[i]);
        };
        q.onsuccess = function () { res(q.result); }; q.onerror = function () { rej(q.error); };
      });
    }
    function put(db, store, key, value) {
      return new Promise(function (res, rej) {
        var tx = db.transaction(store, 'readwrite'); tx.objectStore(store).put(value, key);
        tx.oncomplete = function () { res(); }; tx.onerror = function () { rej(tx.error); };
      });
    }
    try {
      var db = await openDb();
      var origin = location.origin;
      var accountId = origin + '::' + data.user.id;
      var session = {
        accountId: accountId, serverUrl: origin, authMode: data.authMode,
        accessToken: data.accessToken, refreshToken: data.refreshToken,
        expiresAt: data.expiresAt, user: data.user, loginEpoch: data.loginEpoch,
        lastUsedAt: Date.now()
      };
      await put(db, 'account_sessions', accountId, session);
      await put(db, 'meta', 'active_account_id', accountId);
      if (data.clientIdentity) await put(db, 'meta', 'client_identity', data.clientIdentity);
    } catch (e) {}
    location.replace('/');
  })();`.replace("JSON_SCRIPT_PLACEHOLDER", safeJsonScript(payload));
  return '<!doctype html><meta charset="utf-8"><title>Agents Anywhere sync</title>' +
    '<meta name="referrer" content="no-referrer"><script>' + script + '</script>';
}

async function handleSyncApi(req, res, parsed) {
  const pathname = parsed.pathname;
  const origin = requestOrigin(req);
  if (pathname === SYNC_CONFIG_PATH) {
    sendJson(res, 200, { sync: true, canonicalOrigin: cfg.canonicalOrigin, allowedOrigins: Array.from(allowedOrigins) });
    return true;
  }
  if (pathname === SYNC_TICKET_PATH && req.method === "POST") {
    if (!allowedOrigins.has(origin)) { sendText(res, 403, "Forbidden origin"); return true; }
    const token = String(req.headers.authorization || "").replace(/^Bearer\s+/i, "").trim();
    if (!token) { sendText(res, 401, "Unauthorized"); return true; }
    const me = await controlGet("/auth/me", token);
    if (me.status !== 200 || !me.json || !me.json.id) { sendText(res, 401, "Unauthorized"); return true; }
    let body = {};
    try { body = JSON.parse(await readBody(req)); } catch { sendText(res, 400, "Bad Request"); return true; }
    pruneTickets();
    if (tickets.size > 256) tickets.clear();
    const ticket = crypto.randomBytes(24).toString("base64url");
    tickets.set(ticket, {
      expiresAt: Date.now() + TICKET_TTL_MS,
      payload: {
        accessToken: token,
        refreshToken: typeof body.refreshToken === "string" ? body.refreshToken : null,
        expiresAt: Number(body.expiresAt) || 0,
        authMode: body.authMode === "oidc" ? "oidc" : "local",
        loginEpoch: typeof body.loginEpoch === "string" ? body.loginEpoch : null,
        user: me.json,
        clientIdentity: body.clientIdentity && typeof body.clientIdentity === "object" ? body.clientIdentity : null,
      },
    });
    sendText(res, 200, ticket);
    return true;
  }
  if (pathname === SYNC_EXCHANGE_PATH && req.method === "GET") {
    if (!allowedOrigins.has(origin)) { sendText(res, 403, "Forbidden origin"); return true; }
    const ticket = parsed.searchParams.get("ticket") || "";
    pruneTickets();
    const entry = tickets.get(ticket);
    tickets.delete(ticket); // 一次性消费
    if (!entry || entry.expiresAt <= Date.now()) { sendText(res, 403, "Invalid or expired ticket"); return true; }
    const html = exchangeHtml(entry.payload);
    res.writeHead(200, {
      "Content-Type": "text/html; charset=utf-8",
      "Content-Length": Buffer.byteLength(html),
      "Cache-Control": "no-store",
      "Referrer-Policy": "no-referrer",
      "Content-Security-Policy": "default-src 'none'; script-src 'unsafe-inline'",
      "X-Content-Type-Options": "nosniff",
    });
    res.end(html);
    return true;
  }
  return false;
}

function route(rawUrl) {
  let u;
  try { u = new URL(rawUrl, "http://localhost"); }
  catch { return { kind: "reject" }; }
  const p = u.pathname;
  const q = u.search || "";
  if (p === "/api/control/internal" || p.startsWith("/api/control/internal/") || p === "/internal" || p.startsWith("/internal/")) {
    return { kind: "reject" };
  }
  if (p === "/api/control" || p.startsWith("/api/control/")) {
    return { kind: "proxy", port: cfg.controlPort, path: (p.slice("/api/control".length) || "/") + q };
  }
  if (p === "/d" || p.startsWith("/d/")) return { kind: "proxy", port: cfg.controlPort, path: p + q };
  if (p.startsWith("/.well-known/oauth-protected-resource")) {
    return { kind: "proxy", port: cfg.controlPort, path: "/.well-known/oauth-protected-resource" + q };
  }
  if (p.startsWith("/.well-known/oauth-authorization-server")) {
    return { kind: "proxy", port: cfg.controlPort, path: "/.well-known/oauth-authorization-server" + q };
  }
  if (p === "/mcp" || p.startsWith("/mcp/")) return { kind: "proxy", port: cfg.controlPort, path: p + q };
  if (p === "/healthz" || p === "/readyz") return { kind: "proxy", port: cfg.controlPort, path: p + q };
  if (p === "/mesh") return { kind: "proxy", port: cfg.routerPort, path: "/" + q };
  if (p.startsWith("/mesh/")) return { kind: "proxy", port: cfg.routerPort, path: p.slice("/mesh".length) + q };
  return { kind: "proxy", port: cfg.webPort, path: p + q, isWeb: true };
}

function injectBootstrap(body, headers) {
  const text = body.toString("utf8");
  if (!text.includes("</body>") && !text.includes("</html>")) return { body, headers };
  const out = text.replace(/<\/body>/i, BOOTSTRAP + "</body>");
  if (out === text) return { body, headers };
  const h = Object.assign({}, headers);
  delete h["content-length"];
  delete h["transfer-encoding"];
  return { body: Buffer.from(out, "utf8"), headers: h };
}

function onRequest(req, res) {
  let parsed;
  try { parsed = new URL(req.url, "http://localhost"); }
  catch { sendText(res, 400, "Bad Request"); return; }

  if (parsed.pathname.startsWith("/__aa/sync/")) {
    handleSyncApi(req, res, parsed).catch(() => { if (!res.headersSent) sendText(res, 500, "Sync error"); else res.end(); });
    return;
  }
  const target = route(req.url);
  if (target.kind === "reject") { sendText(res, 404, "Not Found"); return; }
  const headers = Object.assign({}, req.headers);
  const remote = req.socket.remoteAddress || "";
  headers["x-forwarded-for"] = headers["x-forwarded-for"] ? headers["x-forwarded-for"] + ", " + remote : remote;
  headers["x-forwarded-proto"] = cfg.tlsMode === "http" ? "http" : "https";
  headers["x-forwarded-host"] = headers.host || "";

  const inject = target.isWeb && req.method === "GET" && String(req.headers.accept || "").includes("text/html");
  const proxyReq = http.request(
    { host: "127.0.0.1", port: target.port, method: req.method, path: target.path, headers },
    (proxyRes) => {
      if (!inject) {
        res.writeHead(proxyRes.statusCode || 502, proxyRes.headers);
        const ctype = String(proxyRes.headers["content-type"] || "");
        if (ctype.includes("text/event-stream")) { res.flushHeaders?.(); req.socket?.setNoDelay(true); }
        proxyRes.pipe(res);
        return;
      }
      const chunks = [];
      proxyRes.on("data", (c) => { chunks.push(c); if (chunks.length > 64) proxyRes.destroy(); });
      proxyRes.on("end", () => {
        const raw = Buffer.concat(chunks);
        const patched = injectBootstrap(raw, proxyRes.headers);
        res.writeHead(proxyRes.statusCode || 502, patched.headers);
        res.end(patched.body);
      });
    },
  );
  proxyReq.setNoDelay(true);
  proxyReq.setTimeout(0);
  proxyReq.on("error", (err) => {
    if (!res.headersSent) sendText(res, 502, "Bad Gateway: " + err.message);
    else res.end();
  });
  req.on("aborted", () => proxyReq.destroy());
  res.on("close", () => { if (!res.writableEnded) proxyReq.destroy(); });
  req.pipe(proxyReq);
}

function onUpgrade(req, socket, head) {
  const target = route(req.url);
  if (target.kind === "reject") {
    socket.write("HTTP/1.1 404 Not Found\r\nConnection: close\r\n\r\n");
    socket.destroy();
    return;
  }
  const upstream = net.connect(target.port, "127.0.0.1", () => {
    const lines = [req.method + " " + target.path + " HTTP/1.1"];
    for (let i = 0; i < req.rawHeaders.length; i += 2) {
      lines.push(req.rawHeaders[i] + ": " + req.rawHeaders[i + 1]);
    }
    upstream.write(lines.join("\r\n") + "\r\n\r\n");
    if (head && head.length) upstream.write(head);
    upstream.pipe(socket);
    socket.pipe(upstream);
  });
  upstream.setNoDelay(true);
  upstream.on("error", () => socket.destroy());
  socket.on("error", () => upstream.destroy());
}

const tlsOptions = cfg.tlsMode === "http" ? null : { cert: fs.readFileSync(cfg.certFile), key: fs.readFileSync(cfg.keyFile) };
const servers = [];
const ports = Array.isArray(cfg.ports) && cfg.ports.length ? cfg.ports : [cfg.port];
for (const port of ports) {
  const server = tlsOptions ? https.createServer(tlsOptions, onRequest) : http.createServer(onRequest);
  server.on("upgrade", onUpgrade);
  server.on("clientError", (_err, socket) => socket.destroy());
  server.on("error", (err) => {
    console.error("[proxy] listen error port=" + port + ": " + err.message);
    process.exit(1);
  });
  server.listen(port, () => {
    console.log("[proxy] listening " + cfg.tlsMode + " port=" + port + " canonical=" + cfg.canonicalOrigin + " origins=" + allowedOrigins.size);
  });
  servers.push(server);
}
process.on("SIGTERM", () => {
  for (const s of servers) s.close();
  setTimeout(() => process.exit(0), 1500).unref();
});
process.on("SIGINT", () => process.exit(0));
