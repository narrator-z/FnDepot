import { TrimApp } from "./vendor/trim-web-app.bin";
import { t } from "./i18n.js";

const sdk = new TrimApp();
const BASE = location.pathname.indexOf("/app/traefik/dir") === 0 ? "/app/traefik/dir" : "/app/traefik";
const IS_DIR = BASE.endsWith("/dir");
let lang = "zh-CN", theme = "light", session = {}, ov = {}, cfg = {}, tab = IS_DIR ? "directory" : "overview";

const TABS = [
  ["overview", "navOverview"], ["entry", "navEntry"], ["certs", "navCerts"],
  ["routes", "navRoutes"], ["security", "navSecurity"], ["logs", "navLogs"], ["settings", "navSettings"]
];
const DIR_TABS = [["directory", "navOverview"]];

function esc(v) {
  return String(v == null ? "" : v).replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
}
function tr(k) { return t(k, lang); }
function toast(msg, isErr) {
  const box = document.getElementById("toast");
  const el = document.createElement("div");
  el.textContent = msg;
  if (isErr) el.className = "err";
  box.appendChild(el);
  setTimeout(() => el.remove(), 4200);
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
function copyText(s) {
  if (navigator.clipboard) navigator.clipboard.writeText(s).then(() => toast("已复制")).catch(() => toast(s));
  else toast(s);
}
function saveBtn(on, txt) {
  if (on) { const b = document.getElementById("saveCfg"); if (b) { b.disabled = true; b.textContent = "保存中..."; } }
  else { render(); if (txt) toast(txt); }
}

async function init() {
  try {
    const pc = await sdk.getPlatformConfig();
    if (pc && pc.language) lang = pc.language.toLowerCase().indexOf("zh") === 0 ? "zh-CN" : "en-US";
    if (pc && pc.theme) theme = pc.theme;
  } catch (e) {}
  document.documentElement.setAttribute("data-theme", theme);
  document.documentElement.lang = lang;
  if (sdk.isWeb === true && sdk.isStandaloneWeb === false) {
    try { sdk.$on("os/theme", d => { theme = (d && d.theme) || theme; document.documentElement.setAttribute("data-theme", theme); }); } catch (e) {}
    try { sdk.$on("os/language", d => { if (d && d.language) { lang = d.language.toLowerCase().indexOf("zh") === 0 ? "zh-CN" : "en-US"; render(); } }); } catch (e) {}
  }
  try { session = await api("/session"); } catch (e) { session = {isAdmin: false, readOnly: IS_DIR}; }
  document.getElementById("btnSettings").onclick = () => sdk.openAppSetting().catch(e => toast(String(e), true));
  document.getElementById("btnRefresh").onclick = () => load();
  await load();
}
async function load() {
  try {
    ov = await api("/overview");
    cfg = ov.state || {};
  } catch (e) {
    toast("加载失败: " + e.message, true);
    ov = {state: {}, fnos: {}, traefik: {}, docker: {containers: []}, certs: [], alerts: []};
    cfg = {};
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
  document.getElementById("pageTitle").textContent = esc((list.find(x => x[0] === tab) || [null, "navOverview"])[1] ? tr((list.find(x => x[0] === tab) || [null, "navOverview"])[1]) : "");
}
function render() {
  renderNav();
  const c = document.getElementById("content");
  const pages = {
    overview: pageOverview, directory: pageDirectory, entry: pageEntry, certs: pageCerts,
    routes: pageRoutes, security: pageSecurity, logs: pageLogs, settings: pageSettings
  };
  c.innerHTML = (pages[tab] || pageOverview)();
  bindPage();
}
function stat(label, value) {
  return '<div class="stat"><label>' + esc(label) + '</label><strong>' + esc(value == null ? "-" : value) + '</strong></div>';
}
function pageOverview() {
  const fnos = ov.fnos || {}, trk = ov.traefik || {}, dc = ov.docker || {};
  const alerts = (ov.alerts || []).map(a => '<div class="alert ' + esc(a.level) + '">' + esc(a.text) + '</div>').join("");
  const entries = [];
  if (cfg.wizard_domain) {
    entries.push(["飞牛主页", "https://" + cfg.wizard_domain]);
    if (cfg.wizard_dashboard_enable === "true") entries.push(["Traefik Dashboard", ov.dashboardUrl || ("https://traefik." + cfg.wizard_domain + "/dashboard")]);
  }
  (cfg.routes || []).forEach(r => {
    const u = "https://" + (r.domains || [])[0] + (r.path_prefix || "");
    entries.push([r.name, u]);
  });
  return '<div class="card"><h2>' + esc(tr("navOverview")) + '</h2><div class="grid">' +
    stat("Traefik 管理 API", trk.ok ? "在线 · " + (trk.routers || []).length + " 路由" : "未就绪") +
    stat("HTTP / HTTPS 入口", (cfg.http_port || "-") + " / " + (cfg.https_port || "-")) +
    stat("飞牛主入口", (fnos.http_port || "-") + " / " + (fnos.https_port || "-")) +
    stat("TLS 模式", cfg.wizard_tls_mode || "-") +
    stat("Docker 容器", (dc.containers || []).length) +
    stat("证书数量", (ov.certs || []).length) +
    '</div></div>' +
    (alerts ? '<div class="card"><h2>预检告警</h2>' + alerts + '</div>' : "") +
    '<div class="card"><h2>入口速查</h2><div class="scroll"><table><thead><tr><th>服务</th><th>访问地址</th><th></th></tr></thead><tbody>' +
    (entries.length ? entries.map(([n, u]) => '<tr><td>' + esc(n) + '</td><td><code>' + esc(u) + '</code></td><td><button class="ghost sm copy" data-copy="' + esc(u) + '">' + esc(tr("copy")) + '</button></td></tr>').join("") : '<tr><td colspan="3" class="muted">尚未配置域名或路由</td></tr>') +
    '</tbody></table></div></div>';
}
function pageDirectory() {
  const rows = (cfg.routes || []).filter(r => r.tls !== false);
  return '<div class="card"><h2>' + esc(tr("navOverview")) + '</h2><p class="muted">' + esc(tr("readOnlyTip")) + '</p>' +
    '<div class="scroll"><table><thead><tr><th>服务</th><th>访问地址</th><th></th></tr></thead><tbody>' +
    (rows.length ? rows.map(r => {
      const u = "https://" + (r.domains || [])[0] + (r.path_prefix || "");
      return '<tr><td>' + esc(r.name) + '</td><td><code>' + esc(u) + '</code></td><td><button class="sm copy" data-copy="' + esc(u) + '">' + esc(tr("copy")) + '</button></td></tr>';
    }).join("") : '<tr><td colspan="3" class="muted">暂无已发布服务</td></tr>') +
    '</tbody></table></div></div>';
}
function pageEntry() {
  const fnos = ov.fnos || {}, fw = (fnos.firewall_ports || []).join(", ");
  return '<div class="card"><h2>飞牛系统只读信息</h2><div class="grid">' +
    stat("HTTP 主入口", fnos.http_port) + stat("HTTPS 主入口", fnos.https_port) +
    stat("强制 HTTPS", fnos.force_https ? "开" : "关") + stat("防火墙放行端口", fw) +
    '</div><p class="muted">网关主机证书映射：' + esc((fnos.gateway_hosts || []).map(x => x.host).join(", ") || "无") + '</p></div>' +
    '<div class="card"><h2>入口与飞牛主页反代</h2>' +
    fld("http_port", "Traefik HTTP 端口", cfg.http_port, "如 80；与飞牛主入口冲突时请改端口") +
    fld("https_port", "Traefik HTTPS 端口", cfg.https_port, "如 443") +
    fld("wizard_domain", "基础域名", cfg.wizard_domain, "如 nas.example.com，用于飞牛主页与 Dashboard") +
    fld("domain_aliases", "别名域名（逗号分隔）", (cfg.domain_aliases || []).join(", "), "生成 Host(a) || Host(b) 多域名规则") +
    fld("wizard_tz", "时区", cfg.wizard_tz, "Asia/Shanghai") +
    fld("fnos_http_port", "飞牛主页反代 · HTTP 上游", cfg.fnos_http_port || fnos.http_port, "飞牛 nginx 实际 HTTP 端口") +
    fld("fnos_https_port", "飞牛主页反代 · HTTPS 上游", cfg.fnos_https_port || fnos.https_port, "飞牛 nginx 实际 HTTPS 端口") +
    '<label class="check"><input type="checkbox" id="wizard_https_only" ' + (cfg.wizard_https_only === "true" ? "checked" : "") + '> 启用 HTTPS Only（HTTP 301 跳转 HTTPS）</label>' +
    '<label class="check"><input type="checkbox" id="fnos_proxy_enabled" ' + (cfg.fnos_proxy_enabled !== "false" ? "checked" : "") + '> 生成飞牛系统主页反代</label>' +
    fld("trusted_ips", "X-Forwarded-* 可信 IP（逗号分隔）", (cfg.trusted_ips || []).join(", "), "含内网与上游代理 IP") +
    fld("tls_min_version", "TLS 最低版本", cfg.tls_min_version || "VersionTLS13") +
    '<button id="saveCfg">' + esc(tr("save")) + '</button></div>';
}
function fld(id, label, value, help) {
  return '<div class="field"><label for="' + id + '">' + esc(label) + '</label><input id="' + id + '" value="' + esc(value == null ? "" : value) + '">' +
    (help ? '<span class="muted">' + esc(help) + '</span>' : '') + '</div>';
}
function pageCerts() {
  const fnos = ov.fnos || {}, inv = fnos.cert_inventory || [], local = ov.certs || [];
  const modes = [["fnos", "飞牛证书中心直挂（推荐）"], ["custom", "自有证书（上传到数据目录）"], ["acme", "Let's Encrypt (ACME)"], ["selfsigned", "自签证书（默认）"]];
  return '<div class="card"><h2>TLS 模式</h2><div class="row">' +
    modes.map(([v, l]) => '<label class="check"><input type="radio" name="tlsmode" value="' + v + '" ' + (cfg.wizard_tls_mode === v ? "checked" : "") + '> ' + esc(l) + '</label>').join("") +
    '</div><p class="muted">飞牛证书中心直挂以只读方式挂载证书目录进 Traefik 容器；续期后更新权威路径即可热加载，无需复制私钥。</p>' +
    '<h3>飞牛证书中心清单（只读）</h3><div class="scroll"><table><thead><tr><th>域名</th><th>SAN</th><th>有效期至</th><th>启用</th><th></th></tr></thead><tbody>' +
    (inv.length ? inv.map(c => '<tr><td>' + esc(c.domain) + '</td><td>' + esc((c.san || []).join(", ")) + '</td><td>' + esc(c.validTo ? new Date(c.validTo).toLocaleDateString() : "-") + '</td><td>' + (c.used ? "是" : "否") + '</td><td><button class="sm useCert" data-fc="' + esc(c.fullchain) + '" data-key="' + esc(c.privateKey) + '">选用</button></td></tr>').join("") : '<tr><td colspan="5" class="muted">未读取到证书中心清单</td></tr>') +
    '</tbody></table></div>' +
    '<div class="row" style="margin-top:14px">' + fld("wizard_cert_host_dir", "证书挂载根目录（compose 挂载，改后需重启容器）", cfg.wizard_cert_host_dir || "/usr/trim/var/trim_connect/ssls") +
    fld("fnos_cert_fullchain", "当前选用 fullchain 路径", cfg.fnos_cert_fullchain) + fld("fnos_cert_key", "当前选用私钥路径", cfg.fnos_cert_key) + '</div>' +
    '<h3>自有证书 / ACME</h3><div class="row">' +
    fld("wizard_cert_file", "数据目录证书文件名", cfg.wizard_cert_file || "fullchain.pem") +
    fld("wizard_key_file", "数据目录私钥文件名", cfg.wizard_key_file || "privkey.pem") +
    fld("wizard_acme_email", "ACME 邮箱", cfg.wizard_acme_email) +
    '<div class="field"><label>ACME 环境</label><select id="wizard_acme_ca"><option value="prod" ' + (cfg.wizard_acme_ca !== "staging" ? "selected" : "") + '>prod</option><option value="staging" ' + (cfg.wizard_acme_ca === "staging" ? "selected" : "") + '>staging</option></select></div></div>' +
    '<button id="saveCfg">' + esc(tr("save")) + '</button></div>' +
    '<div class="card"><h2>上传自有证书（自动校验配对）</h2><div class="row">' +
    '<div class="field"><label>证书 .crt/.pem</label><input type="file" id="certUpload"></div>' +
    '<div class="field"><label>私钥 .key</label><input type="file" id="keyUpload"></div>' +
    '<div class="field"><label>保存文件名</label><input id="certName" value="fullchain.pem"></div>' +
    '<button id="btnUpload">上传并启用</button></div>' +
    '<h3>数据目录已有文件</h3><div class="scroll"><table><thead><tr><th>文件</th><th>Subject</th><th>到期</th></tr></thead><tbody>' +
    (local.length ? local.map(c => '<tr><td>' + esc(c.name) + '</td><td>' + esc(c.subject) + '</td><td>' + esc(c.notAfter) + '</td></tr>').join("") : '<tr><td colspan="3" class="muted">暂无</td></tr>') +
    '</tbody></table></div></div>';
}
function pageRoutes() {
  const routes = cfg.routes || [], tcps = cfg.tcp_routes || [], disc = ov.docker || {};
  return '<div class="card"><h2>HTTP 路由（' + routes.length + '）</h2><div class="scroll"><table><thead><tr><th>名称</th><th>域名 / 路径</th><th>后端</th><th>优先级</th><th></th></tr></thead><tbody>' +
    (routes.length ? routes.map(r => '<tr><td>' + esc(r.name) + '</td><td><code>' + esc((r.domains || []).join(" || ")) + (r.path_prefix ? " && PathPrefix(" + esc(r.path_prefix) + ")" : "") + '</code></td><td><code>' + esc(r.target) + '</code></td><td>' + esc(r.priority || 10) + '</td><td><button class="sm ghost delRoute" data-id="' + esc(r.id || r.name) + '">' + esc(tr("del")) + '</button></td></tr>').join("") : '<tr><td colspan="5" class="muted">暂无路由</td></tr>') +
    '</tbody></table></div>' +
    '<h3>新增 / 编辑路由</h3><div class="row">' +
    fld("r_name", "名称（英文）", "") + fld("r_domains", "域名（逗号分隔）", cfg.wizard_domain || "") +
    fld("r_prefix", "路径前缀（可选）", "") + fld("r_target", "后端地址", "http://host.docker.internal:8080") +
    fld("r_priority", "优先级", "10") + '</div>' +
    '<label class="check"><input type="checkbox" id="r_strip"> 剥离路径前缀 stripPrefix</label>' +
    '<label class="check"><input type="checkbox" id="r_pass" checked> passHostHeader</label>' +
    '<button id="btnAddRoute">' + esc(tr("add")) + '</button></div>' +
    '<div class="card"><h2>飞牛 App Center 映射向导</h2><p class="muted">App Center「自定义 URL」只是入口跳转地址，不自带反代。填写其访问端口/路径/自定义 URL，生成 Traefik 路由与建议填写值。</p>' +
    '<div class="row">' + fld("m_port", "访问端口", "") + fld("m_path", "访问路径", "") + fld("m_url", "自定义 URL", "") +
    '<div class="field"><label>映射模式</label><select id="m_mode"><option value="path">路径模式 PathPrefix</option><option value="subdomain">子域名模式</option></select></div>' +
    '<button id="btnMap">' + esc(tr("preview")) + '</button></div><div id="mapResult"></div></div>' +
    '<div class="card"><h2>TCP 透传（FN Connect / 飞牛 gRPC）</h2><div class="scroll"><table><thead><tr><th>名称</th><th>HostSNI</th><th>目标</th><th></th></tr></thead><tbody>' +
    (tcps.length ? tcps.map(r => '<tr><td>' + esc(r.name) + '</td><td>' + esc(r.sni) + '</td><td><code>' + esc(r.address) + '</code></td><td><button class="sm ghost delTcp" data-id="' + esc(r.id || r.name) + '">' + esc(tr("del")) + '</button></td></tr>').join("") : '<tr><td colspan="4" class="muted">暂无 TCP 路由</td></tr>') +
    '</tbody></table></div><div class="row" style="margin-top:12px">' +
    fld("t_name", "名称", "feiniu-grpc") + fld("t_sni", "HostSNI 域名", cfg.wizard_domain ? "fn." + cfg.wizard_domain : "") +
    fld("t_addr", "目标地址", "host.docker.internal:" + (ov.fnos ? ov.fnos.https_port : 56667)) +
    '<button id="btnAddTcp">' + esc(tr("add")) + '</button></div></div>' +
    '<div class="card"><h2>Docker 自动发现（' + (disc.containers || []).length + '）</h2><div class="scroll"><table><thead><tr><th>容器</th><th>镜像</th><th>网络</th><th>traefik.enable</th></tr></thead><tbody>' +
    (disc.containers || []).map(c => '<tr><td>' + esc(c.name) + '</td><td>' + esc(c.image) + '</td><td>' + esc((c.networks || []).join(", ")) + '</td><td>' + esc(c.traefik_enable || "-") + '</td></tr>').join("") +
    '</tbody></table></div></div>' +
    '<div class="card"><h2>导入参考 compose 配置</h2><p class="muted">粘贴参考 external-service.yml / tcp-service.yml / middlewares.yml 内容，自动转换 http://:PORT、双域名、中间件开关与 TCP 透传，并剥离个性化密码哈希。</p>' +
    '<textarea id="impText" placeholder="在此粘贴参考 compose 的 YAML 内容..."></textarea>' +
    '<div class="row" style="margin-top:10px"><button id="btnImpPreview" class="ghost">' + esc(tr("preview")) + '</button><button id="btnImpApply">' + esc(tr("apply")) + '</button></div><div id="impResult"></div></div>';
}
function pageSecurity() {
  const users = cfg.basic_auth_users || [], reds = cfg.redirects || [];
  return '<div class="card"><h2>Dashboard 与 BasicAuth</h2>' +
    '<label class="check"><input type="checkbox" id="wizard_dashboard_enable" ' + (cfg.wizard_dashboard_enable === "true" ? "checked" : "") + '> 启用远程 Dashboard（https://traefik.域名/dashboard + 密码）</label>' +
    '<div class="row">' + fld("wizard_dashboard_user", "Dashboard 账号", cfg.wizard_dashboard_user || "admin") +
    fld("wizard_dashboard_pass", "Dashboard 密码（留空保持原密码）", "") + '</div>' +
    '<h3>通用 BasicAuth 用户</h3><div class="scroll"><table><thead><tr><th>用户</th></tr></thead><tbody>' +
    users.map(u => '<tr><td>' + esc(u.user) + '</td></tr>').join("") + '</tbody></table></div>' +
    '<div class="row" style="margin-top:10px">' + fld("ba_user", "用户名", "") + fld("ba_pass", "密码（至少 6 位）", "") + '<button id="btnAddUser">' + esc(tr("add")) + '</button></div>' +
    '<button id="saveCfg">' + esc(tr("save")) + '</button></div>' +
    '<div class="card"><h2>中间件链与插件</h2>' +
    '<label class="check"><input type="checkbox" id="cors_enabled" ' + (cfg.cors_enabled ? "checked" : "") + '> 启用 CORS 响应头（参考 compose 默认开启）</label>' +
    '<label class="check"><input type="checkbox" id="xff_fix_enabled" ' + (cfg.xff_fix_enabled ? "checked" : "") + '> 启用 xff-fix 插件（需 experimental.plugins 已配置）</label>' +
    '<label class="check"><input type="checkbox" id="waf_enabled" ' + (cfg.waf_enabled ? "checked" : "") + '> 启用 Coraza WAF 插件（需 experimental.plugins 已配置）</label>' +
    '<p class="muted">官方 traefik:latest 可加载远程插件；本地插件 traefik-xff-to-xrealip 需预编译镜像，故默认关闭。</p>' +
    '<button id="saveCfg">' + esc(tr("save")) + '</button></div>' +
    '<div class="card"><h2>别名域名跳转</h2><div class="scroll"><table><thead><tr><th>正则</th><th>替换</th></tr></thead><tbody>' +
    (reds.length ? reds.map(r => '<tr><td><code>' + esc(r.regex) + '</code></td><td><code>' + esc(r.replacement) + '</code></td></tr>').join("") : '<tr><td colspan="2" class="muted">暂无</td></tr>') +
    '</tbody></table></div></div>';
}
function pageLogs() {
  const trk = ov.traefik || {};
  return '<div class="card"><h2>Traefik 实时状态</h2><div class="grid">' +
    stat("Routers", (trk.routers || []).length) + stat("Services", (trk.services || []).length) +
    stat("Middlewares", (trk.middlewares || []).length) + stat("TLS 证书", trk.tls_certs || 0) +
    '</div><p class="muted">' + esc(trk.error || "数据来自 Traefik /api/rawdata") + '</p>' +
    (ov.dashboardUrl ? '<p><button class="ghost" id="btnDash">' + esc(ov.dashboardUrl) + '</button></p>' : "") + '</div>' +
    '<div class="card"><h2>运行日志（data/traefik.log）</h2><button id="btnLogs" class="ghost">' + esc(tr("refresh")) + '</button><pre id="logBox">加载中...</pre></div>';
}
function pageSettings() {
  return '<div class="card"><h2>飞牛系统集成</h2><p class="muted">本应用走统一网关 /app/traefik，管理入口仅管理员可见；普通用户可通过「Traefik 服务目录」查看已发布地址。</p>' +
    '<button id="btnOpenSettings" class="ghost">' + esc(tr("fnosSettings")) + '</button></div>' +
    '<div class="card"><h2>数据与升级</h2><p class="muted">配置真相：数据目录 state.json；动态配置为 zz-generated-*.yml；旧版 external-service.yml 与 certificates/ 在升级时保留。每次重生成自动备份最近 5 份。</p>' +
    '<button id="btnReload" class="ghost">重新生成并校验</button></div>';
}
function bindPage() {
  document.querySelectorAll(".copy").forEach(b => b.onclick = () => copyText(b.dataset.copy));
  const save = document.getElementById("saveCfg");
  if (save) save.onclick = saveConfig;
  const bs = document.getElementById("btnSettings");
  if (bs) bs.onclick = () => sdk.openAppSetting().catch(e => toast(String(e), true));
  if (tab === "entry") bindEntry();
  if (tab === "certs") bindCerts();
  if (tab === "routes") bindRoutes();
  if (tab === "security") bindSecurity();
  if (tab === "logs") bindLogs();
  if (tab === "settings") bindSettings();
}
async function post(path, body, msg) {
  saveBtn(true);
  try { const r = await api(path, "POST", body); toast(msg || "已保存并热加载"); await load(); return r; }
  catch (e) { toast("操作失败: " + e.message, true); render(); return null; }
}
async function saveConfig() {
  const f = {};
  if (tab === "entry") {
    ["http_port","https_port","wizard_domain","wizard_tz","fnos_http_port","fnos_https_port","trusted_ips","tls_min_version"].forEach(k => f[k] = val(k));
    f.domain_aliases = splitLines(val("domain_aliases"));
    f.wizard_https_only = chk("wizard_https_only") ? "true" : "false";
    f.fnos_proxy_enabled = chk("fnos_proxy_enabled") ? "true" : "false";
  } else if (tab === "certs") {
    const m = document.querySelector('input[name="tlsmode"]:checked');
    f.wizard_tls_mode = m ? m.value : "selfsigned";
    ["wizard_cert_host_dir","fnos_cert_fullchain","fnos_cert_key","wizard_cert_file","wizard_key_file","wizard_acme_email","wizard_acme_ca"].forEach(k => f[k] = val(k));
  } else if (tab === "security") {
    f.wizard_dashboard_enable = chk("wizard_dashboard_enable") ? "true" : "false";
    f.wizard_dashboard_user = val("wizard_dashboard_user");
    if (val("wizard_dashboard_pass")) f.wizard_dashboard_pass = val("wizard_dashboard_pass");
    f.cors_enabled = chk("cors_enabled");
    f.xff_fix_enabled = chk("xff_fix_enabled");
    f.waf_enabled = chk("waf_enabled");
  }
  await post("/config", f);
}
function bindEntry() {}
function bindCerts() {
  document.querySelectorAll(".useCert").forEach(b => b.onclick = () => {
    const m = document.querySelector('input[name="tlsmode"][value="fnos"]');
    if (m) m.checked = true;
    document.getElementById("fnos_cert_fullchain").value = b.dataset.fc;
    document.getElementById("fnos_cert_key").value = b.dataset.key;
    document.getElementById("wizard_cert_host_dir").value = "/usr/trim/var/trim_connect/ssls";
    toast("已选用 " + b.dataset.fc);
  });
  const btn = document.getElementById("btnUpload");
  if (btn) btn.onclick = async () => {
    const cf = document.getElementById("certUpload").files[0], kf = document.getElementById("keyUpload").files[0];
    if (!cf || !kf) return toast("请选择证书与私钥文件", true);
    const name = val("certName") || "fullchain.pem";
    const keyName = name.replace(/\.(pem|crt)$/i, "") + ".key";
    try {
      await post("/certs", {certFile: name, keyFile: keyName, certPem: await cf.text(), keyPem: await kf.text()}, "证书已导入并启用");
    } catch (e) {}
  };
}
function bindRoutes() {
  const add = document.getElementById("btnAddRoute");
  if (add) add.onclick = () => post("/routes", {route: {
    id: "r-" + val("r_name"),
    name: val("r_name"),
    domains: splitLines(val("r_domains")),
    path_prefix: val("r_prefix"),
    strip_prefix: chk("r_strip"),
    target: val("r_target"),
    entrypoints: ["websecure"],
    tls: true,
    pass_host_header: chk("r_pass"),
    priority: parseInt(val("r_priority") || "10", 10)
  }}, "路由已保存");
  document.querySelectorAll(".delRoute").forEach(b => b.onclick = () => {
    if (confirm("删除该路由？")) post("/routes/delete", {id: b.dataset.id}, "路由已删除");
  });
  const addTcp = document.getElementById("btnAddTcp");
  if (addTcp) addTcp.onclick = () => post("/tcp/routes", {route: {
    id: "t-" + val("t_name"), name: val("t_name"), sni: val("t_sni"),
    address: val("t_addr"), entrypoints: ["websecure"], passthrough: true
  }}, "TCP 路由已保存");
  document.querySelectorAll(".delTcp").forEach(b => b.onclick = () => {
    if (confirm("删除该 TCP 路由？")) post("/tcp/routes/delete", {id: b.dataset.id}, "TCP 路由已删除");
  });
  const map = document.getElementById("btnMap");
  if (map) map.onclick = async () => {
    const q = "?port=" + encodeURIComponent(val("m_port")) + "&path=" + encodeURIComponent(val("m_path")) +
      "&url=" + encodeURIComponent(val("m_url")) + "&mode=" + encodeURIComponent(val("m_mode"));
    try {
      const d = await api("/appcenter/map" + q);
      document.getElementById("mapResult").innerHTML =
        '<div class="alert">Traefik 规则：<code>' + esc(d.label) + '</code><br>后端：<code>' + esc(d.target) + '</code><br>' +
        'App Center「自定义 URL」建议填写：<code>' + esc(d.appcenter_custom_url) + '</code> ' +
        '<button class="sm copy" data-copy="' + esc(d.appcenter_custom_url) + '">' + esc(tr("copy")) + '</button><br>' +
        '<button class="sm" id="btnMapApply">生成 Traefik 路由</button></div>';
      document.querySelector("#mapResult .copy").onclick = e => copyText(e.target.dataset.copy);
      document.getElementById("btnMapApply").onclick = () => post("/routes", {route: {
        id: "r-" + d.name, name: d.name, domains: d.domains, path_prefix: d.path_prefix,
        strip_prefix: d.strip_prefix, target: d.target || "http://host.docker.internal:" + val("m_port"),
        entrypoints: ["websecure"], tls: true, pass_host_header: true, priority: 20,
        note: "App Center 映射"
      }}, "已生成路由，请到飞牛应用中心填写建议自定义 URL");
    } catch (e) { toast("映射失败: " + e.message, true); }
  };
  const prev = document.getElementById("btnImpPreview"), apply = document.getElementById("btnImpApply");
  const runImp = async (doApply) => {
    const content = val("impText");
    if (!content) return toast("请先粘贴配置内容", true);
    try {
      const d = await api("/reference/import", "POST", {content: content, apply: doApply});
      const p = d.preview || d;
      document.getElementById("impResult").innerHTML =
        '<div class="alert">可导入：HTTP 路由 ' + (p.routes || []).length + '，TCP 路由 ' + (p.tcp_routes || []).length +
        '，跳转 ' + (p.redirects || []).length + '，BasicAuth 用户 ' + (p.basic_auth_users || []).length + '</div>';
      if (doApply) { toast("导入成功"); await load(); }
    } catch (e) { toast("导入失败: " + e.message, true); }
  };
  if (prev) prev.onclick = () => runImp(false);
  if (apply) apply.onclick = () => { if (confirm("将导入的路由合并到当前配置？")) runImp(true); };
}
function bindSecurity() {
  const b = document.getElementById("btnAddUser");
  if (b) b.onclick = () => post("/auth", {user: val("ba_user"), pass: val("ba_pass")}, "BasicAuth 用户已保存");
}
async function fetchLogs() {
  try {
    const d = await api("/logs?lines=300");
    document.getElementById("logBox").textContent = (d.lines || []).join("\n") || "(日志为空)";
  } catch (e) { document.getElementById("logBox").textContent = "读取失败: " + e.message; }
}
function bindLogs() {
  const b = document.getElementById("btnLogs");
  if (b) b.onclick = fetchLogs;
  const d = document.getElementById("btnDash");
  if (d) d.onclick = () => sdk.openURL(ov.dashboardUrl, "_blank").catch(() => copyText(ov.dashboardUrl));
  fetchLogs();
}
function bindSettings() {
  const o = document.getElementById("btnOpenSettings");
  if (o) o.onclick = () => sdk.openAppSetting().catch(e => toast(String(e), true));
  const r = document.getElementById("btnReload");
  if (r) r.onclick = () => post("/reload", {}, "已重新生成并校验");
}
init();
