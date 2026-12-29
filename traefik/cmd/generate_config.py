#!/usr/bin/env python3
"""Traefik fnOS 统一配置生成器 v2.1（Python 3 标准库，零外部依赖）。

唯一真相：DATA/state.json。由 cmd/config_callback 与 traefik-ui 共同调用：
  校验 -> 备份 -> 原子写 DATA/dynamic/zz-generated-*.yml -> 同步静态 traefik.yaml。
"""
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$")
DOMAIN_RE = re.compile(r"^(?:\*\.)?[a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)+$")
FILE_RE = re.compile(r"^[A-Za-z0-9._-]+$")
URL_RE = re.compile(r"^https?://[A-Za-z0-9._\[\]-]+(?::\d{1,5})?(?:/[^\s\"'<>\\]*)?$")
ADDR_RE = re.compile(r"^[A-Za-z0-9._\[\]-]+:\d{1,5}$")
SOURCES = ("appcenter", "docker", "custom", "tcp")
DEFAULT_CURVES = [
    "X25519MLKEM768", "SecP256r1MLKEM768", "SecP384r1MLKEM1024",
    "MLKEM1024", "X25519", "secp256r1", "secp384r1",
]
DEFAULT_TRUSTED = [
    "127.0.0.1/32", "::1/128", "10.0.0.0/8", "172.16.0.0/12",
    "172.18.0.0/16", "172.19.0.0/16", "192.168.0.0/16", "fd00::/8", "fe80::/10",
]
BT = chr(96)


def die(msg):
    raise ValueError(msg)


def q(v):
    return '"' + str(v).replace("\\", "\\\\").replace('"', '\\"').replace("\n", "").replace("\r", "") + '"'


def as_bool(v, default=False):
    if v is None:
        return default
    return str(v).strip().lower() in ("true", "1", "yes", "on")


def hash_password(pw):
    """生成 Traefik BasicAuth 可用的密码哈希（容器无 openssl 时用 Python crypt 的 bcrypt）。"""
    pw = str(pw)
    try:
        import crypt
        salt = crypt.mksalt(crypt.METHOD_BLOWFISH)
        h = crypt.crypt(pw, salt)
        if h and h.startswith("$2"):
            return h
    except Exception:
        pass
    try:
        return subprocess.check_output(["openssl", "passwd", "-apr1", pw], stderr=subprocess.DEVNULL).decode().strip()
    except Exception:
        return ""


def check_port(v, field):
    s = str(v or "").strip()
    if not re.fullmatch(r"\d{2,5}", s) or not (1 <= int(s) <= 65535):
        die("非法端口 %s=%r" % (field, v))
    return s


def check_domain(v, field):
    s = str(v or "").strip()
    if not DOMAIN_RE.fullmatch(s):
        die("非法域名 %s=%r" % (field, v))
    return s


def check_target(v):
    s = str(v or "").strip()
    if s.startswith("http://:"):
        s = "http://host.docker.internal:" + s[len("http://:"):]
    elif s.startswith("https://:"):
        s = "https://host.docker.internal:" + s[len("https://:"):]
    if not URL_RE.fullmatch(s):
        die("非法后端地址 %r" % v)
    port = re.search(r":(\d{1,5})(?:/|$)", s)
    if port and not (1 <= int(port.group(1)) <= 65535):
        die("非法后端端口 %r" % v)
    return s


def wizard_defaults():
    return {
        "http_port": os.environ.get("http_port", "80"),
        "https_port": os.environ.get("https_port", "443"),
        "wizard_domain": os.environ.get("wizard_domain", ""),
        "wizard_base_domain": os.environ.get("wizard_base_domain", ""),
        "wizard_fnos_host": os.environ.get("wizard_fnos_host", ""),
        "domain_aliases": [x.strip() for x in os.environ.get("domain_aliases", "").replace("\n", ",").split(",") if x.strip()],
        "wizard_wildcard": os.environ.get("wizard_wildcard", "false"),
        "wizard_tz": os.environ.get("wizard_tz", os.environ.get("TRIM_SYS_TIMEZONE", "Asia/Shanghai")),
        "wizard_tls_mode": os.environ.get("wizard_tls_mode", "selfsigned"),
        "wizard_cert_file": os.environ.get("wizard_cert_file", "fullchain.pem"),
        "wizard_key_file": os.environ.get("wizard_key_file", "privkey.pem"),
        "wizard_cert_host_dir": os.environ.get("wizard_cert_host_dir", "/usr/trim/var/trim_connect/ssls"),
        "fnos_cert_fullchain": "",
        "fnos_cert_key": "",
        "wizard_acme_email": os.environ.get("wizard_acme_email", ""),
        "wizard_acme_ca": os.environ.get("wizard_acme_ca", "prod"),
        "wizard_https_only": os.environ.get("wizard_https_only", "true"),
        "wizard_dashboard_enable": os.environ.get("wizard_dashboard_enable", "false"),
        "wizard_dashboard_user": os.environ.get("wizard_dashboard_user", "admin"),
        "wizard_dashboard_pass": os.environ.get("wizard_dashboard_pass", ""),
        "fnos_proxy_enabled": "true",
        "fnos_http_port": os.environ.get("fnos_http_port", "16666"),
        "fnos_https_port": os.environ.get("fnos_https_port", "56667"),
        "trusted_ips": list(DEFAULT_TRUSTED),
        "tls_min_version": "VersionTLS11",
        "tls_curves": list(DEFAULT_CURVES),
        "cors_enabled": False,
        "cors_origins": ["*"],
        "waf_enabled": False,
        "xff_fix_enabled": False,
        "strip_xff_enabled": False,
        "basic_auth_users": [],
        "middleware_profiles": [],
        "redirects": [],
        "routes": [],
    }


def migrate_state(s):
    """兼容旧 state：域名拆分、旧 routes/tcp_routes 合并为统一 routes。"""
    old_domain = str(s.get("wizard_domain") or "").strip()
    base = str(s.get("wizard_base_domain") or "").strip()
    fnos_host = str(s.get("wizard_fnos_host") or "").strip()
    if not base and old_domain:
        parts = old_domain.split(".")
        base = ".".join(parts[-2:]) if len(parts) >= 2 else old_domain
    if not fnos_host:
        fnos_host = old_domain if old_domain.startswith("fn.") else ("fn." + base if base else "")
    if base:
        s["wizard_base_domain"] = base
        s["wizard_domain"] = base          # 兼容字段统一为基础域名
    if fnos_host:
        s["wizard_fnos_host"] = fnos_host
    if isinstance(s.get("domain_aliases"), str):
        s["domain_aliases"] = [x.strip() for x in s["domain_aliases"].split(",") if x.strip()]
    s["domain_aliases"] = [
        str(a).strip().strip(".").lower()
        for a in (s.get("domain_aliases") or [])
        if str(a).strip().strip(".")
    ]
    # 全局安全链由生成器默认应用到所有 HTTP 路由（生成中间件名 global-security，避免与用户
    # middlewares.yml 里的 secure-headers 重名冲突）；逐路由不再保存 secure-headers/global-security/xff2realip/my-waf
    # （这些插件/全局链统一由 global-security 管理，逐路由不再重复保存）
    for r in s.get("routes", []):
        if r.get("source") != "tcp":
            r["middlewares"] = [
                m for m in (r.get("middlewares") or [])
                if str(m).replace("@file", "") not in ("secure-headers", "global-security", "xff2realip", "my-waf", "strip-xff")
            ]
    if "tcp_routes" in s:
        for r in s.pop("tcp_routes") or []:
            addr = str(r.get("address") or "")
            if ":" in addr:
                addr = ("https://" if "443" in addr.split(":")[-1] else "http://") + addr
            s["routes"].append({
                "id": "tcp-" + str(r.get("name", "tcp")), "name": r.get("name", "tcp"),
                "source": "tcp", "enabled": True, "subdomain": "",
                "domains": [r.get("sni") or fnos_host], "path_prefix": "", "strip_prefix": False,
                "target": addr, "entrypoints": r.get("entrypoints") or ["websecure"],
                "tls": True, "passthrough": True, "priority": 100,
                "middlewares": [], "servers_transport": "",
            })
    if "custom_routes" in s:
        for r in s.pop("custom_routes") or []:
            r.setdefault("source", "custom")
            r.setdefault("enabled", True)
            s["routes"].append(r)
    for r in s["routes"]:
        r.setdefault("source", "custom")
        r.setdefault("enabled", True)
        r.setdefault("middlewares", [])
        r.setdefault("entrypoints", ["websecure"])
        r.setdefault("priority", 10)
        if r.get("source") == "tcp":
            r["domains"] = [fnos_host]      # HostSNI 与飞牛主页一致
    # 预设飞牛 HTTPS TCP 透传（HostSNI -> host.docker.internal:<fnos_https_port>）只自动补一次，用户删除后不复活
    if not s.get("tcp_preset_added") and fnos_host and re.fullmatch(DOMAIN_RE, fnos_host):
        if not any(r.get("source") == "tcp" and r.get("name") == "feiniu-grpc" for r in s["routes"]):
            s["routes"].append({
                "id": "tcp-feiniu-grpc", "name": "feiniu-grpc", "source": "tcp", "enabled": True,
                "subdomain": "", "domains": [fnos_host], "path_prefix": "", "strip_prefix": False,
                "target": "host.docker.internal:" + str(s.get("fnos_https_port") or "443"),
                "entrypoints": ["websecure"], "tls": True, "passthrough": True, "priority": 100,
                "middlewares": [], "servers_transport": "",
            })
        s["tcp_preset_added"] = True
    s.setdefault("middleware_profiles", [])
    return s


def load_state(data_dir):
    data_dir.mkdir(parents=True, exist_ok=True)
    path = data_dir / "state.json"
    if path.exists():
        with path.open(encoding="utf-8") as f:
            state = json.load(f)
        if not isinstance(state, dict):
            die("state.json 必须是对象")
        defaults = wizard_defaults()
        defaults.update(state)
        return migrate_state(defaults)
    state = migrate_state(wizard_defaults())
    save_state(data_dir, state)
    return state


def save_state(data_dir, state):
    path = data_dir / "state.json"
    tmp = path.with_suffix(".json.tmp")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2, sort_keys=True)
        f.write("\n")
    os.replace(tmp, path)


def validate_state(s):
    check_port(s["http_port"], "http_port")
    check_port(s["https_port"], "https_port")
    check_port(s["fnos_http_port"], "fnos_http_port")
    check_port(s["fnos_https_port"], "fnos_https_port")
    if s["http_port"] == s["https_port"]:
        die("HTTP 与 HTTPS 入口端口不能相同")
    base = s.get("wizard_base_domain", "")
    fnos_host = s.get("wizard_fnos_host", "")
    # 基础域名允许暂时留空：生成器仍产出可启动的最小配置，界面会提示补填，
    # 避免“未填域名 → 不生成配置 → Traefik 起不来 → 管理 API 不可用”的连锁失败。
    if base:
        check_domain(base, "wizard_base_domain")
    if fnos_host:
        check_domain(fnos_host, "wizard_fnos_host")
    if not isinstance(s["domain_aliases"], list):
        die("domain_aliases 必须是数组")
    for d in s["domain_aliases"]:
        check_domain(d, "domain_aliases")
    if s["wizard_tls_mode"] not in ("selfsigned", "custom", "acme", "fnos"):
        die("未知 wizard_tls_mode=%r" % s["wizard_tls_mode"])
    if s["wizard_acme_ca"] not in ("prod", "staging"):
        die("未知 wizard_acme_ca=%r" % s["wizard_acme_ca"])
    for k in ("wizard_cert_file", "wizard_key_file"):
        if not FILE_RE.fullmatch(str(s[k])):
            die("非法证书文件名 %s=%r" % (k, s[k]))
    if s["wizard_tls_mode"] == "custom" and s["wizard_cert_file"] == s["wizard_key_file"]:
        die("证书与私钥文件名不能相同")
    if as_bool(s["wizard_wildcard"]) and s["wizard_tls_mode"] == "acme":
        die("ACME HTTP-01 不支持泛域名证书，请改用飞牛证书中心或自有泛域名证书")
    for row in s["trusted_ips"]:
        if not re.fullmatch(r"[0-9a-fA-F.:/]+", str(row)):
            die("非法 trustedIPs 项 %r" % row)
    if s["tls_min_version"] not in ("VersionTLS10", "VersionTLS11", "VersionTLS12", "VersionTLS13"):
        die("非法 tls_min_version")
    for c in s["tls_curves"]:
        if not re.fullmatch(r"[A-Za-z0-9]+", str(c)):
            die("非法曲线名 %r" % c)
    for u in s["basic_auth_users"]:
        h = str(u.get("hash", ""))
        if not NAME_RE.fullmatch(str(u.get("user", ""))) or not (
            h == "$2y$05$REPLACE_WITH_YOUR_htpasswd_OUTPUT"
            or re.fullmatch(r"\$apr1\$[./A-Za-z0-9]+\$[./A-Za-z0-9]+|\$2[aby]\$\d{2}\$[./A-Za-z0-9]+", h)
        ):
            die("非法 basic_auth 用户项")
    profile_names = set()
    for p in s["middleware_profiles"]:
        n = str(p.get("name", ""))
        if not NAME_RE.fullmatch(n) or n in profile_names:
            die("非法或重复中间件名 %r" % n)
        profile_names.add(n)
        if p.get("type") not in ("headers", "stripPrefix", "fixHost", "redirectRegex"):
            die("非法中间件类型 %r" % p.get("type"))
    seen = set()
    for r in s["routes"]:
        if r.get("source") not in SOURCES:
            die("非法路由来源 %r" % r.get("source"))
        name = str(r.get("name", ""))
        if not NAME_RE.fullmatch(name) or name in seen:
            die("非法或重复路由名 %r" % name)
        seen.add(name)
        if r.get("enabled") is False:
            continue
        if r.get("source") == "tcp":
            check_domain(r.get("domains", [fnos_host])[0] if r.get("domains") else fnos_host, "tcp.sni")
            if not ADDR_RE.fullmatch(str(r.get("target", "")).replace("http://", "").replace("https://", "")):
                die("非法 TCP target %r" % r.get("target"))
            continue
        check_target(r.get("target", ""))
        domains = r.get("domains") or []
        if not isinstance(domains, list) or not domains:
            die("路由 %s 缺少 domains" % name)
        for d in domains:
            check_domain(d, "route.domains")
        prefix = str(r.get("path_prefix", ""))
        if prefix and not re.fullmatch(r"/[A-Za-z0-9._~%/-]*", prefix):
            die("非法 path_prefix %r" % prefix)
        if not re.fullmatch(r"\d{1,4}", str(r.get("priority", 10))):
            die("非法 priority")
        if r.get("servers_transport", "") not in ("", "insecure-skip", "fnos-skip-tls"):
            die("非法 servers_transport %r" % r.get("servers_transport"))
        for m in (r.get("middlewares") or []):
            mn = str(m).replace("@file", "")
            if not NAME_RE.fullmatch(mn):
                die("非法中间件引用 %r" % m)
            if mn not in profile_names and mn not in ("secure-headers", "global-security", "basic-auth", "dash-auth", "redirect-to-https", "xff2realip", "my-waf", "strip-xff", "dash-root"):
                die("路由 %s 引用了不存在的中间件 %s" % (name, mn))


def host_rule(domains, path_prefix=""):
    parts = ["Host(" + BT + d + BT + ")" for d in domains]
    rule = " || ".join(parts)
    if path_prefix:
        if len(parts) > 1:
            rule = "(" + rule + ")"
        rule += " && PathPrefix(" + BT + path_prefix + BT + ")"
    return rule


def route_tls(s, indent="      "):
    if s["wizard_tls_mode"] == "acme" and s["wizard_base_domain"]:
        return [
            indent + "tls:", indent + "  certResolver: letsencrypt",
            indent + "  domains:", indent + "    - main: " + q(s["wizard_base_domain"]),
            indent + "      sans:", indent + "        - " + q("*." + s["wizard_base_domain"]),
        ]
    return [indent + "tls: {}"]


def write_file(path, lines):
    tmp = path.with_name(path.name + ".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        f.write("\n".join(lines).rstrip() + "\n")
    os.replace(tmp, path)


def backup_generated(dynamic_dir):
    files = [p for p in dynamic_dir.glob("zz-generated-*.yml") if p.exists()]
    if not files:
        return
    bak = dynamic_dir.parent / "backups" / time.strftime("%Y%m%d-%H%M%S")
    bak.mkdir(parents=True, exist_ok=True)
    for p in files:
        shutil.copy2(p, bak / p.name)
    all_bak = sorted((dynamic_dir.parent / "backups").iterdir())
    for old in all_bak[:-5]:
        shutil.rmtree(old, ignore_errors=True) if old.is_dir() else old.unlink(missing_ok=True)


def alias_domains(s):
    """别名列表；与基础域名同级的别名视为替代基础域名，更长（如完整主机名）的只用于飞牛主页。"""
    base = str(s.get("wizard_base_domain") or "").strip().strip(".").lower()
    out = []
    for a in s.get("domain_aliases") or []:
        a = str(a).strip().strip(".").lower()
        if a and a != base and a not in out:
            out.append(a)
    return out


def base_like_aliases(s):
    base = str(s.get("wizard_base_domain") or "").strip().strip(".").lower()
    depth = base.count(".") if base else 0
    return [a for a in alias_domains(s) if a.count(".") == depth]


def alias_hosts(host, s):
    """把 host 按基础域名后缀替换为别名域名（仅替代型别名）。"""
    base = str(s.get("wizard_base_domain") or "").strip().strip(".").lower()
    host = str(host or "").strip().strip(".").lower()
    if not base or not host:
        return []
    out = []
    for a in base_like_aliases(s):
        if host == base:
            cand = a
        elif host.endswith("." + base):
            cand = host[:-len(base)] + a
        else:
            continue
        if cand not in out:
            out.append(cand)
    return out


def expand_domains(domains, s):
    """路由域名扩展：基础域名的写法都补上别名域名的等价写法。"""
    out = []
    for d in domains or []:
        d = str(d).strip().strip(".").lower()
        if not d:
            continue
        if d not in out:
            out.append(d)
        for a in alias_hosts(d, s):
            if a not in out:
                out.append(a)
    return out


def fnos_domains(s):
    domains = []
    fnos_host = str(s.get("wizard_fnos_host") or "").strip().strip(".")
    if fnos_host:
        domains.append(fnos_host)
        domains += alias_hosts(fnos_host, s)
    for a in alias_domains(s):
        if a not in domains:
            domains.append(a)
    return domains


def fnos_gateway_setting():
    for p in ("/host/fnos-setting.json", "/usr/trim/etc/network_gateway_setting.conf"):
        try:
            data = json.loads(Path(p).read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except Exception:
            continue
    return {}


def fnos_proxy_backend(s):
    """飞牛主页反代上游选择：强制 HTTPS 关且 HTTP 未禁用 -> HTTP 主入口；禁用 HTTP（或强制 HTTPS 开）-> HTTPS 主入口。
    返回 (scheme, http_port, https_port, backend_url, skip_tls_verify)。
    """
    st = fnos_gateway_setting()
    schema = st.get("schema") or {}
    h = schema.get("http") if isinstance(schema.get("http"), dict) else {}
    hs = schema.get("https") if isinstance(schema.get("https"), dict) else {}
    hp = str(h.get("port") or s.get("fnos_http_port") or "5666")
    sp = str(hs.get("port") or s.get("fnos_https_port") or "5667")
    http_disabled = (not h or not h.get("port")) or st.get("disable_http") is True or st.get("http_enabled") is False
    use_http = (not st.get("force_https")) and (not http_disabled)
    if use_http:
        return "http", hp, sp, "http://host.docker.internal:" + hp, False
    return "https", hp, sp, "https://host.docker.internal:" + sp, True


def gen_fnos(s):
    if not as_bool(s["fnos_proxy_enabled"], True):
        return []
    domains = fnos_domains(s)
    if not domains:
        return []   # 无域名时不生成无 rule 的无效路由
    scheme, hp, sp, url, skip_tls = fnos_proxy_backend(s)
    lines = ["# 飞牛(FnOS) 系统主页反代（上游模式: " + scheme + "）—— 由统一生成器产出", "http:", "  routers:"]
    for proto, ep in (("http", "web"), ("https", "websecure")):
        lines += ["    fnos-system-" + proto + ":", "      entryPoints: [" + ep + "]"]
        lines += ["      rule: " + q(host_rule(domains))]
        lines += ["      service: fnos-system-" + proto, "      middlewares:", "        - global-security@file"]
        if proto == "https":
            lines += route_tls(s)
        lines += ["      priority: 1", ""]
    lines += ["  services:"]
    for proto in ("http", "https"):
        lines += ["    fnos-system-" + proto + ":", "      loadBalancer:"]
        if skip_tls:
            lines += ["        serversTransport: fnos-skip-tls"]
        lines += ["        servers:", "          - url: " + q(url), "        passHostHeader: true", ""]
    lines += ["  serversTransports:", "    fnos-skip-tls:", "      insecureSkipVerify: true",
              "      minVersion: " + s["tls_min_version"], "      curvePreferences:"]
    lines += ["        - " + c for c in s["tls_curves"]]
    return lines


def gen_wildcard(s):
    if not as_bool(s["wizard_wildcard"]) or not s["wizard_base_domain"]:
        return []
    bases = [str(s["wizard_base_domain"]).strip().strip(".").lower()] + base_like_aliases(s)
    parts = []
    for b in bases:
        rb = re.escape(b)
        parts.append("HostRegexp(" + BT + "{sub:[a-z0-9-]+}." + rb + BT + ")")
        parts.append("Host(" + BT + b + BT + ")")
    rule = " || ".join(parts)
    head = ["# 泛域名兜底路由 —— 由统一生成器产出", "http:", "  routers:"]
    mids = ["      service: fnos-system-https", "      middlewares:", "        - global-security@file"]
    tail = ["      priority: 1"]
    if as_bool(s["wizard_https_only"], True):
        return head + ["    wildcard-catchall:", "      entryPoints: [websecure]", "      rule: " + q(rule)] + mids + route_tls(s) + tail
    if s["wizard_tls_mode"] == "acme":
        r1 = ["    wildcard-catchall:", "      entryPoints: [web]", "      rule: " + q(rule)] + mids + tail
        r2 = ["    wildcard-catchall-secure:", "      entryPoints: [websecure]", "      rule: " + q(rule)] + mids + route_tls(s) + tail
        return head + r1 + r2
    return head + ["    wildcard-catchall:", "      entryPoints: [web, websecure]", "      rule: " + q(rule)] + mids + tail


def gen_redirect(s):
    lines = ["# HTTP -> HTTPS 与别名跳转 —— 由统一生成器产出", "http:"]
    if as_bool(s["wizard_https_only"], True):
        lines += ["  routers:", "    http-to-https:",
                  "      entryPoints: [web]", "      rule: " + q("HostRegexp(" + BT + ".*" + BT + ")"),
                  "      middlewares: [redirect-to-https@file]", "      service: dummy-svc", "      priority: 10000",
                  "  services:", "    dummy-svc:", "      loadBalancer:", "        servers:",
                  "          - url: " + q("http://127.0.0.1:65535")]
    mids = []
    if as_bool(s["wizard_https_only"], True):
        mids += ["    redirect-to-https:", "      redirectScheme:",
                 "        scheme: https", "        port: " + q(s["https_port"]), "        permanent: true"]
    for i, rd in enumerate(s["redirects"]):
        if rd.get("regex") and rd.get("replacement"):
            mids += ["    redirect-alias-%d:" % i, "      redirectRegex:",
                     "        regex: " + q(rd["regex"]), "        replacement: " + q(rd["replacement"]),
                     "        permanent: true"]
    if mids:
        lines += ["  middlewares:"] + mids
    return lines


def gen_tls(s):
    lines = ["# TLS 存储与选项 —— 由统一生成器产出", "tls:"]
    mode = s["wizard_tls_mode"]
    cert_file = key_file = ""
    if mode == "fnos":
        base = str(s["wizard_cert_host_dir"]).rstrip("/")
        fc = str(s.get("fnos_cert_fullchain") or "")
        ky = str(s.get("fnos_cert_key") or "")
        if fc.startswith(base + "/") and ky.startswith(base + "/"):
            cert_file, key_file = "/cert/" + fc[len(base) + 1:], "/cert/" + ky[len(base) + 1:]
        elif fc and ky:
            cert_file, key_file = "/cert/" + Path(fc).name, "/cert/" + Path(ky).name
    elif mode == "custom":
        cert_file = "/data/certificates/" + s["wizard_cert_file"]
        key_file = "/data/certificates/" + s["wizard_key_file"]
    if cert_file and key_file:
        lines += ["  stores:", "    default:", "      defaultCertificate:",
                  "        certFile: " + q(cert_file), "        keyFile: " + q(key_file)]
    elif mode == "acme":
        lines += ["# ACME 证书由 certificatesResolvers.letsencrypt 按路由 certResolver 签发"]
    else:
        lines += ["# 自签证书由 Traefik 默认行为提供"]
    lines += ["  options:", "    default:", "      minVersion: " + s["tls_min_version"], "      curvePreferences:"]
    lines += ["        - " + c for c in s["tls_curves"]]
    return lines


def header_lines(indent):
    out = [
        indent + "headers:", indent + "  sslRedirect: false", indent + "  forceSTSHeader: false",
        indent + "  contentTypeNosniff: true", indent + "  browserXssFilter: true",
        indent + "  frameDeny: false", indent + '  customFrameOptionsValue: ""',
        indent + "  customResponseHeaders:", indent + '    Content-Security-Policy: "frame-ancestors *;"',
        indent + "  sslProxyHeaders:", indent + '    X-Forwarded-Proto: "https"',
    ]
    return out


def gen_middlewares(s):
    lines = ["# 动态中间件 —— 由统一生成器产出", "http:", "  middlewares:"]
    chain = ["http-header"]
    if as_bool(s.get("xff_fix_enabled")):
        chain.append("xff2realip")
    if as_bool(s.get("waf_enabled")):
        chain.append("my-waf")
    if as_bool(s.get("strip_xff_enabled")):
        chain.append("strip-xff")
    lines += ["    global-security:"]
    if len(chain) > 1:
        lines += ["      chain:", "        middlewares:"] + ["          - " + c for c in chain]
        lines += ["    http-header:"] + header_lines("      ")
    else:
        lines += header_lines("      ")
    if as_bool(s["cors_enabled"]):
        # CORS 头必须写在 headers: 节点内部（插在 headers: 下一行，8 空格缩进）
        target = lines.index("      headers:") + 1
        lines[target:target] = [
            "        accessControlAllowMethods:", "          - GET", "          - OPTIONS",
            "          - PUT", "          - POST", "          - DELETE", "          - PATCH",
            "        accessControlAllowOriginList:",
        ] + ["          - " + q(o) for o in (s["cors_origins"] or ["*"])] + [
            "        accessControlAllowHeaders:", '          - "*"',
            "        accessControlExposeHeaders:", '          - "*"',
            "        accessControlMaxAge: 100", "        addVaryHeader: true",
        ]
    if as_bool(s.get("xff_fix_enabled")):
        lines += ["    xff2realip:", "      plugin:", "        xff-fix: {}"]
    if as_bool(s.get("waf_enabled")):
        lines += ["    my-waf:", "      plugin:", "        coraza-http-wasm-traefik:",
                  "          directives:", "            - SecRuleEngine On", "            - SecDebugLog /dev/stdout"]
    if as_bool(s.get("strip_xff_enabled")) or any("strip-xff" in str(m) for r in s["routes"] for m in (r.get("middlewares") or [])):
        lines += ["    strip-xff:", "      headers:", "        customRequestHeaders:", '          X-Forwarded-For: ""']
    # 用户动态文件（middlewares.yml / external-service.yml）已定义同名对象时不再重复输出，
    # 避免 Traefik 每次热加载刷 "already configured, skipping" 告警。
    external = set()
    dyn_dir = Path(os.environ.get("TRIM_DATA_SHARE_PATHS", "/data").split(":")[0]) / "dynamic"
    if dyn_dir.is_dir():
        for fp in dyn_dir.glob("*.y*ml"):
            if fp.name.startswith("zz-generated-"):
                continue
            try:
                txt = fp.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            for key in ("basic-auth", "insecure-skip", "secure-headers"):
                if re.search(r"^\s{4}" + re.escape(key) + r":", txt, re.M):
                    external.add(key)
    if "basic-auth" not in external:
        users = s["basic_auth_users"] or [{"user": "admin", "hash": "$2y$05$REPLACE_WITH_YOUR_htpasswd_OUTPUT"}]
        lines += ["    basic-auth:", "      basicAuth:", "        users:"]
        lines += ["          - " + q(str(u["user"]) + ":" + str(u["hash"])) for u in users]
    lines += ["    dash-root:", "      redirectRegex:",
              "        regex: " + q("^(https?://[^/]+)/$"),
              "        replacement: " + q("${1}/dashboard/"), "        permanent: true"]
    if as_bool(s["wizard_dashboard_enable"]) and s["wizard_dashboard_pass"]:
        h = hash_password(s["wizard_dashboard_pass"])
        lines += ["    dash-auth:", "      basicAuth:", "        users:",
                  "          - " + q(str(s["wizard_dashboard_user"] or "admin") + ":" + (h or "$2y$05$REPLACE_WITH_YOUR_htpasswd_OUTPUT"))]
    # 命名中间件预设
    for p in s["middleware_profiles"]:
        name, typ = p["name"], p["type"]
        lines += ["    " + name + ":"]
        if typ == "headers":
            lines += ["      headers:", "        customResponseHeaders:"]
            for k, v in (p.get("headers") or {}).items():
                if not re.fullmatch(r"[A-Za-z0-9-]+", str(k)):
                    die("非法响应头名 %r" % k)
                lines += ["          " + str(k) + ": " + q(v)]
        elif typ == "stripPrefix":
            lines += ["      stripPrefix:", "        prefixes:"]
            lines += ["          - " + q(x) for x in (p.get("prefixes") or ["/"])]
        elif typ == "fixHost":
            lines += ["      headers:", "        customRequestHeaders:", "          Host: " + q(p.get("host", ""))]
        elif typ == "redirectRegex":
            lines += ["      redirectRegex:", "        regex: " + q(p.get("regex", "")),
                      "        replacement: " + q(p.get("replacement", "")), "        permanent: true"]
    if "insecure-skip" not in external:
        lines += ["  serversTransports:", "    insecure-skip:", "      insecureSkipVerify: true",
                  "      minVersion: " + s["tls_min_version"], "      curvePreferences:"]
        lines += ["        - " + c for c in s["tls_curves"]]
    return lines


def gen_dashboard(s):
    if not as_bool(s["wizard_dashboard_enable"]) or not s["wizard_dashboard_pass"]:
        return []
    if not s["wizard_base_domain"]:
        return []   # 基础域名未填时暂不生成 Dashboard 路由
    hosts = expand_domains(["traefik." + s["wizard_base_domain"]], s)
    host_rule = " || ".join("Host(" + BT + h + BT + ")" for h in hosts)
    return [
        "# 远程 Dashboard（HTTPS + BasicAuth）—— 由统一生成器产出", "http:", "  routers:", "    dashboard:",
        "      entryPoints: [websecure]",
        "      rule: " + q("(" + host_rule + ") && (PathPrefix(" + BT + "/dashboard" + BT + ") || PathPrefix(" + BT + "/api" + BT + ") || Path(" + BT + "/" + BT + "))"),
        "      service: api@internal", "      middlewares:", "        - global-security@file",
        "        - dash-root@file", "        - dash-auth@file",
    ] + route_tls(s) + ["      priority: 100"]


def gen_routes(s):
    active = [r for r in s["routes"] if r.get("enabled") is not False and r.get("source") != "tcp"]
    if not active:
        return []
    lines = ["# 统一路由表（App Center / Docker / 自定义）—— 由统一生成器产出", "http:", "  routers:"]
    https_only = as_bool(s["wizard_https_only"], True)
    is_acme = s["wizard_tls_mode"] == "acme"
    for r in active:
        name = r["name"]
        rule_q = q(host_rule(expand_domains(r.get("domains") or [], s), str(r.get("path_prefix", ""))))
        mids = []
        if not r.get("no_default_headers"):
            mids.append("global-security@file")
        if r.get("strip_prefix") and r.get("path_prefix"):
            mids.append("strip-" + name + "@file")
        for m in (r.get("middlewares") or []):
            base_m = str(m).replace("@file", "")
            if base_m in ("secure-headers", "global-security", "xff2realip", "my-waf"):
                continue
            full = base_m + "@file"
            if full not in mids:
                mids.append(full)
        mid_lines = (["      middlewares:"] + ["        - " + m for m in mids]) if mids else []
        prio_line = ["      priority: " + str(r.get("priority", 10)), ""]
        if https_only:
            eps = [e for e in (r.get("entrypoints") or ["websecure"]) if e != "web"] or ["websecure"]
            lines += ["    " + name + ":", "      entryPoints: [" + ", ".join(eps) + "]", "      rule: " + rule_q, "      service: " + name + "-svc"]
            lines += mid_lines
            if r.get("tls", True) and "websecure" in eps:
                lines += route_tls(s)
            lines += prio_line
        elif is_acme:
            lines += ["    " + name + ":", "      entryPoints: [web]", "      rule: " + rule_q, "      service: " + name + "-svc"]
            lines += mid_lines + prio_line
            lines += ["    " + name + "-secure:", "      entryPoints: [websecure]", "      rule: " + rule_q, "      service: " + name + "-svc"]
            lines += mid_lines + route_tls(s) + prio_line
        else:
            lines += ["    " + name + ":", "      entryPoints: [web, websecure]", "      rule: " + rule_q, "      service: " + name + "-svc"]
            lines += mid_lines + prio_line
    lines += ["  services:"]
    for r in active:
        name = r["name"]
        lines += ["    " + name + "-svc:", "      loadBalancer:"]
        if r.get("servers_transport"):
            lines += ["        serversTransport: " + str(r["servers_transport"])]
        lines += ["        servers:", "          - url: " + q(check_target(r["target"]))]
        if r.get("pass_host_header", True):
            lines += ["        passHostHeader: true"]
        lines += [""]
    strip = [r for r in active if r.get("strip_prefix") and r.get("path_prefix")]
    if strip:
        lines += ["  middlewares:"]
        for r in strip:
            lines += ["    strip-" + r["name"] + ":", "      stripPrefix:", "        prefixes:",
                      "          - " + q(r["path_prefix"])]
    return lines


def gen_tcp(s):
    active = [r for r in s["routes"] if r.get("enabled") is not False and r.get("source") == "tcp"]
    if not active:
        return []
    hosts = [h for h in fnos_domains(s) if h] or [s.get("wizard_fnos_host") or s["wizard_base_domain"]]
    if not any(hosts):
        return []   # 无 HostSNI 域名时不生成无效 TCP 路由
    rule = " || ".join("HostSNI(" + BT + h + BT + ")" for h in hosts)
    lines = ["# TCP 透传（HostSNI 与飞牛主页一致）—— 由统一生成器产出", "tcp:", "  routers:"]
    for r in active:
        lines += ["    " + r["name"] + ":", "      entryPoints: [" + ", ".join(r.get("entrypoints") or ["websecure"]) + "]",
                  "      rule: " + q(rule),
                  "      service: " + r["name"] + "-svc"]
        if r.get("passthrough", True):
            lines += ["      tls:", "        passthrough: true"]
        lines += ["      priority: " + str(r.get("priority", 100))]
    lines += ["  services:"]
    for r in active:
        addr = str(r["target"]).replace("http://", "").replace("https://", "").rstrip("/")
        lines += ["    " + r["name"] + "-svc:", "      loadBalancer:", "        servers:",
                  "          - address: " + q(addr)]
    return lines


def sync_static(pkg_docker, data_dir, s):
    src = pkg_docker / "traefik.yaml"
    dst = data_dir / "traefik.yaml"
    if src.exists():
        text = src.read_text(encoding="utf-8")
        caserver = "https://acme-staging-v02.api.letsencrypt.org/directory" if s["wizard_acme_ca"] == "staging" else "https://acme-v02.api.letsencrypt.org/directory"
        text = text.replace("__ACME_CASERVER__", caserver)
        if "# __DEFAULT_TRANSPORT__" in text:
            dt_lines = ["serversTransport:", "  minVersion: " + s["tls_min_version"], "  curvePreferences:"]
            dt_lines += ["    - " + c for c in s["tls_curves"]]
            text = text.replace("# __DEFAULT_TRANSPORT__", chr(10).join(dt_lines))
        if s["trusted_ips"]:
            pattern = re.compile(r"(  websecure:\n(?:.*\n)*?      trustedIPs:\n)((?:        - .*\n)+)")
            repl = lambda m: m.group(1) + "".join("        - " + q(x) + "\n" for x in s["trusted_ips"])
            text = pattern.sub(repl, text, count=1)
        write_file(dst, text.splitlines())


def main():
    data_dir = Path(os.environ.get("TRIM_DATA_SHARE_PATHS", "/data").split(":")[0])
    pkg = os.environ.get("TRIM_APPDEST", "")
    pkg_docker = Path(pkg) / "docker" if pkg else Path(__file__).resolve().parent.parent / "app" / "docker"
    data_dir.mkdir(parents=True, exist_ok=True)
    dynamic_dir = data_dir / "dynamic"
    dynamic_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "certificates").mkdir(parents=True, exist_ok=True)
    s = load_state(data_dir)
    validate_state(s)
    save_state(data_dir, s)   # 落盘迁移后的结构
    for seed_name in ("external-service.yml", "middlewares.yml"):
        target = dynamic_dir / seed_name
        src = pkg_docker / "dynamic" / seed_name
        if not target.exists() and src.exists():
            shutil.copy2(src, target)
    backup_generated(dynamic_dir)
    outputs = {
        "zz-generated-fnos.yml": gen_fnos(s),
        "zz-generated-wildcard.yml": gen_wildcard(s),
        "zz-generated-redirect.yml": gen_redirect(s),
        "zz-generated-tls.yml": gen_tls(s),
        "zz-generated-middlewares.yml": gen_middlewares(s),
        "zz-generated-dashboard.yml": gen_dashboard(s),
        "zz-generated-routes.yml": gen_routes(s),
        "zz-generated-tcp.yml": gen_tcp(s),
    }
    for name, lines in outputs.items():
        write_file(dynamic_dir / name, lines if lines else ["# 当前未启用"])
    sync_static(pkg_docker, data_dir, s)
    if s["wizard_tls_mode"] == "acme":
        (data_dir / "acme.json").touch(mode=0o600)
    print("generate_config: ok, %d files" % len(outputs))


if __name__ == "__main__":
    try:
        main()
    except ValueError as e:
        print("generate_config: " + str(e), file=sys.stderr)
        sys.exit(1)
