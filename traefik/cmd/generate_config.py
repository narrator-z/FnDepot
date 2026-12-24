#!/usr/bin/env python3
"""Traefik fnOS 统一配置生成器（Python 3 标准库，零外部依赖）。

唯一真相：DATA/state.json。被 cmd/config_callback 与 traefik-ui 共同调用：
  1) 校验输入；2) 备份旧生成文件；3) 原子写 DATA/dynamic/zz-generated-*.yml；
  4) 同步静态 traefik.yaml 的 ACME CA 地址与 trustedIPs。
"""
import json
import os
import re
import shutil
import sys
import time
from pathlib import Path

NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$")
DOMAIN_RE = re.compile(r"^(?:\*\.)?[a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)+$")
FILE_RE = re.compile(r"^[A-Za-z0-9._-]+$")
URL_RE = re.compile(r"^https?://[A-Za-z0-9._\[\]-]+(?::\d{1,5})?(?:/[^\s\"'<>\\]*)?$")
ADDR_RE = re.compile(r"^[A-Za-z0-9._\[\]-]+:\d{1,5}$")
DEFAULT_CURVES = [
    "X25519MLKEM768", "SecP256r1MLKEM768", "SecP384r1MLKEM1024",
    "MLKEM1024", "X25519", "secp256r1", "secp384r1",
]
DEFAULT_TRUSTED = [
    "127.0.0.1/32", "::1/128", "10.0.0.0/8", "172.16.0.0/12",
    "172.18.0.0/16", "172.19.0.0/16", "192.168.0.0/16", "fd00::/8", "fe80::/10",
]


def die(msg):
    raise ValueError(msg)


def q(v):
    """YAML 双引号安全转义。"""
    return '"' + str(v).replace("\\", "\\\\").replace('"', '\\"').replace("\n", "").replace("\r", "") + '"'


def as_bool(v, default=False):
    if v is None:
        return default
    return str(v).strip().lower() in ("true", "1", "yes", "on")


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


def normalize_target_for_traefik(url):
    """Traefik loadBalancer.servers 需要 url 字段（不带 scheme 时补 http://）。"""
    return check_target(url)


def wizard_defaults():
    return {
        "http_port": os.environ.get("http_port", "80"),
        "https_port": os.environ.get("https_port", "443"),
        "wizard_domain": os.environ.get("wizard_domain", ""),
        "domain_aliases": [],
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
        "tls_min_version": "VersionTLS13",
        "tls_curves": list(DEFAULT_CURVES),
        "cors_enabled": False,
        "cors_origins": ["*"],
        "waf_enabled": False,
        "xff_fix_enabled": False,
        "basic_auth_users": [],
        "routes": [],
        "tcp_routes": [],
        "redirects": [],
    }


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
        return defaults
    state = wizard_defaults()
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
    if s["wizard_domain"]:
        check_domain(s["wizard_domain"], "wizard_domain")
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
    if s["wizard_tls_mode"] == "custom" and (s["wizard_cert_file"] == s["wizard_key_file"]):
        die("证书与私钥文件名不能相同")
    for row in s["trusted_ips"]:
        if not re.fullmatch(r"[0-9a-fA-F.:/]+", str(row)):
            die("非法 trustedIPs 项 %r" % row)
    if s["tls_min_version"] not in ("VersionTLS12", "VersionTLS13"):
        die("非法 tls_min_version")
    for c in s["tls_curves"]:
        if not re.fullmatch(r"[A-Za-z0-9]+", str(c)):
            die("非法曲线名 %r" % c)
    for u in s["basic_auth_users"]:
        h = str(u.get("hash", ""))
        if not NAME_RE.fullmatch(str(u.get("user", ""))) or not (h == "$2y$05$REPLACE_WITH_YOUR_htpasswd_OUTPUT" or re.fullmatch(r"\$apr1\$[./A-Za-z0-9]+\$[./A-Za-z0-9]+|\$2[aby]\$\d{2}\$[./A-Za-z0-9]+", h)):
            die("非法 basic_auth 用户项")
    seen = set()
    for r in s["routes"]:
        name = str(r.get("name", ""))
        if not NAME_RE.fullmatch(name):
            die("非法路由名 %r" % name)
        if name in seen:
            die("重复路由名 %r" % name)
        seen.add(name)
        check_target(r.get("target", ""))
        domains = r.get("domains") or []
        if not isinstance(domains, list) or not domains:
            die("路由 %s 缺少 domains" % name)
        for d in domains:
            check_domain(d, "route.domains")
        prefix = str(r.get("path_prefix", ""))
        if prefix and not re.fullmatch(r"/[A-Za-z0-9._~%/-]*", prefix):
            die("非法 path_prefix %r" % prefix)
        if str(r.get("priority", "10")) != "" and not re.fullmatch(r"\d{1,4}", str(r.get("priority", "10"))):
            die("非法 priority")
    for r in s["tcp_routes"]:
        name = str(r.get("name", ""))
        if not NAME_RE.fullmatch(name) or name in seen:
            die("非法或重复 TCP 路由名 %r" % name)
        seen.add(name)
        check_domain(r.get("sni", ""), "tcp.sni")
        if not ADDR_RE.fullmatch(str(r.get("address", ""))):
            die("非法 TCP address %r" % r.get("address"))


def host_rule(domains, path_prefix=""):
    parts = ["Host(" + chr(96) + d + chr(96) + ")" for d in domains]
    rule = " || ".join(parts)
    if path_prefix:
        rule += " && PathPrefix(" + chr(96) + path_prefix + chr(96) + ")"
    return rule


def route_tls(s, indent="      "):
    if s["wizard_tls_mode"] == "acme" and s["wizard_domain"]:
        reg = ".".join(s["wizard_domain"].split(".")[-2:])
        return [
            indent + "tls:",
            indent + "  certResolver: letsencrypt",
            indent + "  domains:",
            indent + '    - main: ' + q(s["wizard_domain"]),
            indent + "      sans:",
            indent + "        - " + q("*." + reg),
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
    # 仅保留最近 5 份备份
    all_bak = sorted((dynamic_dir.parent / "backups").iterdir())
    for old in all_bak[:-5]:
        shutil.rmtree(old, ignore_errors=True) if old.is_dir() else old.unlink(missing_ok=True)


def gen_fnos(s):
    if not as_bool(s["fnos_proxy_enabled"], True):
        return []
    domains = [s["wizard_domain"]] if s["wizard_domain"] else []
    domains += [d for d in s["domain_aliases"] if d not in domains]
    lines = ["# 飞牛(FnOS) 系统主页反代 —— 由统一生成器产出"]
    lines += ["http:", "  routers:"]
    for proto, ep, port in (("http", "web", s["fnos_http_port"]), ("https", "websecure", s["fnos_https_port"])):
        lines += ["    fnos-system-" + proto + ":", "      entryPoints: [" + ep + "]"]
        if domains:
            lines += ["      rule: " + q(host_rule(domains))]
        else:
            lines += ["      # 未配置域名时作为兜底网关（请尽快在设置中填写基础域名）"]
        lines += ["      service: fnos-system-" + proto, "      middlewares:", "        - secure-headers@file"]
        if proto == "https":
            lines += route_tls(s)
        lines += ["      priority: 1", ""]
    lines += ["  services:"]
    lines += ["    fnos-system-http:", "      loadBalancer:", "        servers:",
              "          - url: " + q("http://host.docker.internal:" + s["fnos_http_port"]),
              "        passHostHeader: true", ""]
    lines += ["    fnos-system-https:", "      loadBalancer:",
              "        serversTransport: fnos-skip-tls", "        servers:",
              "          - url: " + q("https://host.docker.internal:" + s["fnos_https_port"]),
              "        passHostHeader: true", ""]
    lines += ["  serversTransports:", "    fnos-skip-tls:",
              "      insecureSkipVerify: true", "      minVersion: " + s["tls_min_version"],
              "      curvePreferences:"]
    lines += ["        - " + c for c in s["tls_curves"]]
    return lines


def gen_redirect(s, dynamic_dir):
    lines = ["# HTTP -> HTTPS 与别名域名跳转 —— 由统一生成器产出", "http:"]
    if as_bool(s["wizard_https_only"], True):
        lines += ["  routers:", "    http-to-https:",
                  "      entryPoints: [web]", "      rule: " + q("HostRegexp(" + chr(96) + ".*" + chr(96) + ")"),
                  "      middlewares: [redirect-to-https@file]", "      service: dummy-svc", "      priority: 2",
                  "  services:", "    dummy-svc:", "      loadBalancer:", "        servers:",
                  "          - url: " + q("http://127.0.0.1:65535")]
    mids = []
    if as_bool(s["wizard_https_only"], True):
        mids += ["    redirect-to-https:", "      redirectScheme:",
                 "        scheme: https", "        port: " + q(s["https_port"]), "        permanent: true"]
    for i, rd in enumerate(s["redirects"]):
        if not rd.get("regex") or not rd.get("replacement"):
            continue
        mids += ["    redirect-alias-%d:" % i, "      redirectRegex:",
                 "        regex: " + q(rd["regex"]), "        replacement: " + q(rd["replacement"]),
                 "        permanent: true"]
    if mids:
        lines += ["  middlewares:"] + mids
    return lines


def gen_tls(s):
    lines = ["# TLS 存储与选项 —— 由统一生成器产出"]
    mode = s["wizard_tls_mode"]
    cert_file = key_file = ""
    if mode == "fnos":
        base = str(s["wizard_cert_host_dir"]).rstrip("/")
        fc = str(s.get("fnos_cert_fullchain") or "")
        ky = str(s.get("fnos_cert_key") or "")
        if fc.startswith(base + "/") and ky.startswith(base + "/"):
            cert_file = "/cert/" + fc[len(base) + 1:]
            key_file = "/cert/" + ky[len(base) + 1:]
        else:
            # 目录不匹配时退化为按文件名在 /cert 下查找（需用户确认 wizard_cert_host_dir）
            cert_file = "/cert/" + Path(fc).name if fc else ""
            key_file = "/cert/" + Path(ky).name if ky else ""
        if not cert_file or not key_file:
            return lines
    elif mode == "custom":
        cert_file = "/data/certificates/" + s["wizard_cert_file"]
        key_file = "/data/certificates/" + s["wizard_key_file"]
    elif mode == "acme":
        lines += ["# ACME 证书由 certificatesResolvers.letsencrypt 按路由 certResolver 签发"]
    else:
        lines += ["# 自签证书由 Traefik 默认行为提供"]
    if cert_file and key_file:
        lines += ["tls:", "  stores:", "    default:", "      defaultCertificate:",
                  "        certFile: " + q(cert_file), "        keyFile: " + q(key_file)]
    lines += ["  options:", "    default:", "      minVersion: " + s["tls_min_version"],
              "      curvePreferences:"]
    lines += ["        - " + c for c in s["tls_curves"]]
    return lines


def gen_middlewares(s):
    lines = ["# 动态中间件 —— 由统一生成器产出（不再覆盖用户手写 middlewares.yml）",
             "http:", "  middlewares:", "    secure-headers:"]
    chain = ["http-header"]
    if as_bool(s["xff_fix_enabled"]):
        chain.append("xff2realip@file")
    if as_bool(s["waf_enabled"]):
        chain.append("my-waf@file")
    if len(chain) > 1:
        lines += ["      chain:", "        middlewares:"]
        lines += ["          - " + c for c in chain]
    else:
        lines += ["      headers:", "        sslRedirect: false", "        forceSTSHeader: false",
                  "        contentTypeNosniff: true", "        browserXssFilter: true",
                  "        frameDeny: false", '        customFrameOptionsValue: ""',
                  "        customResponseHeaders:",
                  '          Content-Security-Policy: "frame-ancestors *;"',
                  "        sslProxyHeaders:", '          X-Forwarded-Proto: "https"']
        if as_bool(s["cors_enabled"]):
            lines += ["        accessControlAllowMethods:", "          - GET", "          - OPTIONS",
                      "          - PUT", "          - POST", "          - DELETE", "          - PATCH",
                      "        accessControlAllowOriginList:"]
            lines += ["          - " + q(o) for o in (s["cors_origins"] or ["*"])]
            lines += ["        accessControlAllowHeaders:", '          - "*"',
                      "        accessControlExposeHeaders:", '          - "*"',
                      "        accessControlMaxAge: 100", "        addVaryHeader: true"]
    if len(chain) > 1:
        lines += ["    http-header:", "      headers:", "        sslRedirect: false",
                  "        forceSTSHeader: false", "        contentTypeNosniff: true",
                  "        browserXssFilter: true", "        frameDeny: false",
                  '        customFrameOptionsValue: ""',
                  "        customResponseHeaders:",
                  '          Content-Security-Policy: "frame-ancestors *;"',
                  "        sslProxyHeaders:", '          X-Forwarded-Proto: "https"']
        if as_bool(s["cors_enabled"]):
            lines += ["        accessControlAllowMethods:", "          - GET", "          - OPTIONS",
                      "          - PUT", "          - POST", "          - DELETE", "          - PATCH",
                      "        accessControlAllowOriginList:"]
            lines += ["          - " + q(o) for o in (s["cors_origins"] or ["*"])]
            lines += ["        accessControlAllowHeaders:", '          - "*"',
                      "        accessControlExposeHeaders:", '          - "*"',
                      "        accessControlMaxAge: 100", "        addVaryHeader: true"]
        if as_bool(s["xff_fix_enabled"]):
            lines += ["    xff2realip:", "      plugin:", "        xff-fix: {}"]
        if as_bool(s["waf_enabled"]):
            lines += ["    my-waf:", "      plugin:", "        coraza-http-wasm-traefik:",
                      "          directives:", "            - SecRuleEngine On",
                      "            - SecDebugLog /dev/stdout"]
    users = s["basic_auth_users"]
    lines += ["    basic-auth:", "      basicAuth:", "        users:"]
    if users:
        for u in users:
            lines += ["          - " + q(str(u["user"]) + ":" + str(u["hash"]))]
    else:
        lines += ["          - " + q("admin:$2y$05$REPLACE_WITH_YOUR_htpasswd_OUTPUT")]
    if as_bool(s["wizard_dashboard_enable"]) and s["wizard_dashboard_pass"]:
        import subprocess
        try:
            h = subprocess.check_output(["openssl", "passwd", "-apr1", str(s["wizard_dashboard_pass"])], stderr=subprocess.DEVNULL).decode().strip()
        except Exception:
            h = ""
        lines += ["    dash-auth:", "      basicAuth:", "        users:"]
        if h:
            lines += ["          - " + q(str(s["wizard_dashboard_user"] or "admin") + ":" + h)]
        else:
            lines += ["          - " + q("admin:$2y$05$REPLACE_WITH_YOUR_htpasswd_OUTPUT")]
    return lines


def gen_dashboard(s):
    if not as_bool(s["wizard_dashboard_enable"]) or not s["wizard_dashboard_pass"]:
        return []
    lines = ["# 远程 Dashboard（HTTPS + BasicAuth）—— 由统一生成器产出",
             "http:", "  routers:", "    dashboard:"]
    ep = "websecure"
    lines += ["      entryPoints: [" + ep + "]"]
    if s["wizard_domain"]:
        lines += ["      rule: " + q("Host(" + chr(96) + "traefik." + s["wizard_domain"] + chr(96) + ") && PathPrefix(" + chr(96) + "/dashboard" + chr(96) + ")")]
    lines += ["      service: api@internal", "      middlewares:",
              "        - secure-headers@file", "        - dash-auth@file"]
    lines += route_tls(s)
    lines += ["      priority: 100"]
    return lines


def gen_routes(s):
    if not s["routes"]:
        return []
    lines = ["# 手动路由与 App Center 映射 —— 由统一生成器产出", "http:", "  routers:"]
    for r in s["routes"]:
        name = r["name"]
        lines += ["    " + name + ":", "      entryPoints: [" + ", ".join(r.get("entrypoints") or ["websecure"]) + "]",
                  "      rule: " + q(host_rule(r["domains"], str(r.get("path_prefix", "")))),
                  "      service: " + name + "-svc"]
        mids = ["secure-headers@file"]
        if r.get("strip_prefix"):
            mids.append("strip-" + name + "@file")
        for extra in (r.get("middlewares") or []):
            if extra and extra not in mids:
                mids.append(extra)
        lines += ["      middlewares:"]
        lines += ["        - " + m for m in mids]
        if r.get("tls", True) and "websecure" in (r.get("entrypoints") or ["websecure"]):
            lines += route_tls(s)
        lines += ["      priority: " + str(r.get("priority", 10)), ""]
    lines += ["  services:"]
    for r in s["routes"]:
        name = r["name"]
        lines += ["    " + name + "-svc:", "      loadBalancer:"]
        if r.get("servers_transport"):
            lines += ["        serversTransport: " + str(r["servers_transport"])]
        lines += ["        servers:", "          - url: " + q(check_target(r["target"]))]
        if r.get("pass_host_header", True):
            lines += ["        passHostHeader: true"]
        lines += [""]
    strip = [r for r in s["routes"] if r.get("strip_prefix") and r.get("path_prefix")]
    if strip:
        lines += ["  middlewares:"]
        for r in strip:
            lines += ["    strip-" + r["name"] + ":", "      stripPrefix:",
                      "        prefixes:", "          - " + q(r["path_prefix"])]
    return lines


def gen_tcp(s):
    if not s["tcp_routes"]:
        return []
    lines = ["# TCP 透传（FN Connect / 飞牛 gRPC）—— 由统一生成器产出", "tcp:", "  routers:"]
    for r in s["tcp_routes"]:
        lines += ["    " + r["name"] + ":", "      entryPoints: [" + ", ".join(r.get("entrypoints") or ["websecure"]) + "]",
                  "      rule: " + q("HostSNI(" + chr(96) + r["sni"] + chr(96) + ")"),
                  "      service: " + r["name"] + "-svc"]
        if r.get("passthrough", True):
            lines += ["      tls:", "        passthrough: true"]
    lines += ["  services:"]
    for r in s["tcp_routes"]:
        lines += ["    " + r["name"] + "-svc:", "      loadBalancer:", "        servers:",
                  "          - address: " + q(r["address"])]
    return lines


def sync_static(pkg_docker, data_dir, s):
    src = pkg_docker / "traefik.yaml"
    dst = data_dir / "traefik.yaml"
    if src.exists():
        text = src.read_text(encoding="utf-8")
        caserver = "https://acme-staging-v02.api.letsencrypt.org/directory" if s["wizard_acme_ca"] == "staging" else "https://acme-v02.api.letsencrypt.org/directory"
        text = text.replace("__ACME_CASERVER__", caserver)
        # 可信 IP 列表同步（仅替换 websecure 的首个 trustedIPs 块）
        ips = s["trusted_ips"]
        if ips:
            pattern = re.compile(r"(  websecure:\n(?:.*\n)*?      trustedIPs:\n)((?:        - .*\n)+)")
            repl = lambda m: m.group(1) + "".join("        - " + q(x) + "\n" for x in ips)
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
    backup_generated(dynamic_dir)
    outputs = {
        "zz-generated-fnos.yml": gen_fnos(s),
        "zz-generated-redirect.yml": gen_redirect(s, dynamic_dir),
        "zz-generated-tls.yml": gen_tls(s),
        "zz-generated-middlewares.yml": gen_middlewares(s),
        "zz-generated-dashboard.yml": gen_dashboard(s),
        "zz-generated-routes.yml": gen_routes(s),
        "zz-generated-tcp.yml": gen_tcp(s),
    }
    for name, lines in outputs.items():
        write_file(dynamic_dir / name, lines if lines else ["# 当前未启用"])
    # 种子文件：仅首次安装拷贝，保留用户修改
    for seed_name in ("external-service.yml", "middlewares.yml"):
        target = dynamic_dir / seed_name
        src = pkg_docker / "dynamic" / seed_name
        if not target.exists() and src.exists():
            shutil.copy2(src, target)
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
