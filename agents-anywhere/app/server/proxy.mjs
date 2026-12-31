#!/usr/bin/env node
// Agents Anywhere 轻量反向代理（仅 Node 内置模块，无第三方依赖）
// 1) 单端口监听，按路径分发 web / control / router；
// 2) 动态域名 + 动态端口 + 跨域：由前置反代传入的 Host / X-Forwarded-Host / Origin 决定入口，
//    无需枚举端口或域名；CORS 预检与响应头在代理层按策略动态放行；
// 3) 跨 origin 会话与客户端身份同步：登录态与 client_identity 在权威地址与各访问入口间共享，
//    地址栏不跳转；首次访问任意域名+端口可从权威地址拉取会话。
import http from "node:http";
import https from "node:https";
import net from "node:net";
import crypto from "node:crypto";
import tls from "node:tls";
import { execFile } from "node:child_process";
import fs from "node:fs";
import path from "node:path";

const etcDir = process.env.TRIM_PKGETC || path.join(import.meta.dirname, "..", "etc");
const cfg = JSON.parse(fs.readFileSync(path.join(etcDir, "proxy.json"), "utf8"));
const peerOrigins = new Set(Array.isArray(cfg.peerOrigins) ? cfg.peerOrigins : []);
const originPatterns = (Array.isArray(cfg.originPatterns) ? cfg.originPatterns : []).map((p) => {
  const escaped = p.replace(/[.+?^${}()|[\]\\]/g, "\\$&").replace(/\*/g, ".*");
  return new RegExp("^" + escaped + "$", "i");
});
const tickets = new Map(); // one-time, <=30s, in-memory only
const TICKET_TTL_MS = 30_000;
const SYNC_CONFIG_PATH = "/__aa/sync/config";
const SYNC_TICKET_PATH = "/__aa/sync/ticket";
const SYNC_EXCHANGE_PATH = "/__aa/sync/exchange";
const SYNC_PULL_PATH = "/__aa/sync/pull";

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

function originAllowed(origin) {
  if (!/^https?:\/\//i.test(origin)) return false;
  if (!originPatterns.length) return true; // 默认信任到达本代理端口的任意入口（域名+动态端口）
  return originPatterns.some((re) => re.test(origin));
}

function readBody(req, maxBytes = 512 * 1024) {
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

function sendJson(res, status, obj) {
  const body = JSON.stringify(obj);
  res.writeHead(status, {
    "Content-Type": "application/json; charset=utf-8",
    "Content-Length": Buffer.byteLength(body),
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
  });
  res.end(body);
}

function sendText(res, status, text) {
  res.writeHead(status, { "Content-Type": "text/plain; charset=utf-8", "Content-Length": Buffer.byteLength(text) });
  res.end(text);
}

// auth/router-token 返回的 router_url 必须是浏览器正在访问的 origin + /mesh，
// 否则通过前置反代使用动态域名/端口时，浏览器会去连权威地址导致 WSS 失败（Connection was lost）。
function rewriteRouterToken(body, req) {
  try {
    const data = JSON.parse(body.toString("utf8"));
    if (!data || !Array.isArray(data.tokens)) return body;
    const origin = requestOrigin(req);
    if (!origin || !originAllowed(origin)) return body;
    const scheme = origin.startsWith("https://") ? "wss" : "ws";
    const wsUrl = scheme + "://" + origin.slice(origin.indexOf("://") + 3) + "/mesh";
    let changed = false;
    for (const entry of data.tokens) {
      if (entry && typeof entry.router_url === "string" && entry.router_url !== wsUrl) {
        entry.router_url = wsUrl;
        changed = true;
      }
    }
    return changed ? Buffer.from(JSON.stringify(data), "utf8") : body;
  } catch {
    return body;
  }
}

function applyCors(req, headers) {
  const origin = String(req.headers.origin || "").trim();
  const out = Object.assign({}, headers);
  for (const k of Object.keys(out)) if (k.toLowerCase().startsWith("access-control-")) delete out[k];
  if (!origin || !originAllowed(origin)) return out;
  out["access-control-allow-origin"] = origin;
  out["access-control-allow-credentials"] = "true";
  out["vary"] = "Origin";
  return out;
}

function controlGet(reqPath, token) {
  return new Promise((resolve) => {
    const r = http.request(
      { host: "127.0.0.1", port: cfg.controlPort, method: "GET", path: reqPath,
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

const IDB_OPEN = String.raw`function openDb(){return new Promise(function(res,rej){var q=indexedDB.open('aa-v3-vault',2);q.onupgradeneeded=function(){var s=['meta','account_sessions','device_trust','session_cache','assistant_conversations','assistant_keys','assistant_vfs','account_providers'];for(var i=0;i<s.length;i++)if(!q.result.objectStoreNames.contains(s[i]))q.result.createObjectStore(s[i]);};q.onsuccess=function(){res(q.result);};q.onerror=function(){rej(q.error);};});}function get(db,s,k){return new Promise(function(res,rej){var r=db.transaction(s,'readonly').objectStore(s).get(k);r.onsuccess=function(){res(r.result);};r.onerror=function(){rej(r.error);};});}function put(db,s,k,v){return new Promise(function(res,rej){var t=db.transaction(s,'readwrite');t.objectStore(s).put(v,k);t.oncomplete=function(){res();};t.onerror=function(){rej(t.error);};});}`;

// 在任意入口页面注入：同源不同端口通过 host-only Cookie 传递一次性 ticket；
// 跨域名通过权威地址/对端入口的隐藏 iframe 拉取；同步会话、client_identity 与 device_trust（配对状态）。
const BOOTSTRAP_JS = String.raw`(async function () {
  if (document.getElementById("aa-origin-sync")) return;
  function openDb(){return new Promise(function(res,rej){var q=indexedDB.open('aa-v3-vault',2);q.onupgradeneeded=function(){var s=['meta','account_sessions','device_trust','session_cache','assistant_conversations','assistant_keys','assistant_vfs','account_providers'];for(var i=0;i<s.length;i++)if(!q.result.objectStoreNames.contains(s[i]))q.result.createObjectStore(s[i]);};q.onsuccess=function(){res(q.result);};q.onerror=function(){rej(q.error);};});}function get(db,s,k){return new Promise(function(res,rej){var r=db.transaction(s,'readonly').objectStore(s).get(k);r.onsuccess=function(){res(r.result);};r.onerror=function(){rej(r.error);};});}function put(db,s,k,v){return new Promise(function(res,rej){var t=db.transaction(s,'readwrite');t.objectStore(s).put(v,k);t.oncomplete=function(){res();};t.onerror=function(){rej(t.error);};});}function allRows(db,s){return new Promise(function(res,rej){var r=db.transaction(s,'readonly').objectStore(s).openCursor();var out=[];r.onsuccess=function(){var c=r.result;if(c){out.push({key:c.key,value:c.value});c.continue();}else res(out);};r.onerror=function(){rej(r.error);};});}
  function cookie(name, value, maxAge) {
    if (value === undefined) {
      var m = document.cookie.match(new RegExp('(?:^|; )' + name + '=([^;]*)'));
      return m ? decodeURIComponent(m[1]) : '';
    }
    var parts = [name + '=' + encodeURIComponent(value), 'Path=/', 'SameSite=Lax', 'Max-Age=' + (maxAge || 30)];
    if (location.protocol === 'https:') parts.push('Secure');
    document.cookie = parts.join('; ');
  }
  async function cfg() { return fetch('/__aa/sync/config', { cache: 'no-store' }).then(function (r) { return r.json(); }); }
  async function snapshot() {
    var db = await openDb();
    var active = await get(db, 'meta', 'active_account_id');
    var session = active ? await get(db, 'account_sessions', active) : null;
    return { db: db, active: active, session: session,
      identity: await get(db, 'meta', 'client_identity'),
      trusts: await allRows(db, 'device_trust') };
  }
  async function issueTicket(snap) {
    var resp = await fetch('/__aa/sync/ticket', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', Authorization: 'Bearer ' + snap.session.accessToken },
      body: JSON.stringify({ refreshToken: snap.session.refreshToken || null, expiresAt: snap.session.expiresAt || 0,
        authMode: snap.session.authMode || 'local', loginEpoch: snap.session.loginEpoch || null,
        clientIdentity: snap.identity || null, deviceTrusts: snap.trusts || [], fromAccountId: snap.active || '' })
    });
    return resp.ok ? await resp.text() : null;
  }
  async function exchange(ticket) {
    var resp = await fetch('/__aa/sync/exchange?ticket=' + encodeURIComponent(ticket), { cache: 'no-store' });
    return resp.ok;
  }
  async function pushTo(origin, snap) {
    var ticket = await issueTicket(snap);
    if (!ticket) return;
    var frame = document.createElement('iframe'); frame.style.display = 'none';
    frame.src = origin + '/__aa/sync/exchange?ticket=' + encodeURIComponent(ticket);
    document.body.appendChild(frame); setTimeout(function () { frame.remove(); }, 6000);
  }
  async function pullFrom(origin) {
    if (!origin || origin === location.origin) return false;
    return new Promise(function (resolve) {
      var frame = document.createElement('iframe'); frame.style.display = 'none';
      frame.src = origin + '/__aa/sync/pull?return=' + encodeURIComponent(location.origin);
      document.body.appendChild(frame);
      var done = false;
      function finish(ok) {
        if (done) return; done = true;
        window.removeEventListener('message', onMsg); frame.remove(); resolve(ok);
      }
      function onMsg(e) {
        if (e.origin !== origin || !e.data || e.data.type !== 'aa-sync-ticket') return;
        if (e.data.returnOrigin && e.data.returnOrigin !== location.origin) return;
        finish(true);
        exchange(e.data.ticket);
      }
      window.addEventListener('message', onMsg);
      setTimeout(function () { finish(false); }, 6000);
    });
  }
  async function healSession(snap) {
    var s = snap.session;
    var uid = s.user && s.user.id;
    if (!uid) return snap;
    var serverUrl = '/api/control';
    var accountId = serverUrl + '::' + uid;
    if (s.serverUrl === serverUrl && snap.active === accountId) return snap;
    var db = snap.db;
    var trusts = snap.trusts || [];
    var tx = db.transaction(['account_sessions', 'meta', 'device_trust'], 'readwrite');
    tx.objectStore('account_sessions').put(Object.assign({}, s, { accountId: accountId, serverUrl: serverUrl }));
    tx.objectStore('meta').put(accountId, 'active_account_id');
    for (var i = 0; i < trusts.length; i++) {
      var row = trusts[i];
      var key = String(row.key).split(snap.active).join(accountId);
      var val = Object.assign({}, row.value || {}); val._accountId = accountId;
      tx.objectStore('device_trust').put(val, key);
    }
    await new Promise(function (res, rej) { tx.oncomplete = res; tx.onerror = rej; });
    return await snapshot();
  }
  async function run() {
    try {
      var c = await cfg();
      var snap = await snapshot();
      if (snap.session && snap.session.accessToken) {
        snap = await healSession(snap);
        var me = await fetch('/api/control/auth/me', { headers: { Authorization: 'Bearer ' + snap.session.accessToken }, cache: 'no-store' });
        if (me.status === 401 || me.status === 403) {
          var tx = snap.db.transaction(['account_sessions', 'meta'], 'readwrite');
          tx.objectStore('account_sessions').delete(snap.active);
          tx.objectStore('meta').delete('active_account_id');
          cookie('aa_sync', '', 0);
          return;
        }
        if (!me.ok) return;
        var stamp = (snap.session.loginEpoch || '') + ':' + String(snap.session.accessToken).slice(0, 12);
        cookie('aa_sync_hint', location.origin, 2592000);
        var ticket = await issueTicket(snap);
        if (ticket) cookie('aa_sync', ticket, 30);
        var peers = (c.peerOrigins || []).concat(c.canonicalOrigin ? [c.canonicalOrigin] : []);
        for (var i = 0; i < peers.length; i++) {
          var origin = peers[i];
          if (!origin || origin === location.origin) continue;
          var flag = 'aa.sync.sent.' + btoa(origin).replace(/[^a-zA-Z0-9]/g, '');
          try { var last = localStorage.getItem(flag);
            if (last && last.indexOf(stamp) === 0 && Date.now() - Number(last.split('|')[1]) < 60000) continue;
          } catch (e) {}
          try { await pushTo(origin, snap); localStorage.setItem(flag, stamp + '|' + Date.now()); } catch (e) {}
        }
      } else {
        var ct = cookie('aa_sync');
        if (ct && await exchange(ct)) { cookie('aa_sync', '', 0); return; }
        var hint = cookie('aa_sync_hint');
        var sources = (hint ? [hint] : []).concat(c.canonicalOrigin ? [c.canonicalOrigin] : []).concat(c.peerOrigins || []);
        for (var j = 0; j < sources.length; j++) {
          if (await pullFrom(sources[j])) return;
        }
      }
    } catch (e) {}
  }
  window.addEventListener('message', function (e) {
    if (e.origin === location.origin && e.data && e.data.type === 'aa-sync-done') location.reload();
  });
  setTimeout(run, 1000);
  setTimeout(run, 4000);
  setInterval(run, 10000);
  document.addEventListener('visibilitychange', function () { if (!document.hidden) run(); });
})();
`;
const BOOTSTRAP = '<script id="aa-origin-sync">' + BOOTSTRAP_JS + '</script>';

// 对端拉取页：读取本地会话、client_identity 与 device_trust，签发一次性 ticket 回传
function pullHtml(canonical, returnOrigin) {
  const script = IDB_OPEN + String.raw`(async function () {
    var ret = RETURN_PLACEHOLDER;
    try {
      var db = await openDb();
      var active = await get(db, 'meta', 'active_account_id');
      var session = active ? await get(db, 'account_sessions', active) : null;
      if (!session || !session.accessToken) return;
      var me = await fetch('/api/control/auth/me', { headers: { Authorization: 'Bearer ' + session.accessToken }, cache: 'no-store' });
      if (!me.ok) return;
      var identity = await get(db, 'meta', 'client_identity');
      var trusts = await new Promise(function (res) {
        var r = db.transaction('device_trust', 'readonly').objectStore('device_trust').openCursor();
        var out = [];
        r.onsuccess = function () { var c = r.result; if (c) { out.push({ key: c.key, value: c.value }); c.continue(); } else res(out); };
        r.onerror = function () { res(out); };
      });
      var resp = await fetch('/__aa/sync/ticket', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', Authorization: 'Bearer ' + session.accessToken },
        body: JSON.stringify({ refreshToken: session.refreshToken || null, expiresAt: session.expiresAt || 0,
          authMode: session.authMode || 'local', loginEpoch: session.loginEpoch || null,
          clientIdentity: identity || null, deviceTrusts: trusts, fromAccountId: active || '' })
      });
      if (!resp.ok) return;
      var ticket = await resp.text();
      if (window.parent && window.parent !== window) window.parent.postMessage({ type: 'aa-sync-ticket', ticket: ticket, returnOrigin: ret }, ret);
    } catch (e) {}
  })();`.replace("RETURN_PLACEHOLDER", safeJsonScript(returnOrigin));
  return '<!doctype html><meta charset="utf-8"><title>Agents Anywhere pull</title>' +
    '<meta name="referrer" content="no-referrer"><script>' + script + '</script>';
}

function exchangeHtml(payload) {
  const script = IDB_OPEN + String.raw`(async function () {
    var data = JSON_SCRIPT_PLACEHOLDER;
    try {
      var db = await openDb();
      // 上游 web-v3 在自托管构建下把 serverUrl 固定为 NEXT_PUBLIC_AA_CONTROL_URL=/api/control，
      // 所有控制面请求都是 serverUrl + '/auth/...'；填 origin 会导致 /auth/router-token 404。
      var serverUrl = '/api/control';
      var accountId = serverUrl + '::' + data.user.id;
      var session = {
        accountId: accountId, serverUrl: serverUrl, authMode: data.authMode,
        accessToken: data.accessToken, refreshToken: data.refreshToken,
        expiresAt: data.expiresAt, user: data.user, loginEpoch: data.loginEpoch,
        lastUsedAt: Date.now()
      };
      await put(db, 'account_sessions', accountId, session);
      await put(db, 'meta', 'active_account_id', accountId);
      if (data.clientIdentity) await put(db, 'meta', 'client_identity', data.clientIdentity);
      if (Array.isArray(data.deviceTrusts) && data.fromAccountId) {
        for (var i = 0; i < data.deviceTrusts.length; i++) {
          var row = data.deviceTrusts[i];
          if (!row || !row.key) continue;
          var key = String(row.key).split(data.fromAccountId).join(accountId);
          var val = Object.assign({}, row.value || {});
          val._accountId = accountId;
          await put(db, 'device_trust', key, val);
        }
      }
    } catch (e) {}
    try { if (window.parent && window.parent !== window) window.parent.postMessage({ type: 'aa-sync-done' }, location.origin); } catch (e) {}
    location.replace('/');
  })();`.replace("JSON_SCRIPT_PLACEHOLDER", safeJsonScript(payload));
  return '<!doctype html><meta charset="utf-8"><title>Agents Anywhere sync</title>' +
    '<meta name="referrer" content="no-referrer"><script>' + script + '</script>';
}

async function handleSyncApi(req, res, parsed) {
  const pathname = parsed.pathname;
  const origin = requestOrigin(req);
  if (pathname === "/__aa/sync/bootstrap.js" && req.method === "GET") {
    res.writeHead(200, {
      "Content-Type": "application/javascript; charset=utf-8",
      "Content-Length": Buffer.byteLength(BOOTSTRAP_JS),
      "Cache-Control": "no-store",
      "X-Content-Type-Options": "nosniff",
    });
    res.end(BOOTSTRAP_JS);
    return true;
  }
  if (pathname === SYNC_CONFIG_PATH) {
    sendJson(res, 200, {
      sync: true,
      canonicalOrigin: cfg.canonicalOrigin,
      peerOrigins: Array.from(peerOrigins),
      originPatterns: originPatterns.length,
    });
    return true;
  }
  if (pathname === SYNC_TICKET_PATH && req.method === 'POST') {
    if (!originAllowed(origin)) { sendText(res, 403, 'Forbidden origin'); return true; }
    const token = String(req.headers.authorization || "").replace(/^Bearer\s+/i, "").trim();
    if (!token) { sendText(res, 401, "Unauthorized"); return true; }
    const me = await controlGet("/auth/me", token);
    if (me.status !== 200 || !me.json || !me.json.id) { sendText(res, 401, "Unauthorized"); return true; }
    let body = {};
    try { body = JSON.parse(await readBody(req)); } catch { sendText(res, 400, 'Bad Request'); return true; }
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
        deviceTrusts: Array.isArray(body.deviceTrusts) ? body.deviceTrusts.slice(0, 100) : [],
        fromAccountId: typeof body.fromAccountId === "string" ? body.fromAccountId : "",
      },
    });
    sendText(res, 200, ticket);
    return true;
  }
  if (pathname === SYNC_EXCHANGE_PATH && req.method === 'GET') {
    if (!originAllowed(origin)) { sendText(res, 403, 'Forbidden origin'); return true; }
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
  if (pathname === SYNC_PULL_PATH && req.method === 'GET') {
    if (!originAllowed(origin)) { sendText(res, 403, 'Forbidden origin'); return true; }
    const target = parsed.searchParams.get("return") || "";
    if (!originAllowed(target) && target !== origin) { sendText(res, 403, 'Forbidden return origin'); return true; }
    const html = pullHtml(cfg.canonicalOrigin, target);
    res.writeHead(200, {
      "Content-Type": "text/html; charset=utf-8",
      "Content-Length": Buffer.byteLength(html),
      "Cache-Control": "no-store",
      "Referrer-Policy": "no-referrer",
      "Content-Security-Policy": "default-src 'none'; script-src 'unsafe-inline'",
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

  const reqOrigin = String(req.headers.origin || "").trim();
  if (reqOrigin && !originAllowed(reqOrigin)) { sendText(res, 403, 'Forbidden origin'); return; }
  if (req.method === 'OPTIONS' && reqOrigin) {
    const h = {
      "access-control-allow-origin": reqOrigin,
      "access-control-allow-credentials": "true",
      "access-control-allow-methods": "GET, HEAD, POST, PUT, PATCH, DELETE, OPTIONS",
      "access-control-allow-headers": String(req.headers["access-control-request-headers"] || "*"),
      "access-control-max-age": "86400",
      "vary": "Origin",
      "content-length": "0",
    };
    res.writeHead(204, h); res.end(); return;
  }

  if (parsed.pathname.startsWith("/__aa/sync/")) {
    handleSyncApi(req, res, parsed).catch(() => { if (!res.headersSent) sendText(res, 500, 'Sync error'); else res.end(); });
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
      const isRouterToken = target.path.split("?")[0] === "/auth/router-token";
      if (!inject && !isRouterToken) {
        res.writeHead(proxyRes.statusCode || 502, applyCors(req, proxyRes.headers));
        const ctype = String(proxyRes.headers["content-type"] || "");
        if (ctype.includes("text/event-stream")) { res.flushHeaders?.(); req.socket?.setNoDelay(true); }
        proxyRes.pipe(res);
        return;
      }
      const chunks = [];
      proxyRes.on("data", (c) => { chunks.push(c); if (chunks.length > 64) proxyRes.destroy(); });
      proxyRes.on("end", () => {
        let raw = Buffer.concat(chunks);
        if (isRouterToken) raw = rewriteRouterToken(raw, req);
        const patched = inject ? injectBootstrap(raw, proxyRes.headers) : { body: raw, headers: proxyRes.headers };
        if (isRouterToken) {
          delete patched.headers["content-length"];
          delete patched.headers["transfer-encoding"];
        }
        res.writeHead(proxyRes.statusCode || 502, applyCors(req, patched.headers));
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
  const wsOrigin = String(req.headers.origin || "").trim();
  if (wsOrigin && !originAllowed(wsOrigin)) {
    socket.write("HTTP/1.1 403 Forbidden\r\nConnection: close\r\n\r\n");
    socket.destroy();
    return;
  }
  const target = route(req.url);
  if (target.kind === "reject") {
    socket.write("HTTP/1.1 404 Not Found\r\nConnection: close\r\n\r\n");
    socket.destroy();
    return;
  }
  const upstream = net.connect(target.port, "127.0.0.1", () => {
    const lines = [req.method + " " + target.path + " HTTP/1.1"];
    for (let i = 0; i < req.rawHeaders.length; i += 2) {
      lines.push(req.rawHeaders[i] + ': ' + req.rawHeaders[i + 1]);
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

// 自签模式下，动态域名访问时按需用本地 CA 签发对应 SAN 的叶子证书（缓存复用）。
// 这样任何 <<域名 + 动态端口>> 都能通过 TLS，用户只需在客户端安装一次管理台下载的根 CA。
const sniCache = new Map();
function dynamicCertCallback(servername, cb) {
  const host = String(servername || "").toLowerCase().trim();
  if (!/^[a-z0-9.-]+$/.test(host) || host.includes("..") || host.length > 253) {
    cb(new Error("invalid SNI hostname"));
    return;
  }
  const cached = sniCache.get(host);
  if (cached) { cb(null, cached); return; }
  const tlsDir = path.dirname(cfg.certFile);
  const caCrt = path.join(tlsDir, "ca.crt");
  const caKey = path.join(tlsDir, "ca.key");
  if (!fs.existsSync(caCrt) || !fs.existsSync(caKey)) {
    cb(new Error("local CA missing"));
    return;
  }
  const dir = path.join(tlsDir, "sni");
  fs.mkdirSync(dir, { recursive: true, mode: 0o700 });
  const crt = path.join(dir, host + ".crt");
  const key = path.join(dir, host + ".key");
  const csr = path.join(dir, host + ".csr");
  const ext = path.join(dir, host + ".ext");
  const finish = () => {
    try {
      const ctx = tls.createSecureContext({ cert: fs.readFileSync(crt), key: fs.readFileSync(key) });
      sniCache.set(host, ctx);
      cb(null, ctx);
    } catch (err) { cb(err); }
  };
  if (fs.existsSync(crt) && fs.existsSync(key)) { finish(); return; }
  fs.writeFileSync(ext, "basicConstraints=CA:FALSE\nkeyUsage=digitalSignature,keyEncipherment\nextendedKeyUsage=serverAuth\nsubjectAltName=DNS:" + host + "\n");
  execFile("openssl", ["req", "-newkey", "rsa:2048", "-nodes", "-keyout", key, "-out", csr, "-subj", "/CN=" + host], (err) => {
    if (err) { cb(err); return; }
    execFile("openssl", ["x509", "-req", "-in", csr, "-CA", caCrt, "-CAkey", caKey, "-CAcreateserial", "-out", crt, "-days", "825", "-sha256", "-extfile", ext], (err2) => {
      if (err2) { cb(err2); return; }
      try { fs.unlinkSync(csr); fs.unlinkSync(ext); } catch {}
      finish();
    });
  });
}

const tlsOptions = cfg.tlsMode === "http" ? null : {
  cert: fs.readFileSync(cfg.certFile),
  key: fs.readFileSync(cfg.keyFile),
  ...(cfg.tlsMode === "selfsigned" ? { SNICallback: dynamicCertCallback } : {}),
};
const server = tlsOptions ? https.createServer(tlsOptions, onRequest) : http.createServer(onRequest);
server.on("upgrade", onUpgrade);
server.on("clientError", (_err, socket) => socket.destroy());
server.on("error", (err) => { console.error("[proxy] listen error: " + err.message); process.exit(1); });
server.listen(cfg.port, () => {
  console.log("[proxy] listening " + cfg.tlsMode + " port=" + cfg.port + " canonical=" + cfg.canonicalOrigin +
    " originPatterns=" + originPatterns.length);
});
process.on("SIGTERM", () => { server.close(); setTimeout(() => process.exit(0), 1500).unref(); });
process.on("SIGINT", () => process.exit(0));