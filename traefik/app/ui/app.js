import { TrimApp } from "./vendor/trim-web-app.bin";
import { t } from "./i18n.js";

const sdk = new TrimApp();
const BASE = location.pathname.indexOf("/app/narratorz-traefik-Application/dir") === 0 ? "/app/narratorz-traefik-Application/dir" : "/app/narratorz-traefik-Application";
const IS_DIR = BASE.endsWith("/dir");
let lang = "zh-CN", theme = "light", session = {}, ov = {}, cfg = {}, apps = [], dock = [], dynFiles = [], dynName = "", dynContent = "";
let tab = IS_DIR ? "directory" : "overview";
let editCustomId = "";
let appFilter = "", dockFilter = "", proxyFilter = "";

const TABS = [
  ["overview", "navOverview"], ["entry", "navEntry"], ["certs", "navCerts"],
  ["appcenter", "navAppCenter"], ["docker", "navDocker"], ["custom", "navCustom"],
  ["middlewares", "navMiddlewares"], ["dynamic", "navDynamic"], ["logs", "navLogs"], ["settings", "navSettings"]
];
const DIR_TABS = [["directory", "navOverview"]];

function esc(v) {
  return String(v == null ? "" : v).replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
}
function tr(k) { return t(k, lang); }
function isOn(v) { return v === true || v === 1 || v === "true" || v === "1"; }
function hasBridge() { return sdk.isWeb === true && sdk.isStandaloneWeb === false; }
function banner(msg, isErr) {
  const b = document.getElementById("banner");
  if (!b) return;
  b.innerHTML = msg ? '<div class="alert ' + (isErr ? "error" : "") + '">' + esc(msg) + '</div>' : "";
  if (msg) window.scrollTo && window.scrollTo({top: 0, behavior: "smooth"});
}
function toast(msg, isErr) {
  const el = document.createElement("div");
  el.textContent = msg;
  if (isErr) el.className = "err";
  document.getElementById("toast").appendChild(el);
  setTimeout(() => el.remove(), 4500);
  banner(msg, isErr);
}
async function api(path, method, body) {
  const r = await fetch(BASE + "/api" + path, {
    method: method || "GET",
    headers: body ? {"Content-Type": "application/json"} : {},
    body: body ? JSON.stringify(body) : undefined
  });
  let data = {};
  try { data = await r.json(); } catch (e) { data = {error: "HTTP " + r.status}; }
  if (!r.ok) throw new Error(data.error || ("HTTP " + r.status));
  return data;
}
function val(id) { const e = document.getElementById(id); return e ? e.value.trim() : ""; }
function chk(id) { const e = document.getElementById(id); return e ? e.checked : false; }
function splitLines(s) { return String(s || "").split(/[\n,，]+/).map(x => x.trim()).filter(Boolean); }
function withScheme(target, scheme) {
  const s = String(target || "").trim();
  if (!s) return "";
  const i = s.indexOf("://");
  return scheme + "://" + (i >= 0 ? s.slice(i + 3) : s);
}
function subHost(sub, base) {
  const s = String(sub || "").trim();
  if (!s) return base;
  return s.indexOf(".") > 0 ? s : s + "." + base;
}
function httpsPort() {
  const p = String(cfg.https_port || "");
  return p && p !== "443" ? ":" + p : "";
}
function urlOf(host, path) {
  return "https://" + host + httpsPort() + (path || "");
}
function aliasHosts(host) {
  const dom = ov.domain || {};
  const base = String(dom.base || cfg.wizard_base_domain || "").replace(/^\.|\.$/g, "").toLowerCase();
  const fnos = String(dom.fnos_host || cfg.wizard_fnos_host || "").toLowerCase();
  const aliases = (dom.aliases || cfg.domain_aliases || []).map(a => String(a).replace(/^\.|\.$/g, "").toLowerCase()).filter(Boolean);
  const depth = base ? base.split(".").length : 0;
  const bases = aliases.filter(a => a !== base && (!depth || a.split(".").length === depth));
  const h = String(host || "").replace(/^\.|\.$/g, "").toLowerCase();
  const out = [];
  const add = c => { if (c && c !== h && out.indexOf(c) < 0) out.push(c); };
  for (const a of bases) {
    if (h === base) add(a);
    else if (h.endsWith("." + base)) add(h.slice(0, -base.length) + a);
    else if (h === fnos || h === "fn." + base) { add("fn." + a); add(a); }
  }
  return out;
}
function urlsFor(host, path) {
  return [urlOf(host, path)].concat(aliasHosts(host).map(a => urlOf(a, path)));
}
function linkOf(u) {
  const s = String(u || "");
  if (!/^https?:\/\//i.test(s)) return '<code>' + esc(s) + '</code>';
  return '<a href="' + esc(s) + '" target="_blank" rel="noopener">' + esc(s) + '</a>';
}
function copyText(s) {
  const done = () => toast("已复制：" + s);
  const fallback = () => {
    try {
      const ta = document.createElement("textarea");
      ta.value = s;
      ta.style.position = "fixed";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.select();
      const ok = document.execCommand("copy");
      ta.remove();
      if (ok) return done();
    } catch (e) {}
    toast("请手动复制：" + s);
  };
  let settled = false;
  const ok = () => { if (!settled) { settled = true; done(); } };
  if (navigator.clipboard && navigator.clipboard.writeText) {
    setTimeout(() => { if (!settled) fallback(); }, 600);
    navigator.clipboard.writeText(s).then(ok).catch(fallback);
  } else fallback();
}
function midNames() {
  const list = ["global-security", "basic-auth"];
  (cfg.middleware_profiles || []).forEach(p => { if (list.indexOf(p.name) < 0) list.push(p.name); });
  (ov.available_middlewares || []).forEach(n => {
    if (n !== "global-security" && n !== "basic-auth" && n !== "strip-xff" && list.indexOf(n) < 0) list.push(n);
  });
  return list;
}
function midChips(scope, key, selected, noDefault) {
  const cur = (selected || []).map(x => String(x).replace("@file", ""))
    .filter(n => n !== "secure-headers" && n !== "global-security" && n !== "strip-xff");
  const sel = cur.slice();
  if (!noDefault) sel.unshift("global-security");
  return '<div class="chips" data-midgroup="' + esc(scope) + '|' + esc(key) + '">' + midNames().map(n =>
    '<label class="chip ' + (sel.indexOf(n) >= 0 ? "on" : "") + '"><input type="checkbox" class="mid-chk" value="' + esc(n) + '" ' + (sel.indexOf(n) >= 0 ? "checked" : "") + '>' + esc(n) + '</label>'
  ).join("") + '</div>';
}
function pickedMids(scope, key) {
  return Array.from(document.querySelectorAll('[data-midgroup="' + scope + "|" + key + '"] .mid-chk:checked')).map(e => e.value);
}
function pickedRouteMids(scope, key) {
  const all = pickedMids(scope, key);
  return {
    middlewares: all.filter(n => n !== "global-security"),
    no_default_headers: all.indexOf("global-security") < 0
  };
}
function openFnSettings() {
  // 宿主桥可能未就绪；直接尝试调用，失败时给出可操作提示，绝不静默无反应
  try {
    const r = sdk.openAppSetting();
    if (r && typeof r.catch === "function") r.catch(e => toast("打开飞牛应用设置失败：" + (e && e.message ? e.message : "宿主桥不可用") + "；请在飞牛「应用中心 → 应用设置」中打开。", true));
  } catch (e) {
    toast("宿主桥不可用：" + (e && e.message ? e.message : "未知错误") + "；请在飞牛「应用中心 → 应用设置」中打开。", true);
  }
}

// 静态按钮先绑定，避免任何初始化等待期间出现“点击没反应”
let busy = false;
async function refreshAll(showMsg) {
  if (busy) return;
  busy = true;
  const b = document.getElementById("btnRefresh");
  if (b) { b.disabled = true; b.textContent = "刷新中…"; }
  try { await load(); if (showMsg) toast("已刷新"); }
  finally {
    busy = false;
    if (b) { b.disabled = false; b.textContent = tr("refresh"); }
  }
}
async function restartTraefik() {
  if (busy) return;
  if (!confirm("重启 Traefik 容器？期间网站会短暂中断几秒。")) return;
  busy = true;
  const b = document.getElementById("btnRestart");
  if (b) { b.disabled = true; b.textContent = "重启中…"; }
  try {
    await api("/restart", "POST", {});
    toast("Traefik 已重启");
    await new Promise(r => setTimeout(r, 1500));
    await load();
  } catch (e) { toast("重启失败: " + e.message, true); }
  finally {
    busy = false;
    if (b) { b.disabled = false; b.textContent = tr("restart"); }
  }
}
document.getElementById("btnRefresh").onclick = () => refreshAll(true);
const _btnRestart = document.getElementById("btnRestart");
if (_btnRestart) _btnRestart.onclick = restartTraefik;
document.getElementById("btnSettings").onclick = openFnSettings;

function init() {
  // 关键：绝不 await sdk.initPromise —— 飞牛宿主桥握手可能一直不返回，
  // 会让整个界面停在 index.html 的静态骨架（只剩刷新/应用设置按钮）。
  if (sdk.initPromise && typeof sdk.initPromise.then === "function") {
    sdk.initPromise.then(() => {
      try {
        const pc = sdk.getPlatformConfig();
        if (pc && typeof pc.then === "function") return pc.then(applyPlatformConfig);
        applyPlatformConfig(pc);
      } catch (e) {}
    }).catch(() => {});
  }
  load();
}
function applyPlatformConfig(pc) {
  if (!pc) return;
  if (pc.language) lang = pc.language.toLowerCase().indexOf("zh") === 0 ? "zh-CN" : "en-US";
  if (pc.theme) theme = pc.theme;
  document.documentElement.setAttribute("data-theme", theme);
  document.documentElement.lang = lang;
  render();
  if (hasBridge()) {
    try { sdk.$on("os/theme", d => { theme = (d && d.theme) || theme; document.documentElement.setAttribute("data-theme", theme); }); } catch (e) {}
    try { sdk.$on("os/language", d => { if (d && d.language) { lang = d.language.toLowerCase().indexOf("zh") === 0 ? "zh-CN" : "en-US"; render(); } }); } catch (e) {}
  }
}
async function load() {
  try {
    session = await api("/session").catch(() => ({}));
    ov = await api("/overview");
    cfg = ov.state || {};
    apps = ((await api("/apps/installed").catch(() => ({apps: []}))).apps) || [];
    dock = ((await api("/discovery/docker").catch(() => ({containers: []}))).containers) || [];
    dynFiles = ((await api("/dynamic").catch(() => ({files: []}))).files) || [];
    banner("");
  } catch (e) {
    toast("加载失败: " + e.message, true);
    ov = {state: {}, fnos: {}, traefik: {}, certs: [], alerts: [], proxies: [], domain: {}};
    cfg = {}; apps = []; dock = []; dynFiles = [];
  }
  render();
}
function renderNav() {
  const list = IS_DIR ? DIR_TABS : TABS.filter(x => !(session.readOnly && x[0] !== "overview" && x[0] !== "settings"));
  const nav = document.getElementById("nav");
  nav.innerHTML = list.map(([id, key]) =>
    '<button data-tab="' + id + '" class="' + (tab === id ? "active" : "") + '">' + esc(tr(key)) + '</button>'
  ).join("");
  nav.querySelectorAll("button").forEach(b => b.onclick = () => { tab = b.dataset.tab; render(); });
  const badge = document.getElementById("badge");
  badge.textContent = session.isAdmin ? tr("admin") : tr("readonly");
  badge.className = "badge " + (session.isAdmin ? "ok" : "");
  const cur = list.find(x => x[0] === tab) || list[0];
  document.getElementById("pageTitle").textContent = tr(cur[1]);
  const bs = document.getElementById("btnSettings");
  bs.disabled = !hasBridge();
}
function render() {
  renderNav();
  const pages = {
    overview: pageOverview, directory: pageDirectory, entry: pageEntry, certs: pageCerts,
    appcenter: pageAppCenter, docker: pageDocker, custom: pageCustom,
    middlewares: pageMiddlewares, dynamic: pageDynamic, logs: pageLogs, settings: pageSettings
  };
  document.getElementById("content").innerHTML = (pages[tab] || pageOverview)();
  bindPage();
}
function stat(label, value) {
  return '<div class="stat"><label>' + esc(label) + '</label><strong>' + esc(value == null ? "-" : value) + '</strong></div>';
}
function fld(id, label, value, hint, type) {
  return '<div class="field"><label for="' + id + '">' + esc(label) + '</label><input id="' + id + '" type="' + (type || "text") + '" value="' + esc(value == null ? "" : value) + '">' +
    (hint ? '<span class="hint">' + esc(hint) + '</span>' : '') + '</div>';
}
function sourceTag(s) {
  const map = {fnos:"飞牛主页", wildcard:"泛域名", appcenter:"App Center", docker:"Docker", "docker-label":"Docker 标签", custom:"自定义", tcp:"TCP 透传"};
  return '<span class="badge blue">' + esc(map[s] || s) + '</span>';
}
function pageOverview() {
  const fnos = ov.fnos || {}, trk = ov.traefik || {}, dom = ov.domain || {}, proxies = ov.proxies || [];
  const entries = [];
  if (dom.fnos_host) urlsFor(dom.fnos_host, "").forEach(u => entries.push(["飞牛主页", u]));
  if (cfg.wizard_dashboard_enable === "true" && dom.base) entries.push(["Traefik Dashboard", ov.dashboardUrl]);
  proxies.filter(p => p.enabled && p.source !== "tcp" && p.source !== "fnos" && p.source !== "wildcard")
    .forEach(p => (p.domains || []).slice(0, 1).forEach(d => urlsFor(d, p.path_prefix || "").forEach(u => entries.push([p.name, u]))));
  return '<div class="card"><h2>运行概览</h2><div class="grid">' +
    stat("Traefik", trk.ok ? "在线 · " + (trk.routers || []).length + " 路由" : "未就绪") +
    stat("HTTP / HTTPS 入口", (cfg.http_port || "-") + " / " + (cfg.https_port || "-")) +
    stat("飞牛主入口", (fnos.http_port || "-") + " / " + (fnos.https_port || "-")) +
    stat("基础域名 / 主页", (dom.base || "-") + " / " + (dom.fnos_host || "-")) +
    stat("别名域名", (dom.aliases || []).join(", ") || "无") +
    stat("代理条目", proxies.length + "（启用 " + proxies.filter(p => p.enabled).length + "）") +
    '</div></div>' +
    (ov.alerts && ov.alerts.length ? '<div class="card"><h2>预检提示</h2>' + ov.alerts.map(a => '<div class="alert ' + esc(a.level) + '">' + esc(a.text) + '</div>').join("") + '</div>' : "") +
    '<div class="card"><h2>全部反代理（' + proxies.length + '）</h2><p class="sub">来自飞牛主页、App Center、Docker、自定义与 TCP 的全部条目，统一在此查看与启停。</p>' +
    '<div class="row"><input id="filterProxies" class="filterInput" placeholder="筛选代理名称 / 域名 / 目标…" value="' + esc(proxyFilter) + '"></div>' +
    '<div class="item-list" id="proxyList">' + (proxies.length ? proxies.map(p =>
      '<div class="item" data-filter="' + esc((p.name + " " + (p.domains || []).join(" ") + " " + (p.target || "") + " " + (p.source || "")).toLowerCase()) + '"><div class="item-head">' + sourceTag(p.source) + '<span class="name">' + esc(p.name) + '</span>' +
      '<span class="meta">' + (p.domains || []).map(d => linkOf(urlOf(d, p.path_prefix || ""))).join(" || ") + ' → ' + linkOf(p.target) + '</span>' +
      '<span class="badge ' + (p.active ? "ok" : "warn") + '">' + (p.active ? "已代理" : "未加载") + '</span>' +
      (p.source === "fnos" || p.source === "wildcard" ? '<button class="ghost sm" data-go="entry">配置</button>' :
        p.source === "docker-label" ? '<span class="badge">由容器标签管理</span>' :
        (p.enabled
          ? '<button class="ghost sm toggleProxy" data-id="' + esc(p.id) + '" data-enabled="true">删除</button>'
          : '<button class="ghost sm toggleProxy" data-id="' + esc(p.id) + '" data-enabled="false">启用</button>') +
        '<button class="ghost sm delProxy" data-id="' + esc(p.id) + '">' + esc(tr("del")) + '</button>') +
      '</div><div class="item-body muted">' +
      (p.source === "docker-label" ? '此路由由容器 Docker labels 直接声明，不能在本页启停或删除；请修改容器上的 <code>traefik.*</code> 标签后重启容器。<br>' : '') +
      '中间件：' + esc((p.middlewares || []).join(", ") || "默认全局") + ' · 优先级 ' + esc(p.priority || 10) +
      (p.source === "tcp" ? '' : (() => {
        const al = (p.domains || []).flatMap(d => aliasHosts(d).map(a => urlOf(a, p.path_prefix || "")));
        return al.length ? '<br>别名 URL：' + al.map(linkOf).join(" || ") : '';
      })()) + '</div></div>'
    ).join("") : '<div class="muted">暂无代理条目，请到下方各模块添加</div>') + '</div></div>' +
    '<div class="card"><h2>入口速查</h2><div class="item-list">' + (entries.length ? entries.map(([n, u]) =>
      '<div class="item"><div class="item-head"><span class="name">' + esc(n) + '</span><span class="meta">' + linkOf(u) + '</span>' +
      '<a class="ghost sm btnlink" href="' + esc(u) + '" target="_blank" rel="noopener">' + esc(tr("open")) + '</a>' +
      '<button class="ghost sm copy" data-copy="' + esc(u) + '">' + esc(tr("copy")) + '</button></div></div>'
    ).join("") : '<div class="muted">尚未配置域名</div>') + '</div></div>';
}
function pageDirectory() {
  const rows = (ov.proxies || []).filter(p => p.enabled && p.source !== "tcp" && p.source !== "wildcard");
  return '<div class="card"><h2>服务目录</h2><p class="sub">' + esc(tr("readOnlyTip")) + '</p><div class="item-list">' +
    (rows.length ? rows.map(p => {
      const us = urlsFor((p.domains || [])[0] || "", p.path_prefix || "");
      return '<div class="item"><div class="item-head">' + sourceTag(p.source) + '<span class="name">' + esc(p.name) + '</span>' +
        '<span class="meta">' + us.map(linkOf).join(" || ") + '</span>' +
        '<a class="ghost sm btnlink" href="' + esc(us[0]) + '" target="_blank" rel="noopener">' + esc(tr("open")) + '</a>' +
        '<button class="sm copy" data-copy="' + esc(us[0]) + '">' + esc(tr("copy")) + '</button></div></div>';
    }).join("") : '<div class="muted">暂无已发布服务</div>') + '</div></div>';
}
function pageEntry() {
  const fnos = ov.fnos || {}, dom = ov.domain || {}, fw = (fnos.firewall_ports || []).join(", ");
  return '<div class="card"><h2>飞牛系统只读信息</h2><div class="grid">' +
    stat("HTTP 主入口", fnos.http_port) + stat("HTTPS 主入口", fnos.https_port) +
    stat("HTTPS Only（Traefik）", (cfg.wizard_https_only === "true" || cfg.wizard_https_only === true) ? "开" : "关") +
    stat("飞牛系统强制 HTTPS", fnos.force_https ? "开" : "关") + stat("防火墙端口", fw) +
    '</div><p class="sub">网关证书映射：' + esc((fnos.gateway_hosts || []).map(x => x.host).join(", ") || "无") + '</p></div>' +
    '<div class="card"><h2>域名与入口</h2><p class="sub">基础域名用于泛域名与子域名后缀；飞牛主页域名与 TCP HostSNI 保持一致。</p>' +
    '<div class="row">' + fld("wizard_base_domain", "基础域名（泛域名后缀）", cfg.wizard_base_domain || dom.base, "如 example.com") +
    fld("wizard_fnos_host", "飞牛主页域名", cfg.wizard_fnos_host || dom.fnos_host, "如 fn.example.com") + '</div>' +
    '<div class="row">' + fld("domain_aliases", "别名域名（逗号分隔）", (cfg.domain_aliases || dom.aliases || []).join(", "), "写入飞牛主页 Host 规则并在总览显示") + '</div>' +
    '<label class="check"><input type="checkbox" id="wizard_wildcard" ' + (isOn(cfg.wizard_wildcard) ? "checked" : "") + '> 启用泛域名兜底（*.' + esc(cfg.wizard_base_domain || dom.base) + '，ACME HTTP-01 不支持）</label>' +
    '<label class="check"><input type="checkbox" id="fnos_proxy_enabled" ' + (cfg.fnos_proxy_enabled === undefined || isOn(cfg.fnos_proxy_enabled) ? "checked" : "") + '> 生成飞牛系统主页反代</label>' +
    '<label class="check"><input type="checkbox" id="wizard_https_only" ' + (isOn(cfg.wizard_https_only) ? "checked" : "") + '> 启用 HTTPS Only</label>' +
    '<p class="sub">关闭时 HTTP 与 HTTPS 都直接反代（不跳转）；开启时 HTTP 一律跳转 HTTPS。</p>' +
    '<h3>端口与转发</h3><div class="row">' +
    fld("http_port", "Traefik HTTP 端口", cfg.http_port) + fld("https_port", "Traefik HTTPS 端口", cfg.https_port) +
    fld("fnos_http_port", "飞牛 HTTP 上游端口", cfg.fnos_http_port || fnos.http_port) +
    fld("fnos_https_port", "飞牛 HTTPS 上游端口", cfg.fnos_https_port || fnos.https_port) + '</div>' +
    '<div class="row">' + fld("wizard_tz", "时区", cfg.wizard_tz) + fld("trusted_ips", "可信 IP（逗号分隔）", (cfg.trusted_ips || []).join(", ")) +
    '<div class="field"><label for="tls_min_version">TLS 最低版本</label><select id="tls_min_version">' +
      [["VersionTLS11", "TLS 1.1（默认）"], ["VersionTLS12", "TLS 1.2"], ["VersionTLS13", "TLS 1.3"], ["VersionTLS10", "TLS 1.0"]].map(([v, l]) =>
        '<option value="' + v + '" ' + ((cfg.tls_min_version || "VersionTLS11") === v ? "selected" : "") + '>' + l + '</option>').join("") +
      '</select></div>' + '</div>' +
    '<p class="sub">TCP 透传 HostSNI 预览：<code>' + esc(cfg.wizard_fnos_host || dom.fnos_host) + '</code></p>' +
    '<p class="sub">TLS 最低版本默认兼容旧客户端；日志中 post-quantum（后量子）WRN 为 Traefik 3.8 提示性告警，非故障，不影响正常使用。</p>' +
    '<button id="saveCfg">' + esc(tr("save")) + '</button></div>';
}
function pageCerts() {
  const fnos = ov.fnos || {}, inv = fnos.cert_inventory || [], local = ov.certs || [];
  const tlsMode = cfg.wizard_tls_mode || "selfsigned";
  const modes = [["fnos", "飞牛证书中心直挂"], ["custom", "自有证书"], ["acme", "Let's Encrypt (ACME)"], ["selfsigned", "自签（默认）"]];
  return '<div class="card"><h2>TLS 模式</h2><p class="sub">泛域名需证书 SAN 覆盖 *.' + esc(cfg.wizard_base_domain || "") + '；ACME HTTP-01 不支持泛域名。</p>' +
    '<div class="chips">' + modes.map(([v, l]) =>
      '<label class="chip tls-chip ' + (tlsMode === v ? "on" : "") + '" id="tlsChip_' + v + '"><input type="radio" id="tlsmode_' + v + '" name="tlsmode" value="' + v + '" ' + (tlsMode === v ? "checked" : "") + '>' + esc(l) + '</label>'
    ).join("") + '</div>' +
    '<h3>飞牛证书中心清单</h3><div class="item-list">' + (inv.length ? inv.map(c =>
      '<div class="item"><div class="item-head"><span class="name">' + esc(c.domain) + '</span><span class="meta">' + esc((c.san || []).join(", ")) + ' · 到期 ' + esc(c.validTo ? new Date(c.validTo).toLocaleDateString() : "-") + '</span>' +
      '<button class="sm useCert" data-fc="' + esc(c.fullchain) + '" data-key="' + esc(c.privateKey) + '">选用</button></div></div>'
    ).join("") : '<div class="muted">未读取到证书中心清单</div>') + '</div>' +
    '<div class="row" style="margin-top:14px">' + fld("wizard_cert_host_dir", "证书挂载根目录", cfg.wizard_cert_host_dir || "/usr/trim/var/trim_connect/ssls") +
    fld("fnos_cert_fullchain", "选用 fullchain 路径", cfg.fnos_cert_fullchain) + fld("fnos_cert_key", "选用私钥路径", cfg.fnos_cert_key) + '</div>' +
    '<h3>自有证书 / ACME</h3><div class="row">' + fld("wizard_cert_file", "数据目录证书文件名", cfg.wizard_cert_file) + fld("wizard_key_file", "数据目录私钥文件名", cfg.wizard_key_file) +
    fld("wizard_acme_email", "ACME 邮箱", cfg.wizard_acme_email) +
    '<div class="field"><label>ACME 环境</label><select id="wizard_acme_ca"><option value="prod" ' + (cfg.wizard_acme_ca !== "staging" ? "selected" : "") + '>prod</option><option value="staging" ' + (cfg.wizard_acme_ca === "staging" ? "selected" : "") + '>staging</option></select></div></div>' +
    '<button id="saveCfg">' + esc(tr("save")) + '</button></div>' +
    '<div class="card"><h2>上传自有证书</h2><div class="row">' +
    '<div class="field"><label>证书 .crt/.pem</label><input type="file" id="certUpload"></div>' +
    '<div class="field"><label>私钥 .key</label><input type="file" id="keyUpload"></div>' +
    '<div class="field"><label>保存文件名</label><input id="certName" value="fullchain.pem"></div><button id="btnUpload">上传并启用</button></div>' +
    '<p class="sub">数据目录已有：' + esc(local.map(c => c.name).join(", ") || "暂无") + '</p></div>';
}
function pageAppCenter() {
  const base = (ov.domain || {}).base || cfg.wizard_base_domain || "";
  return '<div class="card"><h2>飞牛 App Center 已安装应用（' + apps.length + '）</h2>' +
    '<p class="sub">自动读取全部卷上的已安装应用并解析真实端口；勾选子域名代理即可生成 Traefik 路由。飞牛应用中心的「自定义 URL」仍需手动填写为建议地址。</p>' +
    '<div class="row"><input id="filterAppCenter" class="filterInput" placeholder="筛选应用名称 / 目录 / 端口…" value="' + esc(appFilter) + '"></div>' +
    '<div class="item-list" id="acList">' + (apps.length ? apps.map(a => {
      const r = a.proxy_route || {};
      const sub = r.subdomain || a.app_dir.toLowerCase().replace(/[^a-z0-9-]/g, "-");
      const host = subHost(sub, base);
      const url = urlOf(host, "");
      const aliases = aliasHosts(host).map(a => urlOf(a, ""));
      const portOk = /^\d{2,5}$/.test(String(a.port));
      const savedPort = (r.meta && r.meta.port) ? String(r.meta.port) : "";
      const shownPort = savedPort || (portOk ? a.port : "");
      const scheme = (r.meta && r.meta.scheme) || (String(r.target || "").startsWith("https://") ? "https" : "http");
      const insecure = r.servers_transport === "insecure-skip" || (r.meta && r.meta.insecure);
      return '<div class="item" data-filter="' + esc((a.title + " " + a.app_id + " " + a.app_dir + " " + a.port + " " + (a.container || "")).toLowerCase()) + '"><div class="item-head">' +
        '<span class="name">' + esc(a.title) + '</span>' +
        sourceTag("appcenter") + '<span class="badge">' + esc(a.allUsers ? "所有用户" : "仅管理员") + '</span>' +
        '<span class="meta"><code>' + esc(a.app_id) + '</code> · 端口 ' + esc(a.port || "待填") + ' · ' + esc(a.container || "本机服务") + '</span>' +
        '<a class="btnlink" href="' + esc(url) + '" target="_blank" rel="noopener">打开</a>' +
        '<button class="ghost sm copy" data-copy="' + esc(url) + '">复制建议 URL</button>' +
        (aliases.length ? '<button class="ghost sm copy" data-copy="' + esc(aliases.join(" || ")) + '">复制别名 URL</button>' : '') +
        '<button class="ghost sm acToggle" data-id="' + esc(a.app_id) + '">' + (r.enabled ? "展开编辑" : "启用子域名代理") + '</button></div>' +
        '<div class="item-body" style="display:none" data-acbody="' + esc(a.app_id) + '">' +
        '<div class="row">' + fld("acSub_" + a.app_id, "子域名", sub, "自动生成 " + subHost(sub, base)) +
        fld("acPort_" + a.app_id, "主机访问端口", shownPort, "以最后保存的端口为准；留空时自动读取应用端口") +
        '<div class="field"><label for="acScheme_' + esc(a.app_id) + '">后端协议</label><select id="acScheme_' + esc(a.app_id) + '">' +
        ['http', 'https'].map(v => '<option value="' + v + '" ' + (scheme === v ? "selected" : "") + '>' + v + '</option>').join("") + '</select></div></div>' +
        midChips("ac", a.app_id, r.middlewares || [], r.no_default_headers) +
        '<label class="check"><input type="checkbox" id="acInsecure_' + esc(a.app_id) + '" ' + (insecure ? "checked" : "") + '> 后端 HTTPS 自签证书（insecureSkipVerify）</label>' +
        '<div class="row"><label class="check"><input type="checkbox" class="acEnable" data-id="' + esc(a.app_id) + '" ' + (r.enabled ? "checked" : "") + '> 启用 Traefik 子域名代理</label>' +
        '<button class="sm acSave" data-id="' + esc(a.app_id) + '">保存</button></div>' +
        '<p class="sub">建议填入 App Center「自定义 URL」：' + linkOf(url) +
        (aliases.length ? '<br>别名 URL：' + aliases.map(linkOf).join(" || ") : '') + '</p></div></div>';
    }).join("") : '<div class="muted">未检测到已安装应用</div>') + '</div></div>';
}
function pageDocker() {
  const labelCount = dock.filter(c => c.label_routed).length;
  const groups = {};
  dock.forEach(c => { const g = c.compose_project || ""; (groups[g] = groups[g] || []).push(c); });
  const keys = Object.keys(groups).sort((a, b) => (a === "" ? 1 : 0) - (b === "" ? 1 : 0) || a.localeCompare(b));
  const renderItem = c => {
    const r = c.proxy_route || {};
    const ports = c.ports || [];
    const sub = r.subdomain || c.name.toLowerCase().replace(/[^a-z0-9-]/g, "-");
    const scheme = (r.meta && r.meta.scheme) || (String(r.target || "").startsWith("https://") ? "https" : "http");
    const ftext = (c.name + " " + c.image + " " + c.traefik_rule + " " + (c.compose_project || "") + " " + (c.label_routes || []).map(x => x.rule).join(" ")).toLowerCase();
    return '<div class="item" data-filter="' + esc(ftext) + '"><div class="item-head">' +
      '<span class="name">' + esc(c.name) + '</span>' + sourceTag("docker") +
      (c.label_routed ? '<span class="badge blue">标签已启用</span>' : '') +
      (c.state !== "running" ? '<span class="badge warn">' + esc(c.status || c.state) + '</span>' : '') +
      '<span class="meta">' + esc(c.image) + ' · ' + esc((c.networks || []).join(", ")) + '</span>' +
      '<span class="badge ' + (r.enabled || c.label_routed ? "ok" : "") + '">' + (r.enabled || c.label_routed ? "已代理" : "未代理") + '</span>' +
      (c.label_routed ? '' : '<button class="ghost sm dkToggle" data-name="' + esc(c.name) + '">展开配置</button>') + '</div>' +
      (c.label_routed ? '<div class="item-body" style="padding-top:6px">' + (c.label_routes || []).map(x =>
        '<div class="muted">标签路由 <code>' + esc(x.name) + '</code>：<code>' + esc(x.rule) + '</code></div>').join("") +
        '<p class="sub">此容器的 Traefik 路由由 Docker labels 直接声明，本页的启用/保存/删除不会修改或停用它。要改域名、端口或停用，请修改容器上的 <code>traefik.*</code> 标签并重启容器。</p></div>' : '') +
      (c.label_routed ? '' :
      '<div class="item-body" style="display:none" data-dkbody="' + esc(c.name) + '">' +
      '<div class="row">' +
      '<div class="field"><label>代理端口</label><select class="dkPort" data-name="' + esc(c.name) + '">' +
      (ports.length ? ports.map(p => '<option value="' + (p.public || p.private) + '" ' + (String((r.meta && r.meta.port) || "") === String(p.public || p.private) ? "selected" : "") + '>' + (p.public ? "宿主 " + p.public + " → " : "内部 ") + p.private + '</option>').join("") : '<option value="">无端口</option>') +
      '</select></div>' +
      fld("dkSub_" + c.name, "子域名", sub) +
      '<div class="field"><label for="dkScheme_' + esc(c.name) + '">后端协议</label><select id="dkScheme_' + esc(c.name) + '">' +
      ['http', 'https'].map(v => '<option value="' + v + '" ' + (scheme === v ? "selected" : "") + '>' + v + '</option>').join("") + '</select></div>' +
      '</div>' + midChips("dk", c.name, r.middlewares || [], r.no_default_headers) +
      '<label class="check"><input type="checkbox" id="dkInsecure_' + esc(c.name) + '" ' + (r.servers_transport === "insecure-skip" || (r.meta && r.meta.insecure) ? "checked" : "") + '> 后端 HTTPS 自签证书（insecureSkipVerify）</label>' +
      '<div class="row"><label class="check"><input type="checkbox" class="dkEnable" data-name="' + esc(c.name) + '" ' + (r.enabled ? "checked" : "") + '> 启用反代</label>' +
      '<button class="sm dkSave" data-name="' + esc(c.name) + '">应用</button>' +
      (r.id ? '<button class="ghost sm delProxy" data-id="' + esc(r.id) + '">删除代理</button>' : '') + '</div>' +
      '<p class="sub">目标：<code>' + esc(c.recommended_target || "") + '</code></p></div>') + '</div>';
  };
  return '<div class="card"><h2>Docker 自动发现（' + dock.length + '，' + keys.length + ' 个 compose 分组）</h2>' +
    '<p class="sub">按 Docker Compose 项目分组。包含通过 <code>traefik.enable</code> 标签启用的容器（' + labelCount + ' 个，已由 Docker provider 直接生效，无需在此重复建文件路由）。其余容器统一走 trim-default 网络：同网络用容器名直连，其他用 host.docker.internal。</p>' +
    '<div class="row"><input id="filterDocker" class="filterInput" placeholder="筛选 compose / 容器 / 镜像 / 标签规则…" value="' + esc(dockFilter) + '"></div>' +
    '<div id="dkList">' + (dock.length ? keys.map(g =>
      (() => {
        const items = groups[g] || [];
        const pmap = {};
        let anyProxy = false;
        items.forEach(c => {
          if ((c.proxy_route && c.proxy_route.enabled) || c.label_routed) anyProxy = true;
          (c.ports || []).forEach(p => { const n = Number(p.public || p.private); if (n > 0) pmap[n] = true; });
        });
        const pnums = Object.keys(pmap).map(Number).sort((a, b) => a - b);
        const gid = esc(String(g || "ungrouped").toLowerCase());
        return '<div class="group-wrap collapsed" id="grpWrap_' + gid + '" data-group="' + gid + '">' +
          '<div class="group-title"><span>' + esc(g || "未分组 / 独立容器") + '</span>' +
          '<span class="badge">' + items.length + '</span>' +
          '<span class="meta grp-ports">端口：' + esc(pnums.length ? pnums.join(", ") : "无") + '</span>' +
          '<span class="badge ' + (anyProxy ? "ok" : "") + '">' + (anyProxy ? "已代理" : "未代理") + '</span>' +
          '<button class="ghost sm grpToggle" id="grpToggle_' + gid + '">展开</button></div>' +
          '<div class="item-list">' + items.map(renderItem).join("") + '</div></div>';
      })()
    ).join("") : '<div class="muted">无容器</div>') + '</div></div>';
}
function pageCustom() {
  const rows = (cfg.routes || []).filter(r => r.source === "custom");
  const ed = editCustomId ? rows.find(r => (r.id || r.name) === editCustomId) : null;
  return '<div class="card"><h2>自定义反代理（' + rows.length + '）</h2><p class="sub">代理任意外部 http/https URL。后端若报 invalid_remote_addr，请到「中间件」页启用全局「strip-xff」。</p>' +
    '<div class="item-list">' + (rows.length ? rows.map(r =>
      '<div class="item"><div class="item-head"><span class="name">' + esc(r.name) + '</span>' +
      '<span class="meta">' + (r.domains || []).map(d => linkOf(urlOf(d, r.path_prefix || ""))).join(" || ") + ' → ' + linkOf(r.target) + '</span>' +
      '<a class="btnlink" href="' + esc(urlOf((r.domains || [])[0] || "", r.path_prefix || "")) + '" target="_blank" rel="noopener">打开</a>' +
      '<span class="badge ' + (r.enabled !== false ? "ok" : "warn") + '">' + (r.enabled !== false ? "启用" : "停用") + '</span>' +
      '<button class="ghost sm cuEdit" data-id="' + esc(r.id || r.name) + '">编辑</button>' +
      '<button class="ghost sm delProxy" data-id="' + esc(r.id || r.name) + '">' + esc(tr("del")) + '</button></div>' +
      '<div class="item-body muted">中间件：' + esc((r.middlewares || []).join(", ") || "默认全局") + ' · ' + esc(r.servers_transport || "默认 TLS 校验") +
      (() => { const al = (r.domains || []).flatMap(d => aliasHosts(d).map(a => urlOf(a, r.path_prefix || "")));
        return al.length ? '<br>别名 URL：' + al.map(linkOf).join(" || ") : ''; })() + '</div></div>'
    ).join("") : '<div class="muted">暂无自定义反代</div>') + '</div>' +
    '<h3>' + (ed ? "编辑自定义反代" : "新增自定义反代") + '</h3><p class="sub">代理任意外部 http/https URL；后端若报 invalid_remote_addr，请到「中间件」页启用全局「strip-xff」。</p><div class="row">' +
    fld("cu_name", "名称（英文）", ed ? ed.name : "") + fld("cu_sub", "子域名（或完整域名）", ed ? (ed.subdomain || (ed.domains || [])[0] || "") : "") +
    fld("cu_url", "外部 URL（http/https）", ed ? ed.target : "https://192.0.2.10:8006") + fld("cu_prefix", "路径前缀（可选）", ed ? (ed.path_prefix || "") : "") + '</div>' +
    midChips("cu", "new", ed ? ed.middlewares : [], ed ? ed.no_default_headers : false) +
    '<label class="check"><input type="checkbox" id="cu_insecure" ' + (ed && ed.servers_transport === "insecure-skip" ? "checked" : "") + '> 后端自签证书（insecureSkipVerify）</label>' +
    '<button id="btnAddCustom">' + (ed ? "保存修改" : "添加自定义反代") + '</button>' +
    (ed ? ' <button class="ghost" id="btnCancelCustom">取消编辑</button>' : '') + '</div>';
}
function pageMiddlewares() {
  const profiles = cfg.middleware_profiles || [], users = cfg.basic_auth_users || [];
  const routes = cfg.routes || [];
  return '<div class="card"><h2>逐路由中间件</h2><p class="sub">为任意代理选择中间件，可多选；保存后热加载。</p><div class="item-list">' +
    (routes.length ? routes.map(r =>
      '<div class="item"><div class="item-head">' + sourceTag(r.source) + '<span class="name">' + esc(r.name) + '</span>' +
      '<span class="meta"><code>' + esc((r.domains || []).join(" || ")) + '</code></span>' +
      '<button class="ghost sm rtMidSave" data-id="' + esc(r.id || r.name) + '">保存中间件</button></div>' +
      '<div class="item-body">' + midChips("rt", r.id || r.name, r.middlewares, r.no_default_headers) + '</div></div>'
    ).join("") : '<div class="muted">暂无路由</div>') + '</div></div>' +
    '<div class="card"><h2>命名中间件预设（' + profiles.length + '）</h2><p class="sub">预设会出现在所有页面的中间件选项中。</p><div class="item-list">' +
    (profiles.length ? profiles.map(p =>
      '<div class="item"><div class="item-head"><span class="name">' + esc(p.name) + '</span><span class="badge">' + esc(p.type) + '</span>' +
      '<span class="meta"><code>' + esc(JSON.stringify({headers:p.headers,prefixes:p.prefixes,host:p.host,regex:p.regex,replacement:p.replacement})) + '</code></span>' +
      '<button class="ghost sm delProfile" data-name="' + esc(p.name) + '">' + esc(tr("del")) + '</button></div></div>'
    ).join("") : '<div class="muted">暂无预设</div>') + '</div>' +
    '<h3>新增预设</h3><div class="row">' + fld("mp_name", "名称", "") +
    '<div class="field"><label>类型</label><select id="mp_type"><option value="headers">headers</option><option value="stripPrefix">stripPrefix</option><option value="fixHost">fixHost</option><option value="redirectRegex">redirectRegex</option></select></div>' +
    fld("mp_val", "值（headers: k=v 逗号分隔；prefix: /app；fixHost: 域名；redirect: 正则=>替换）", "") + '</div>' +
    '<button id="btnAddProfile">添加预设</button></div>' +
    '<div class="card"><h2>Dashboard、BasicAuth 与全局开关</h2>' +
    '<label class="check"><input type="checkbox" id="wizard_dashboard_enable" ' + (isOn(cfg.wizard_dashboard_enable) ? "checked" : "") + '> 启用远程 Dashboard' +
    (ov.dashboardUrl ? '（<a href="' + esc(ov.dashboardUrl) + '" target="_blank" rel="noopener">' + esc(ov.dashboardUrl) + '</a>）' : '') + '</label>' +
    '<div class="row">' + fld("wizard_dashboard_user", "Dashboard 账号", cfg.wizard_dashboard_user || "admin") + fld("wizard_dashboard_pass", "Dashboard 密码（留空保持原密码）", "") + '</div>' +
    '<h3>BasicAuth 用户</h3><p class="sub">' + esc(users.map(u => u.user).join(", ") || "暂无") + '</p>' +
    '<div class="row">' + fld("ba_user", "用户名", "") + fld("ba_pass", "密码（至少 6 位）", "") + '<button id="btnAddUser">' + esc(tr("add")) + '</button></div>' +
    '<h3>全局中间件链</h3>' +
    '<p class="sub">应用到所有 HTTP 路由（默认开启）；某个路由需单独调整时，到上方该路由的中间件勾选中取消“global-security（全局）”或另选其他项。</p>' +
    '<label class="check"><input type="checkbox" id="cors_enabled" ' + (cfg.cors_enabled ? "checked" : "") + '> CORS 响应头</label>' +
    '<label class="check"><input type="checkbox" id="xff_fix_enabled" ' + (cfg.xff_fix_enabled ? "checked" : "") + '> xff-fix 插件（真实客户端 IP；需能访问 plugins.traefik.io 与 GitHub，默认关闭）</label>' +
    '<label class="check"><input type="checkbox" id="waf_enabled" ' + (cfg.waf_enabled ? "checked" : "") + '> Coraza WAF 插件（需能访问 plugins.traefik.io 与 GitHub，默认关闭；内网/无外网环境请勿开启）</label>' +
    '<label class="check"><input type="checkbox" id="strip_xff_enabled" ' + (cfg.strip_xff_enabled ? "checked" : "") + '> strip-xff（全局清除 X-Forwarded-For；后端报 invalid_remote_addr 时启用）</label>' +
    '<button id="saveCfg">' + esc(tr("save")) + '</button></div>' +
    '<div class="card"><h2>TCP 透传（HostSNI 与飞牛主页一致）</h2><div class="item-list">' +
    (routes.filter(r => r.source === "tcp").map(r =>
      '<div class="item"><div class="item-head"><span class="name">' + esc(r.name) + '</span><span class="meta">SNI <code>' + esc(cfg.wizard_fnos_host || "") + '</code> → <code>' + esc(r.target) + '</code></span>' +
      '<button class="ghost sm delProxy" data-id="' + esc(r.id || r.name) + '">' + esc(tr("del")) + '</button></div></div>'
    ).join("") || '<div class="muted">暂无</div>') + '</div>' +
    '<div class="row" style="margin-top:12px">' + fld("t_name", "名称", "feiniu-grpc") + fld("t_addr", "目标地址", "host.docker.internal:" + (ov.fnos ? ov.fnos.https_port : 56667)) + '<button id="btnAddTcp">添加 TCP 透传</button></div></div>' +
    '<div class="card"><h2>导入参考 compose 配置</h2><textarea id="impText" placeholder="粘贴参考 external-service.yml / tcp-service.yml / middlewares.yml 内容"></textarea>' +
    '<div class="row" style="margin-top:10px"><button id="btnImpPreview" class="ghost">' + esc(tr("preview")) + '</button><button id="btnImpApply">' + esc(tr("apply")) + '</button></div><div id="impResult"></div></div>';
}
function pageDynamic() {
  const gen = dynName && dynName.startsWith("zz-generated-");
  return '<div class="card"><h2>动态配置文件（非常规设置）</h2>' +
    '<p class="sub">直接查看、编辑数据目录 dynamic/ 下的 YAML。zz-generated-* 由设置/路由生成器覆盖，仅供查看；请编辑 external-service.yml 或新建自定义 .yml 文件。保存后自动备份并交由 Traefik 热加载。</p>' +
    '<div class="chips">' + (dynFiles.length ? dynFiles.map(f =>
      '<label class="chip ' + (dynName === f.name ? "on" : "") + '"><input type="radio" name="dynfile" value="' + esc(f.name) + '" ' + (dynName === f.name ? "checked" : "") + '>' + esc(f.name) + (f.generated ? ' *' : '') + '</label>'
    ).join("") : '<span class="muted">暂无文件</span>') + '</div>' +
    (gen ? '<div class="alert warn">此文件由配置生成器自动覆盖，修改会在下次保存设置/路由时丢失。建议改对应设置页或编辑非生成文件。</div>' : '') +
    '<textarea id="dynEditor" spellcheck="false" placeholder="选择上方文件后显示内容">' + esc(dynContent) + '</textarea>' +
    '<div class="row"><button id="btnDynLoad">读取所选文件</button><button id="btnDynSave" ' + (gen ? "disabled" : "") + '>保存并校验</button>' +
    '<button id="btnDynReload" class="ghost">检查 Traefik 状态</button></div><div id="dynResult"></div></div>';
}
function pageLogs() {
  const trk = ov.traefik || {};
  return '<div class="card"><h2>Traefik 实时状态</h2><div class="grid">' +
    stat("Routers", (trk.routers || []).length) + stat("Services", (trk.services || []).length) +
    stat("Middlewares", (trk.middlewares || []).length) + stat("TLS 证书", trk.tls_certs || 0) +
    '</div><p class="sub">' + esc(trk.error || "数据来自 Traefik /api/rawdata") + '</p>' +
    (ov.dashboardUrl && isOn(cfg.wizard_dashboard_enable) ? '<p>Dashboard：<a id="btnDash" href="' + esc(ov.dashboardUrl) + '" target="_blank" rel="noopener">' + esc(ov.dashboardUrl) + '</a> <button class="ghost sm copy" data-copy="' + esc(ov.dashboardUrl) + '">' + esc(tr("copy")) + '</button></p>' : "") + '</div>' +
    '<div class="card"><h2>日志（data/traefik.log）</h2><button id="btnLogs" class="ghost">' + esc(tr("refresh")) + '</button><pre id="logBox">加载中...</pre></div>';
}
function pageSettings() {
  return '<div class="card"><h2>飞牛系统集成</h2><p class="sub">统一入口 <code>/app/narratorz-traefik-Application</code>；已移除多余的「服务目录」入口。</p>' +
    '<button id="btnOpenSettings" class="ghost" ' + (hasBridge() ? "" : "disabled") + '>' + esc(tr("fnosSettings")) + '</button>' +
    (!hasBridge() ? '<p class="sub">当前为独立浏览器环境，宿主桥不可用；请在飞牛桌面/App 内打开，或前往应用中心 → 应用设置。</p>' : "") + '</div>' +
    '<div class="card"><h2>数据与升级</h2><p class="sub">配置真相：数据目录 state.json；动态配置为 zz-generated-*.yml；升级保留 external-service.yml 与 certificates/。</p>' +
    '<button id="btnReload" class="ghost">重新生成并校验</button> ' +
    '<button id="btnRestart2" class="ghost">' + esc(tr("restart")) + '</button></div>';
}
function bindPage() {
  document.querySelectorAll(".copy").forEach(b => b.onclick = () => copyText(b.dataset.copy));
  document.querySelectorAll("[data-go]").forEach(b => b.onclick = () => { tab = b.dataset.go; render(); });
  document.querySelectorAll(".mid-chk").forEach(i => i.onchange = () => { i.parentElement.classList.toggle("on", i.checked); });
  document.querySelectorAll('input[name="dynfile"]').forEach(i => i.onchange = () => { dynName = i.value; loadDynamic(); });
  document.querySelectorAll(".toggleProxy").forEach(b => b.onclick = () =>
    b.dataset.enabled === "true"
      ? post("/routes/delete", {id: b.dataset.id}, "已删除代理")
      : post("/routes/toggle", {id: b.dataset.id, enabled: true}, "已启用代理"));
  document.querySelectorAll(".delProxy").forEach(b => b.onclick = () => {
    if (confirm("删除该代理？")) post("/routes/delete", {id: b.dataset.id}, "已删除代理");
  });
  const fp = document.getElementById("filterProxies");
  if (fp) fp.oninput = () => { proxyFilter = fp.value; filterList("proxyList", proxyFilter); };
  if (proxyFilter) filterList("proxyList", proxyFilter);
  const fa = document.getElementById("filterAppCenter");
  if (fa) fa.oninput = () => { appFilter = fa.value; filterList("acList", appFilter); };
  const fd = document.getElementById("filterDocker");
  if (fd) fd.oninput = () => { dockFilter = fd.value; filterList("dkList", dockFilter); };
  if (appFilter) filterList("acList", appFilter);
  if (dockFilter) filterList("dkList", dockFilter);
  const save = document.getElementById("saveCfg"); if (save) save.onclick = saveConfig;
  if (tab === "overview") bindOverview();
  if (tab === "certs") bindCerts();
  if (tab === "appcenter") bindAppCenter();
  if (tab === "docker") bindDocker();
  if (tab === "custom") bindCustom();
  if (tab === "middlewares") bindMiddlewares();
  if (tab === "dynamic") bindDynamic();
  if (tab === "logs") bindLogs();
  if (tab === "settings") bindSettings();
}
async function post(path, body, msg) {
  try { const r = await api(path, "POST", body); toast(msg || "已保存并热加载"); await load(); return r; }
  catch (e) { toast("操作失败: " + e.message, true); return null; }
}
function baseDomain() { return (ov.domain || {}).base || cfg.wizard_base_domain || ""; }
async function saveConfig() {
  const f = {};
  if (tab === "entry") {
    ["http_port","https_port","wizard_base_domain","wizard_fnos_host","fnos_http_port","fnos_https_port","wizard_tz","tls_min_version"].forEach(k => f[k] = val(k));
    f.trusted_ips = splitLines(val("trusted_ips"));
    f.domain_aliases = splitLines(val("domain_aliases"));
    f.wizard_wildcard = chk("wizard_wildcard") ? "true" : "false";
    f.fnos_proxy_enabled = chk("fnos_proxy_enabled") ? "true" : "false";
    f.wizard_https_only = chk("wizard_https_only") ? "true" : "false";
  } else if (tab === "certs") {
    const m = document.querySelector('input[name="tlsmode"]:checked');
    f.wizard_tls_mode = m ? m.value : "selfsigned";
    ["wizard_cert_host_dir","fnos_cert_fullchain","fnos_cert_key","wizard_cert_file","wizard_key_file","wizard_acme_email","wizard_acme_ca"].forEach(k => f[k] = val(k));
  } else if (tab === "middlewares") {
    f.wizard_dashboard_enable = chk("wizard_dashboard_enable") ? "true" : "false";
    f.wizard_dashboard_user = val("wizard_dashboard_user");
    if (val("wizard_dashboard_pass")) f.wizard_dashboard_pass = val("wizard_dashboard_pass");
    f.cors_enabled = chk("cors_enabled"); f.xff_fix_enabled = chk("xff_fix_enabled"); f.waf_enabled = chk("waf_enabled");
    f.strip_xff_enabled = chk("strip_xff_enabled");
  }
  await post("/config", f);
}
function bindOverview() {
}
function filterList(listId, keyword) {
  const box = document.getElementById(listId);
  if (!box) return;
  const kw = String(keyword || "").trim().toLowerCase();
  box.querySelectorAll(".item[data-filter]").forEach(el =>
    el.style.display = (!kw || el.dataset.filter.indexOf(kw) >= 0) ? "" : "none");
  box.querySelectorAll(".group-wrap").forEach(gw => {
    const any = Array.from(gw.querySelectorAll(".item[data-filter]")).some(el => el.style.display !== "none");
    gw.style.display = any ? "" : "none";
    if (kw && any) gw.classList.remove("collapsed");
  });
}
function bindTlsChips() {
  const chips = document.querySelectorAll(".tls-chip");
  chips.forEach(l => {
    l.addEventListener("click", e => {
      const i = document.getElementById("tlsmode_" + l.id.slice("tlsChip_".length));
      if (!i) return;
      e.preventDefault();
      document.querySelectorAll('input[name="tlsmode"]').forEach(o => { o.checked = (o === i); });
      chips.forEach(o => o.classList.toggle("on", o === l));
    });
  });
  document.querySelectorAll('input[name="tlsmode"]').forEach(i => i.addEventListener("change", () => {
    chips.forEach(l => l.classList.toggle("on", l.id === "tlsChip_" + i.value));
  }));
}
function bindCerts() {
  bindTlsChips();
  document.querySelectorAll(".useCert").forEach(b => b.onclick = () => {
    document.getElementById("fnos_cert_fullchain").value = b.dataset.fc;
    document.getElementById("fnos_cert_key").value = b.dataset.key;
    document.getElementById("wizard_cert_host_dir").value = "/usr/trim/var/trim_connect/ssls";
    document.querySelectorAll('input[name="tlsmode"]').forEach(o => { o.checked = (o.id === "tlsmode_fnos"); });
    document.querySelectorAll(".tls-chip").forEach(l => l.classList.toggle("on", l.id === "tlsChip_fnos"));
    toast("已选用 " + b.dataset.fc);
  });
  const btn = document.getElementById("btnUpload");
  if (btn) btn.onclick = async () => {
    const cf = document.getElementById("certUpload").files[0], kf = document.getElementById("keyUpload").files[0];
    if (!cf || !kf) return toast("请选择证书与私钥文件", true);
    const name = val("certName") || "fullchain.pem";
    await post("/certs", {certFile: name, keyFile: name.replace(/\.(pem|crt)$/i, "") + ".key", certPem: await cf.text(), keyPem: await kf.text()}, "证书已导入并启用");
  };
}
function cleanName(s) { return String(s || "").toLowerCase().replace(/[^a-z0-9-]+/g, "-").replace(/^-|-$/g, "") || "app"; }
async function bindAppCenter() {
  document.querySelectorAll(".acToggle").forEach(b => b.onclick = () => {
    const box = document.querySelector('[data-acbody="' + b.dataset.id + '"]');
    if (box) box.style.display = box.style.display === "none" ? "block" : "none";
  });
  document.querySelectorAll(".acSave").forEach(b => b.onclick = async () => {
    const id = b.dataset.id, sub = val("acSub_" + id), port = val("acPort_" + id);
    const en = document.querySelector('.acEnable[data-id="' + id + '"]').checked;
    const a = apps.find(x => x.app_id === id);
    if (!a || !sub || !/^\d{2,5}$/.test(port)) return toast("请填写子域名与有效主机端口", true);
    const oldId = (a.proxy_route && a.proxy_route.id) || "";
    if (!en) {
      if (oldId) await post("/routes/delete", {id: oldId}, "已取消代理并删除路由");
      else toast("未启用代理");
      return;
    }
    const name = cleanName(sub);
    const mm = pickedRouteMids("ac", id);
    const scheme = val("acScheme_" + id) === "https" ? "https" : "http";
    const insecure = chk("acInsecure_" + id);
    const target = (a.recommended_target && String(a.port) === String(port))
      ? withScheme(a.recommended_target, scheme) : scheme + "://host.docker.internal:" + port;
    post("/routes", {replace_id: oldId, route: {
      id: oldId || ("app-" + name), name: name, source: "appcenter", enabled: en, subdomain: sub,
      domains: [subHost(sub, baseDomain())], path_prefix: "", strip_prefix: false,
      target: target, entrypoints: ["websecure"], tls: true, priority: 10,
      middlewares: mm.middlewares, no_default_headers: mm.no_default_headers,
      servers_transport: insecure ? "insecure-skip" : "",
      meta: {app_id: id, app_dir: a.app_dir, title: a.title, port: port, scheme: scheme, insecure: insecure}
    }}, "App Center 代理已保存");
  });
}
async function bindDocker() {
  document.querySelectorAll(".grpToggle").forEach(b => b.onclick = () => {
    const gw = document.getElementById("grpWrap_" + b.id.slice("grpToggle_".length));
    if (!gw) return;
    const collapsed = gw.classList.toggle("collapsed");
    b.textContent = collapsed ? "展开" : "收起";
  });
  document.querySelectorAll(".dkToggle").forEach(b => b.onclick = () => {
    const box = document.querySelector('[data-dkbody="' + b.dataset.name + '"]');
    if (box) box.style.display = box.style.display === "none" ? "block" : "none";
  });
  document.querySelectorAll(".dkSave").forEach(b => b.onclick = async () => {
    const cname = b.dataset.name, c = dock.find(x => x.name === cname);
    if (!c) return;
    const port = document.querySelector('.dkPort[data-name="' + cname + '"]').value;
    const sub = val("dkSub_" + cname);
    const en = document.querySelector('.dkEnable[data-name="' + cname + '"]').checked;
    if (!port || !sub) return toast("请选择端口并填写子域名", true);
    const oldId = (c.proxy_route && c.proxy_route.id) || "";
    if (!en) {
      if (oldId) await post("/routes/delete", {id: oldId}, "已取消代理并删除路由");
      else toast("未启用代理");
      return;
    }
    const name = cleanName(sub);
    const sel = (c.ports || []).find(p => String(p.public || p.private) === String(port)) || {};
    const scheme = val("dkScheme_" + cname) === "https" ? "https" : "http";
    const insecure = chk("dkInsecure_" + cname);
    const target = scheme + "://" + ((c.networks || []).indexOf("trim-default") >= 0
      ? cname + ":" + (sel.private || port) : "host.docker.internal:" + port);
    const mm = pickedRouteMids("dk", cname);
    post("/routes", {replace_id: oldId, route: {
      id: oldId || ("dk-" + name), name: name, source: "docker", enabled: en, subdomain: sub,
      domains: [subHost(sub, baseDomain())], path_prefix: "", strip_prefix: false,
      target: target, entrypoints: ["websecure"], tls: true, priority: 10,
      middlewares: mm.middlewares, no_default_headers: mm.no_default_headers,
      servers_transport: insecure ? "insecure-skip" : "",
      meta: {container: cname, port: port, scheme: scheme, insecure: insecure}
    }}, "Docker 代理已保存");
  });
}
function bindCustom() {
  document.querySelectorAll(".cuEdit").forEach(b => b.onclick = () => {
    editCustomId = b.dataset.id;
    render();
    const card = document.getElementById("btnAddCustom");
    if (card) card.scrollIntoView && card.scrollIntoView({behavior: "smooth", block: "center"});
  });
  const cancel = document.getElementById("btnCancelCustom");
  if (cancel) cancel.onclick = () => { editCustomId = ""; render(); };
  const b = document.getElementById("btnAddCustom");
  if (b) b.onclick = () => {
    const name = cleanName(val("cu_name") || val("cu_sub"));
    const domains = [subHost(val("cu_sub"), baseDomain())], url = val("cu_url");
    if (!name || !url || domains[0].indexOf(".") < 0) return toast("请填写名称、子域名与外部 URL", true);
    const mm = pickedRouteMids("cu", "new");
    const old = editCustomId ? (cfg.routes || []).find(r => (r.id || r.name) === editCustomId) : null;
    const route = Object.assign({}, old || {}, {
      id: (old && old.id) || ("cu-" + name), name: name, source: "custom", enabled: old ? old.enabled !== false : true,
      subdomain: val("cu_sub"),
      domains: domains, path_prefix: val("cu_prefix"), strip_prefix: false,
      target: url, entrypoints: ["websecure"], tls: true, priority: 10,
      middlewares: mm.middlewares, no_default_headers: mm.no_default_headers,
      servers_transport: chk("cu_insecure") ? "insecure-skip" : ""
    });
    editCustomId = "";
    post("/routes", {replace_id: old ? (old.id || old.name) : "", route}, old ? "自定义反代已更新" : "自定义反代已添加");
  };
}
function bindMiddlewares() {
  document.querySelectorAll(".rtMidSave").forEach(b => b.onclick = () => {
    const rid = b.dataset.id, r = (cfg.routes || []).find(x => (x.id || x.name) === rid);
    if (!r) return;
    const mm = pickedRouteMids("rt", rid);
    post("/routes", {route: Object.assign({}, r, {middlewares: mm.middlewares, no_default_headers: mm.no_default_headers})}, "中间件已更新");
  });
  document.querySelectorAll(".delProfile").forEach(b => b.onclick = () => {
    if (confirm("删除中间件预设？")) post("/middlewares/delete", {name: b.dataset.name}, "已删除预设");
  });
  const bu = document.getElementById("btnAddUser");
  if (bu) bu.onclick = () => post("/auth", {user: val("ba_user"), pass: val("ba_pass")}, "BasicAuth 用户已保存");
  const bp = document.getElementById("btnAddProfile");
  if (bp) bp.onclick = () => {
    const name = cleanName(val("mp_name")), typ = val("mp_type"), raw = val("mp_val");
    if (!name || !raw) return toast("请填写名称与值", true);
    const p = {name: name, type: typ};
    if (typ === "headers") { p.headers = {}; splitLines(raw).forEach(x => { const i = x.indexOf("="); if (i > 0) p.headers[x.slice(0, i).trim()] = x.slice(i + 1).trim(); }); }
    else if (typ === "stripPrefix") p.prefixes = splitLines(raw);
    else if (typ === "fixHost") p.host = raw;
    else if (typ === "redirectRegex") { const i = raw.indexOf("=>"); p.regex = i > 0 ? raw.slice(0, i).trim() : raw; p.replacement = i > 0 ? raw.slice(i + 2).trim() : ""; }
    post("/middlewares", {profile: p}, "中间件预设已保存");
  };
  const bt = document.getElementById("btnAddTcp");
  if (bt) bt.onclick = () => {
    const name = cleanName(val("t_name") || "feiniu-grpc");
    post("/routes", {route: {
      id: "tcp-" + name, name: name, source: "tcp", enabled: true, subdomain: "",
      domains: [cfg.wizard_fnos_host || baseDomain()], path_prefix: "", target: val("t_addr"),
      entrypoints: ["websecure"], tls: true, passthrough: true, priority: 100, middlewares: []
    }}, "TCP 透传已添加");
  };
  const runImp = async (doApply) => {
    const content = val("impText");
    if (!content) return toast("请先粘贴配置内容", true);
    try {
      const d = await api("/reference/import", "POST", {content: content, apply: doApply});
      const p = d.preview || d;
      document.getElementById("impResult").innerHTML = '<div class="alert">可导入：HTTP 路由 ' + (p.routes || []).length + '，TCP 路由 ' + (p.tcp_routes || []).length + '，跳转 ' + (p.redirects || []).length + '，用户 ' + (p.basic_auth_users || []).length + '</div>';
      if (doApply) { toast("导入成功"); await load(); }
    } catch (e) { toast("导入失败: " + e.message, true); }
  };
  const pv = document.getElementById("btnImpPreview"), ap = document.getElementById("btnImpApply");
  if (pv) pv.onclick = () => runImp(false);
  if (ap) ap.onclick = () => { if (confirm("将导入的路由合并到当前配置？")) runImp(true); };
}
async function loadDynamic() {
  if (!dynName) return;
  try {
    const d = await api("/dynamic?file=" + encodeURIComponent(dynName));
    dynContent = d.content || "";
    const ed = document.getElementById("dynEditor");
    if (ed) ed.value = dynContent;
  } catch (e) { toast("读取文件失败: " + e.message, true); }
}
function bindDynamic() {
  const bl = document.getElementById("btnDynLoad"), bs = document.getElementById("btnDynSave"), br = document.getElementById("btnDynReload");
  if (bl) bl.onclick = loadDynamic;
  if (bs) bs.onclick = async () => {
    try {
      const d = await api("/dynamic", "POST", {file: dynName, content: val("dynEditor")});
      toast("已保存 " + d.saved + "（备份：" + (d.backup || "首次创建") + "）");
      await load();
      const r = await api("/traefik");
      document.getElementById("dynResult").innerHTML = '<div class="alert ' + (r.ok ? "" : "warn") + '">Traefik ' + (r.ok ? "配置状态正常，" + (r.routers || []).length + " 路由已加载" : "状态检查失败：" + esc(r.error)) + '</div>';
    } catch (e) { toast("保存失败: " + e.message, true); }
  };
  if (br) br.onclick = async () => {
    const r = await api("/traefik");
    document.getElementById("dynResult").innerHTML = '<div class="alert ' + (r.ok ? "" : "warn") + '">Traefik ' + (r.ok ? "正常 · " + (r.routers || []).length + " 路由" : "异常：" + esc(r.error)) + '</div>';
  };
}
async function fetchLogs() {
  try {
    const d = await api("/logs?lines=300");
    document.getElementById("logBox").textContent = (d.lines || []).join("\n") || "(日志为空)";
  } catch (e) { document.getElementById("logBox").textContent = "读取失败: " + e.message; }
}
function bindLogs() {
  const b = document.getElementById("btnLogs"); if (b) b.onclick = fetchLogs;
  fetchLogs();
}
function bindSettings() {
  document.getElementById("btnOpenSettings").onclick = openFnSettings;
  document.getElementById("btnReload").onclick = () => post("/reload", {}, "已重新生成并校验");
  const b2 = document.getElementById("btnRestart2");
  if (b2) b2.onclick = restartTraefik;
}
init();
