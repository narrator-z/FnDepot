// 最小 DOM + 模拟 API 测试：验证所有页面渲染与主要交互（无浏览器依赖）
import fs from "fs";
import path from "path";
import os from "os";
import { pathToFileURL } from "url";

const uiDir = path.resolve(process.argv[2] || "app/ui");
const indexHtml = fs.readFileSync(path.join(uiDir, "index.html"), "utf8");
if (!indexHtml.includes('src="/app/narratorz-traefik-Application/app.js"') || !indexHtml.includes('href="/app/narratorz-traefik-Application/styles.css"') || !indexHtml.includes('src="/app/narratorz-traefik-Application/logo.png"') || !indexHtml.includes('id="btnRestart"')) {
  console.error("INDEX ASSET PATH FAIL: 必须使用绝对路径 /app/narratorz-traefik-Application/（网关 URL 无尾斜杠）");
  process.exit(1);
}
const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "traefik-ui-test-"));
fs.writeFileSync(path.join(tmp, "sdk.mjs"), 'export class TrimApp { constructor(){ this.isWeb=true; this.isStandaloneWeb=false; this.initPromise=Promise.resolve(); } async getPlatformConfig(){ return {language:"zh-CN",theme:"light"}; } $on(){} openAppSetting(){return Promise.resolve();} openURL(){return Promise.resolve();} }');
let src = fs.readFileSync(path.join(uiDir, "app.js"), "utf8")
  .replace('./vendor/trim-web-app.bin', path.join(tmp, "sdk.mjs"))
  .replace('./i18n.js', path.join(uiDir, "i18n.js"));
src += '\nglobalThis.__pages={pageOverview,pageDirectory,pageEntry,pageCerts,pageAppCenter,pageDocker,pageCustom,pageMiddlewares,pageDynamic,pageLogs,pageSettings};\n';
src += 'globalThis.__bind={bindPage,bindOverview,bindAppCenter,bindDocker,bindCustom,bindMiddlewares,bindDynamic,bindCerts,bindLogs,bindSettings,saveConfig,setTab:function(t){tab=t;},baseDomain,midChips,pickedMids};\n';
const appFile = path.join(tmp, "app.mjs");
fs.writeFileSync(appFile, src);

class Elem {
  constructor(tag="div"){ this.tagName=tag; this.children=[]; this.attrs={}; this.dataset={};
    this._html=""; this.value=""; this.checked=false; this.disabled=false; this.style={}; this.files=[]; this.onclick=null; this.onchange=null; this.textContent=""; }
  get classList(){
    const self=this;
    const sync=()=>new Set((self.attrs.class||"").split(/\s+/).filter(Boolean));
    return {
      add(c){const s=sync(); s.add(c); self.attrs.class=[...s].join(" ");},
      remove(c){const s=sync(); s.delete(c); self.attrs.class=[...s].join(" ");},
      contains(c){return sync().has(c);},
      toggle(c,force){const s=sync(); const on=force===undefined?!s.has(c):!!force; if(on)s.add(c); else s.delete(c); self.attrs.class=[...s].join(" "); return on;}
    };
  }
  set innerHTML(v){ this._html=String(v); all.splice(0); Object.keys(byClass).forEach(k=>delete byClass[k]); Object.keys(byName).forEach(k=>delete byName[k]); parseHtml(this._html); }
  get innerHTML(){ return this._html; }
  setAttribute(k,v){ this.attrs[k]=v; } getAttribute(k){ return this.attrs[k]; }
  appendChild(c){ this.children.push(c); } remove(){}
  querySelectorAll(s){ return document.querySelectorAll(s); }
  querySelector(s){ return document.querySelector(s); }
  addEventListener(k,fn){ this["on"+k]=fn; }
}
const ids={}, byClass={}, byName={}, all=[];
function parseHtml(html){
  const re=/<([a-z0-9]+)([^>]*)>/gi; let m, curMid="";
  while((m=re.exec(html))){
    const attrs=m[2]; const e=new Elem(m[1]); e.attrs.class=(attrs.match(/\bclass="([^"]*)"/)||["",""])[1]||""; all.push(e);
    const cls=(attrs.match(/\bclass="([^"]*)"/)||["",""])[1].trim().split(/\s+/).filter(Boolean);
    const id=(attrs.match(/\bid="([^"]*)"/)||["",""])[1];
    const name=(attrs.match(/\bname="([^"]*)"/)||["",""])[1];
    const did=(attrs.match(/\bdata-id="([^"]*)"/)||["",""])[1];
    const dn=(attrs.match(/\bdata-name="([^"]*)"/)||["",""])[1];
    for(const dm of attrs.matchAll(/data-([\w-]+)="([^"]*)"/g)) e.dataset[dm[1]]=dm[2];
    const dg=(attrs.match(/\bdata-midgroup="([^"]*)"/)||["",""])[1];
    if(id){ e.id=id; ids[id]=e; }
    if(did) e.dataset.id=did; if(dn) e.dataset.name=dn;
    if(dg){ e.dataset.midgroup=dg; curMid=dg; }
    if(m[1].toLowerCase()==="div" && !dg) curMid="";
    if(m[1].toLowerCase()==="input" && !dg) e.dataset.midgroup=curMid;
    cls.forEach(c=>(byClass[c]=byClass[c]||[]).push(e));
    if(name){ (byName[name]=byName[name]||[]).push(e); e.name=name; }
    if(/\bchecked\b/.test(attrs)) e.checked=true;
    if(/\bdisabled\b/.test(attrs)) e.disabled=true;
    const v=(attrs.match(/\bvalue="([^"]*)"/)||["",""])[1]; if(v) e.value=v;
  }
}
function matchOne(e,sel){
  const m=sel.match(/^#([\w-]+)$/); if(m) return e.id===m[1];
  const p=sel.match(/^\.([\w-]+)(?:\[data-(id|name|midgroup)="([^"]+)"\])?$/);
  if(p) return (e.attrs.class||"").split(/\s+/).indexOf(p[1])>=0 && (!p[2] || e.dataset[p[2]]===p[3]);
  const parts=sel.match(/\[([\w-]+)="([^"]+)"\]/g)||[];
  if(parts.length){ return parts.every(part=>{ const [,k,v]=part.match(/\[([\w-]+)="([^"]+)"\]/);
    if(k==="value") return e.value===v;
    if(k.startsWith("data-")) return e.dataset[k.slice(5)]===v;
    return e[k]===v || e.attrs[k]===v; }); }
  if(sel==="input") return e.tagName==="input";
  return false;
}
const document={
  documentElement:new Elem("html"),
  getElementById(id){ return ids[id] || (ids[id]=new Elem()); },
  createElement(t){ return new Elem(t); },
  querySelectorAll(sel){
    if(sel==="button") return byClass.__nav||[];
    if(sel.includes(" ") && sel.indexOf("input[value=")>0){
      const g=(sel.match(/data-midgroup="([^"]+)"/)||["",""])[1], v=(sel.match(/input\[value="([^"]+)"\]/)||["",""])[1];
      return all.filter(e=>e.dataset.midgroup===g && e.value===v);
    }
    if(sel.includes(" ")){
      const [p1,p2]=sel.split(/\s+/);
      const group=document.querySelectorAll(p1).filter(g=>g.tagName!=="input");
      return group.flatMap(g=>{
        const cls=p2.match(/^\.([\w-]+)/);
        return cls ? (byClass[cls[1]]||[]).filter(x=>x.dataset.midgroup===g.dataset.midgroup && x.checked) : [];
      });
    }
    return all.filter(e=>matchOne(e,sel));
  },
  querySelector(sel){ return this.querySelectorAll(sel)[0]||null; }
};
globalThis.document=document;
globalThis.location={pathname:"/app/narratorz-traefik-Application"};
globalThis.window={scrollTo(){}};
globalThis.confirm=()=>true;
const posts=[];
const data={
  "/api/session":{isAdmin:true,username:"1000",readOnly:false,hasUid:true},
    "/api/overview":{dashboardUrl:"https://traefik.example.com:50443/dashboard",state:{wizard_base_domain:"example.com",wizard_fnos_host:"fn.example.com",domain_aliases:["example.org"],http_port:"50080",https_port:"50443",wizard_wildcard:true,wizard_dashboard_enable:true,wizard_https_only:true,routes:[{id:"cu-web",name:"web",source:"custom",enabled:true,subdomain:"web",domains:["web.example.com"],path_prefix:"/p",target:"http://192.0.2.11:16601",middlewares:["strip-xff"],no_default_headers:false,servers_transport:""}],middleware_profiles:[]},
    fnos:{http_port:16666,https_port:56667,firewall_ports:[80,443],cert_inventory:[{domain:"example.com",fullchain:"/usr/trim/var/trim_connect/ssls/fullchain.pem",privateKey:"/usr/trim/var/trim_connect/ssls/privkey.pem",san:["example.com","*.example.com"],validTo:"2027-01-01T00:00:00Z"}],gateway_hosts:[]},
    traefik:{ok:true,routers:["fnos-system-https@file"],services:[],middlewares:[],tls_certs:1},
    certs:[],alerts:[],proxies:[{id:"cu-web",source:"custom",name:"web",enabled:true,active:true,domains:["web.example.com"],target:"http://192.0.2.11:16601",middlewares:[],priority:10},{id:"dk-note",source:"docker",name:"note",enabled:false,active:false,domains:["note.example.com"],target:"http://192.0.2.12:22300",middlewares:[],priority:10}],domain:{base:"example.com",fnos_host:"fn.example.com",aliases:["example.org"],wildcard:false},
    available_middlewares:["global-security","basic-auth","strip-xff"]},
    "/api/apps/installed":{ok:true,apps:[{app_id:"1panel.Application",app_dir:"1panel",title:"1Panel",port:"18090",url:"/",protocol:"http",container:"1Panel",networks:["docker_default"],proxy_route:null},
    {app_id:"WeKnora.Application",app_dir:"weknora",title:"WeKnora",port:"18081",url:"",protocol:"http",container:"",networks:[],proxy_route:{id:"app-weknora",enabled:true,subdomain:"weknora",meta:{app_id:"WeKnora.Application",port:"58080"}}},
    {app_id:"Gitea.Application",app_dir:"gitea",title:"Gitea",port:"${port}",url:"",protocol:"http",container:"Gitea",networks:["trim-default"],proxy_route:null}]},
  "/api/discovery/docker":{ok:true,containers:[{name:"ntfy",image:"binwiederhier/ntfy",networks:["trim-default"],ports:[{private:80,public:12380}],recommended_target:"http://ntfy:12380",proxy_route:null,label_routed:true,compose_project:"notify",label_routes:[{name:"ntfy",rule:"Host(`ntfy.example.com`)"}]},{name:"other",image:"nginx",networks:["trim-default"],ports:[{private:80,public:8080}],recommended_target:"http://other:80",proxy_route:null,label_routes:[],compose_project:"webstack"},{name:"other2",image:"nginx",networks:["trim-default"],ports:[{private:9000,public:19000}],recommended_target:"http://other2:9000",proxy_route:{id:"dk-other2",enabled:true},label_routes:[],compose_project:"webstack"},{name:"solo-app",image:"alpine",networks:["trim-default"],ports:[{private:3000}],recommended_target:"http://host.docker.internal:3000",proxy_route:null,label_routes:[],compose_project:"solo"}]},
  "/api/dynamic":{files:[{name:"zz-generated-http.yml",size:123,mtime:1,generated:true},{name:"external-service.yml",size:88,mtime:2,generated:false}]},
  "/api/dynamic?file=external-service.yml":{name:"external-service.yml",content:"http:\n  routers: {}",generated:false},
  "/api/logs?lines=300":{lines:["level=info msg=ready"]},
  "/api/traefik":{ok:true,routers:["fnos-system-https@file"]}
};
globalThis.fetch=async (u,opt)=>{
  const p=u.replace("/app/narratorz-traefik-Application","");
  if(opt&&opt.method==="POST"){ posts.push({path:p,body:JSON.parse(opt.body)}); return {ok:true,status:200,json:async()=>({ok:true,saved:"external-service.yml",backup:"",traefik:{ok:true,routers:[]},lines:[]})}; }
  return {ok:true,status:200,json:async()=>data[p]||{ok:true}};
};
await import(pathToFileURL(appFile).href);
await new Promise(r=>setTimeout(r,60));
let errs=0;
if(document.getElementById("badge").textContent!=="管理员") { errs++; console.error("SESSION LOAD FAIL"); }
const show=(n)=>{ document.getElementById("content").innerHTML=globalThis.__pages[n](); };
for(const [name,fn] of Object.entries(globalThis.__pages)){
  try { show(name); const html=document.getElementById("content").innerHTML; if(typeof html!=="string"||html.length<50) throw new Error("empty html"); console.log("RENDER OK",name,html.length); }
  catch(e){ errs++; console.error("RENDER FAIL",name,e.message); }
}
// App Center: 展开并保存 1Panel（含自定义中间件）
show("pageAppCenter"); globalThis.__bind.bindAppCenter();
ids["acSub_1panel.Application"].value="panel";
ids["acPort_1panel.Application"].value="18090";
const acEnable=document.querySelector('.acEnable[data-id="1panel.Application"]'); acEnable.checked=true;
document.querySelector('[data-midgroup="ac|1panel.Application"] input[value="basic-auth"]').checked=true;
document.querySelector('.acSave[data-id="1panel.Application"]').onclick();
show("pageDocker"); globalThis.__bind.bindDocker();
if(document.querySelector('.dkSave[data-name="ntfy"]') || document.querySelector('.dkEnable[data-name="ntfy"]')) { errs++; console.error("DOCKER LABEL CONTROLS SHOULD BE HIDDEN"); }
ids["dkSub_other"].value="other";
document.querySelector('.dkPort[data-name="other"]').value="8080";
document.querySelector('.dkEnable[data-name="other"]').checked=true;
document.querySelector('.dkSave[data-name="other"]').onclick();
show("pageCustom"); globalThis.__bind.bindCustom();
ids["cu_name"].value="pve"; ids["cu_sub"].value="pve"; ids["cu_url"].value="https://192.0.2.10:8006";

document.getElementById("btnAddCustom").onclick();
// Dynamic editor
show("pageDynamic"); globalThis.__bind.bindPage(); globalThis.__bind.bindDynamic();
const dynRadio=document.querySelector('input[name="dynfile"][value="external-service.yml"]'); dynRadio.onchange();
document.getElementById("dynEditor").value="http:\n  routers: {}\n";
document.getElementById("btnDynSave").onclick();
await new Promise(r=>setTimeout(r,50));
console.log("POSTS",JSON.stringify(posts));
if(posts.length!==4) { errs++; console.error("POST COUNT FAIL",posts.length); }
const mids=posts.slice(0,3).map(p=>p.body.route.middlewares);
if(mids[0].indexOf("basic-auth")<0 || mids[1].length!==0 || mids[2].length!==0){ errs++; console.error("MIDDLEWARE PICK FAIL",JSON.stringify(mids)); }
if(posts.slice(0,3).some(p=>p.body.route.no_default_headers!==false)){ errs++; console.error("DEFAULT GLOBAL MIDDLEWARE FLAG FAIL"); }
if(posts.slice(0,3).some(p=>["secure-headers","global-security","xff2realip","my-waf"].some(x=>(p.body.route.middlewares||[]).indexOf(x)>=0))){ errs++; console.error("LEGACY MIDDLEWARE LEAK"); }
if(posts[3].path!=="/api/dynamic" || posts[3].body.file!=="external-service.yml"){ errs++; console.error("DYNAMIC POST FAIL"); }
// 新增交互断言：TLS 下拉、Docker 标签路由、首页复制、自定义编辑/删除、筛选框
show("pageEntry"); if(!document.getElementById("content").innerHTML.includes('<select id="tls_min_version"')) { errs++; console.error("TLS SELECT FAIL"); }
show("pageDocker"); if(!document.getElementById("content").innerHTML.includes("标签已启用")) { errs++; console.error("DOCKER LABEL BADGE FAIL"); }
show("pageOverview"); globalThis.__bind.bindPage();
if(!byClass.copy || !byClass.copy.length) { errs++; console.error("COPY BUTTON FAIL"); }
show("pageCustom"); globalThis.__bind.bindCustom();
if(!byClass.cuEdit || !byClass.delProxy) { errs++; console.error("CUSTOM EDIT/DEL BUTTON FAIL"); }
if(byClass.cuEdit[0]) { byClass.cuEdit[0].onclick(); if(!document.getElementById("btnCancelCustom")) { errs++; console.error("CUSTOM EDIT FORM FAIL"); } }
show("pageOverview"); globalThis.__bind.bindPage();
const ovHtml=document.getElementById("content").innerHTML;
if(!ovHtml.includes(":50443") || !ovHtml.includes("example.org")) { errs++; console.error("URL PORT/ALIAS FAIL"); }
if(!ovHtml.includes("docker-label")) { /* label badge is via sourceTag in docker label rows */ }
show("pageMiddlewares"); if(!document.getElementById("strip_xff_enabled")) { errs++; console.error("GLOBAL STRIP_XFF FAIL"); }
if(!ovHtml.includes('target="_blank"')) { errs++; console.error("LINK TARGET FAIL"); }
show("pageDocker"); const dkHtml=document.getElementById("content").innerHTML;
if(dkHtml.includes("compose 项目：")) { errs++; console.error("DOCKER GROUP PREFIX FAIL"); }
if(!dkHtml.includes("group-wrap") || !dkHtml.includes("grpToggle")) { errs++; console.error("DOCKER GROUP CONTROL FAIL"); }
const hdrOf = g => { const seg = dkHtml.split('id="grpWrap_' + g + '"')[1] || ""; return seg.split("item-list")[0]; };
const hNotify = hdrOf("notify"), hWeb = hdrOf("webstack"), hSolo = hdrOf("solo");
if(!hNotify.includes("已代理") || !hNotify.includes("端口：12380")) { errs++; console.error("DOCKER GRP NOTIFY SUMMARY FAIL", hNotify); }
if(!hWeb.includes("已代理") || !hWeb.includes("端口：8080, 19000")) { errs++; console.error("DOCKER GRP WEB SUMMARY FAIL", hWeb); }
if(!hSolo.includes("未代理") || !hSolo.includes("端口：3000")) { errs++; console.error("DOCKER GRP SOLO SUMMARY FAIL", hSolo); }
show("pageDocker"); globalThis.__bind.bindDocker();
const gw0 = ids["grpWrap_webstack"], tg0 = ids["grpToggle_webstack"];
if(!gw0 || !tg0) { errs++; console.error("DOCKER GROUP ELEM FAIL"); }
else {
  if(!gw0.classList.contains("collapsed")) { errs++; console.error("DOCKER GROUP NOT DEFAULT COLLAPSED"); }
  tg0.onclick();
  if(gw0.classList.contains("collapsed") || tg0.textContent!=="收起") { errs++; console.error("DOCKER EXPAND FAIL"); }
  tg0.onclick();
  if(!gw0.classList.contains("collapsed") || tg0.textContent!=="展开") { errs++; console.error("DOCKER COLLAPSE BACK FAIL"); }
}
show("pageCerts"); globalThis.__bind.bindCerts();
const tlsChips=byClass["tls-chip"]||[];
const onChips=tlsChips.filter(l=>l.classList.contains("on"));
if(tlsChips.length!==4) { errs++; console.error("TLS CHIP COUNT FAIL",tlsChips.length); }
else if(onChips.length!==1) { errs++; console.error("TLS CHIP INIT FAIL",onChips.length); }
else {
  const acme=tlsChips[2];
  acme.onclick({preventDefault(){}});
  if(!document.getElementById("tlsmode_acme").checked) { errs++; console.error("TLS CHIP SELECT FAIL"); }
  if(!acme.classList.contains("on") || tlsChips[0].classList.contains("on")) { errs++; console.error("TLS CHIP VISUAL FAIL"); }
}
const useBtn=byClass.useCert && byClass.useCert[0];
if(!useBtn) { errs++; console.error("CERT USE BUTTON FAIL"); }
else {
  useBtn.onclick();
  if(!document.getElementById("tlsmode_fnos").checked) { errs++; console.error("CERT USE RADIO FAIL"); }
  if(!document.getElementById("tlsChip_fnos").classList.contains("on")) { errs++; console.error("CERT USE CHIP FAIL"); }
  if(document.getElementById("fnos_cert_fullchain").value !== "/usr/trim/var/trim_connect/ssls/fullchain.pem") { errs++; console.error("CERT USE INPUT FAIL"); }
}
show("pageCustom"); globalThis.__bind.bindCustom();
byClass.cuEdit[0].onclick();
document.getElementById("btnAddCustom").onclick();
await new Promise(r=>setTimeout(r,30));
const editPost=posts[posts.length-1];
if(!editPost || editPost.path!=="/api/routes" || editPost.body.replace_id!=="cu-web" || editPost.body.route.id!=="cu-web") { errs++; console.error("CUSTOM EDIT REPLACE FAIL", JSON.stringify(editPost)); }
// trusted_ips 必须以数组提交（服务端拒绝字符串）
show("pageEntry"); globalThis.__bind.bindPage(); globalThis.__bind.setTab("entry");
ids["trusted_ips"].value="192.0.2.10, 10.0.0.0/8";
document.getElementById("saveCfg").onclick();
await new Promise(r=>setTimeout(r,30));
const cfgPost=posts[posts.length-1];
if(!cfgPost || cfgPost.path!=="/api/config" || !Array.isArray(cfgPost.body.trusted_ips) || cfgPost.body.trusted_ips.length!==2) { errs++; console.error("TRUSTED_IPS ARRAY FAIL", JSON.stringify(cfgPost && cfgPost.body && cfgPost.body.trusted_ips)); }
// 布尔型向导值（true / "true"）都应正确渲染为勾选
show("pageEntry");
if(!document.getElementById("wizard_wildcard").checked || !document.getElementById("wizard_https_only").checked) { errs++; console.error("BOOL WIZARD CHECKBOX FAIL"); }
show("pageMiddlewares");
if(!document.getElementById("wizard_dashboard_enable").checked) { errs++; console.error("BOOL DASHBOARD CHECKBOX FAIL"); }
// App Center 显示最后保存的端口，而不是探测到的端口
show("pageAppCenter"); globalThis.__bind.bindAppCenter();
if(ids["acPort_WeKnora.Application"].value!=="58080") { errs++; console.error("SAVED PORT DISPLAY FAIL", ids["acPort_WeKnora.Application"].value); }
// 取消勾选并保存 = 删除路由（不产生 enabled=false 的残留）
const beforeDel=posts.length;
document.querySelector('.acEnable[data-id="WeKnora.Application"]').checked=false;
await document.querySelector('.acSave[data-id="WeKnora.Application"]').onclick();
await new Promise(r=>setTimeout(r,60));
if(posts.length!==beforeDel+1 || posts[beforeDel].path!=="/api/routes/delete" || posts[beforeDel].body.id!=="app-weknora") { errs++; console.error("APP CENTER UNCHECK DELETE FAIL", JSON.stringify(posts.slice(beforeDel))); }
show("pageDocker"); await globalThis.__bind.bindDocker();
const beforeDkDel=posts.length;
document.querySelector('.dkEnable[data-name="other2"]').checked=false;
document.querySelector('.dkPort[data-name="other2"]').value="19000";
ids["dkSub_other2"].value="other2";
await document.querySelector('.dkSave[data-name="other2"]').onclick();
await new Promise(r=>setTimeout(r,60));
if(posts.length!==beforeDkDel+1 || posts[beforeDkDel].path!=="/api/routes/delete" || posts[beforeDkDel].body.id!=="dk-other2") { errs++; console.error("DOCKER UNCHECK DELETE FAIL", JSON.stringify(posts.slice(beforeDkDel))); }
// 总览：启用路由显示「删除」，停用路由显示「启用」
show("pageOverview"); globalThis.__bind.bindPage();
await new Promise(r=>setTimeout(r,60));
const delBtn=byClass.toggleProxy.find(b=>b.dataset.enabled==="true");
const enBtn=byClass.toggleProxy.find(b=>b.dataset.enabled==="false");
const ovHtml2=document.getElementById("content").innerHTML;
if(!delBtn || !enBtn || !ovHtml2.includes("data-enabled=\"true\">删除") || !ovHtml2.includes("data-enabled=\"false\">启用")) { errs++; console.error("OVERVIEW TOGGLE BUTTON FAIL"); }
const beforeOvDel=posts.length;
if(delBtn) delBtn.onclick();
await new Promise(r=>setTimeout(r,60));
if(!posts[beforeOvDel] || posts[beforeOvDel].path!=="/api/routes/delete") { errs++; console.error("OVERVIEW DELETE FAIL"); }
if(enBtn) enBtn.onclick();
await new Promise(r=>setTimeout(r,60));
if(!posts[beforeOvDel+1] || posts[beforeOvDel+1].path!=="/api/routes/toggle" || posts[beforeOvDel+1].body.enabled!==true) { errs++; console.error("OVERVIEW ENABLE FAIL"); }
// 其余交互入口逐一触发，确保无未绑定/抛错
show("pageAppCenter"); globalThis.__bind.bindAppCenter();
document.querySelector('.acToggle[data-id="1panel.Application"]').onclick();
show("pageDocker"); globalThis.__bind.bindDocker();
document.querySelector('.dkToggle[data-name="other2"]').onclick();
show("pageMiddlewares"); globalThis.__bind.bindMiddlewares();
document.querySelector('.rtMidSave[data-id="cu-web"]').onclick();
document.querySelector('.delProfile[data-name="my-hdr"]') && document.querySelector('.delProfile[data-name="my-hdr"]').onclick();
ids["mp_name"].value="my-req"; ids["mp_type"].value="headers"; ids["mp_val"].value="X-A=1";
document.getElementById("btnAddProfile").onclick();
ids["ba_user"].value="bob"; ids["ba_pass"].value="secret123";
document.getElementById("btnAddUser").onclick();
ids["t_name"].value="grpc2"; ids["t_addr"].value="host.docker.internal:56667";
document.getElementById("btnAddTcp").onclick();
ids["impText"].value="http:\n  routers: {}";
document.getElementById("btnImpPreview").onclick();
document.getElementById("btnImpApply").onclick();
await new Promise(r=>setTimeout(r,30));
show("pageDynamic"); globalThis.__bind.bindDynamic();
document.getElementById("btnDynLoad").onclick();
document.getElementById("btnDynReload").onclick();
show("pageLogs"); globalThis.__bind.bindLogs();
show("pageSettings"); globalThis.__bind.bindSettings();
document.getElementById("btnReload").onclick();
document.getElementById("btnRestart2").onclick();
document.getElementById("btnOpenSettings").onclick();
show("pageOverview"); globalThis.__bind.bindPage();
byClass.copy && byClass.copy[0] && byClass.copy[0].onclick();
ids["filterProxies"].value="web";
ids["filterProxies"].oninput();
// App Center / Docker：后端协议可选 https，并支持 insecureSkipVerify
show("pageAppCenter"); globalThis.__bind.bindAppCenter();
if(!ids["acScheme_1panel.Application"] || !ids["acInsecure_1panel.Application"]) { errs++; console.error("APP CENTER SCHEME CONTROLS MISSING"); }
else {
  ids["acSub_1panel.Application"].value="panel";
  ids["acPort_1panel.Application"].value="18090";
  ids["acScheme_1panel.Application"].value="https";
  ids["acInsecure_1panel.Application"].checked=true;
  document.querySelector('.acEnable[data-id="1panel.Application"]').checked=true;
  const n=posts.length;
  document.querySelector('.acSave[data-id="1panel.Application"]').onclick();
  await new Promise(r=>setTimeout(r,60));
  const p=posts[n] && posts[n].body.route;
  if(!p || p.target!=="https://host.docker.internal:18090" || p.servers_transport!=="insecure-skip" || p.meta.scheme!=="https" || p.meta.insecure!==true) { errs++; console.error("APP CENTER HTTPS FAIL", JSON.stringify(p)); }
}
show("pageDocker"); await globalThis.__bind.bindDocker();
if(!ids["dkScheme_other"] || !ids["dkInsecure_other"]) { errs++; console.error("DOCKER SCHEME CONTROLS MISSING"); }
else {
  ids["dkSub_other"].value="other";
  document.querySelector('.dkPort[data-name="other"]').value="8080";
  ids["dkScheme_other"].value="https";
  ids["dkInsecure_other"].checked=true;
  document.querySelector('.dkEnable[data-name="other"]').checked=true;
  const n=posts.length;
  document.querySelector('.dkSave[data-name="other"]').onclick();
  await new Promise(r=>setTimeout(r,60));
  const p=posts[n] && posts[n].body.route;
  if(!p || p.target!=="https://other:80" || p.servers_transport!=="insecure-skip" || p.meta.scheme!=="https" || p.meta.insecure!==true) { errs++; console.error("DOCKER HTTPS FAIL", JSON.stringify(p)); }
}
console.log(errs?"FAIL "+errs:"ALL_UI_TESTS_PASSED");
process.exit(errs?1:0);
