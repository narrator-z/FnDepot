#!/usr/bin/env python3
"""Traefik fnOS 统一网关控制服务 v2.1（Python 3 标准库）。

监听 TRIM_APPDEST/app.sock，由 fnOS 统一网关代理 /app/narratorz-traefik。
网关已完成登录校验；要求 X-Trim-Userid，写接口要求 X-Trim-Isadmin=true。
"""
import json
import os
import re
import shutil
import ssl
import socket
import subprocess
import threading
import time
import sys
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

APPDEST = Path(os.environ.get("TRIM_APPDEST", "/target"))
DATA = Path(os.environ.get("TRIM_DATA_SHARE_PATHS", "/data").split(":")[0])
HERE = Path(__file__).resolve().parent
UI_DIR = Path("/app/ui") if Path("/app/ui").is_dir() else HERE.parent / "ui"
CMD_DIR = Path("/app/cmd") if (Path("/app/cmd") / "generate_config.py").is_file() else HERE
SOCKET_PATH = APPDEST / "app.sock"
PREFIX = "/app/narratorz-traefik-Application"
DOCKER_SOCK = "/var/run/docker.sock"
APP_CENTER_ROOT = Path("/host/appcenter")
HOST_APPS = Path("/host/apps")
HOST_APPDATA = Path("/host/appdata")
APP_CENTER_ROOTS = [APP_CENTER_ROOT, Path("/host/local_appcenter")] + [
    Path("/host/vol%d_appcenter" % n) for n in range(2, 10)
]
APPDATA_ROOTS = [HOST_APPDATA, Path("/host/local_appdata")] + [
    Path("/host/vol%d_appdata" % n) for n in range(2, 10)
]
_PORT_CACHE = {}
FILE_RE = re.compile(r"^[A-Za-z0-9._-]+$")
NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$")
BT = chr(96)

sys.path.insert(0, str(CMD_DIR))
import generate_config as gen
import reference_importer as importer


def unix_get(sock_path, path, timeout=4):
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        s.connect(sock_path)
        s.sendall(("GET " + path + " HTTP/1.0\r\nHost: localhost\r\n\r\n").encode())
        buf = b""
        while True:
            chunk = s.recv(65536)
            if not chunk:
                break
            buf += chunk
            if len(buf) > 4 * 1024 * 1024:
                break
        head, _, body = buf.partition(b"\r\n\r\n")
        status = int(head.split(b"\r\n")[0].split()[1])
        if b"chunked" in head.lower():
            out = b""
            while True:
                line, sep, rest = body.partition(b"\r\n")
                if not sep:
                    break
                size = int(line.split(b";")[0], 16)
                if size == 0:
                    break
                out += rest[:size]
                body = rest[size + 2:]
            body = out
        return status, body.decode("utf-8", "replace")
    finally:
        s.close()


def http_get(url, timeout=3):
    from urllib.request import urlopen
    try:
        with urlopen(url, timeout=timeout) as r:
            return r.status, json.loads(r.read(2 * 1024 * 1024).decode("utf-8", "replace"))
    except Exception as e:
        return 0, {"error": str(e)}


def load_json(path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return default


def fnos_snapshot():
    setting = load_json("/host/fnos-setting.json", {}) or {}
    certs = load_json("/host/fnos-certs.json", []) or []
    gw = load_json("/host/fnos-gateway-certs.json", []) or []
    fw = load_json("/host/fw.json", {}) or {}
    ports = []
    try:
        for rule in fw.get("rules", []):
            if rule.get("allow") and rule.get("flowdir") == 0 and rule.get("pro") == 0:
                ports += (rule.get("ports") or {}).get("ranges", {}).get("ports", [])
    except Exception:
        pass
    inv = []
    for c in certs if isinstance(certs, list) else []:
        if isinstance(c, dict):
            inv.append({
                "domain": c.get("domain", ""), "san": c.get("san", []),
                "fullchain": c.get("fullchain") or c.get("certificate") or "",
                "privateKey": c.get("privateKey") or "",
                "used": bool(c.get("used")), "validFrom": c.get("validFrom"), "validTo": c.get("validTo"),
            })
    hosts = [{"host": g.get("host", ""), "cert": g.get("cert", "")} for g in gw if isinstance(g, dict)] if isinstance(gw, list) else []
    return {
        "http_port": (setting.get("schema", {}).get("http") or {}).get("port"),
        "https_port": (setting.get("schema", {}).get("https") or {}).get("port"),
        "force_https": setting.get("force_https", False), "redirect": setting.get("redirect", False),
        "firewall_ports": sorted(set(int(p) for p in ports if str(p).isdigit())),
        "cert_inventory": inv, "gateway_hosts": hosts,
    }


def containers():
    code, body = unix_get(DOCKER_SOCK, "/containers/json?all=1")
    if code != 200:
        return None
    return json.loads(body)


def unix_post(sock_path, path, timeout=15):
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        s.connect(sock_path)
        s.sendall(("POST " + path + " HTTP/1.0\r\nHost: localhost\r\nContent-Length: 0\r\n\r\n").encode())
        buf = b""
        while True:
            chunk = s.recv(65536)
            if not chunk:
                break
            buf += chunk
            if len(buf) > 1024 * 1024:
                break
        head = buf.split(b"\r\n\r\n", 1)[0]
        status = int(head.split(b"\r\n")[0].split()[1])
        return status, buf.decode("utf-8", "replace")
    finally:
        s.close()


def route_by_meta(state, source, key, value):
    for r in state.get("routes", []):
        if r.get("source") == source and (r.get("meta") or {}).get(key) == value:
            return r
    return None


def recommended_target(c, public=None, private=None):
    """同网络容器名直连时用容器内部端口；非同网络用宿主机发布端口。"""
    nets = (c.get("NetworkSettings") or {}).get("Networks") or {}
    cname = (c.get("Names") or [""])[0].lstrip("/")
    if "trim-default" in nets and private:
        return "http://" + cname + ":" + str(private)
    port = public or private
    return ("http://host.docker.internal:" + str(port)) if port else ""


def _label_routes(labels, cname):
    """解析容器上的 traefik.http.routers.* 标签，供 Docker 页面展示 label 已启用路由。"""
    routers = {}
    for k, v in labels.items():
        prefix = "traefik.http.routers."
        if not k.startswith(prefix):
            continue
        rest = k[len(prefix):]
        parts = rest.split(".")
        if len(parts) < 2:
            continue
        rname, field = parts[0], ".".join(parts[1:])
        routers.setdefault(rname, {})[field] = v
    out = []
    for rname, spec in sorted(routers.items()):
        rule = spec.get("rule", "")
        if not rule:
            continue
        out.append({
            "name": rname,
            "rule": rule,
            "entrypoints": spec.get("entrypoints", ""),
            "middlewares": spec.get("middlewares", ""),
            "priority": spec.get("priority", ""),
            "service": spec.get("service", ""),
            "is_self": rname == cname,
        })
    return out


def docker_discovery(state):
    cs = containers()
    if cs is None:
        return {"ok": False, "error": "docker.sock 不可读", "containers": []}
    out = []
    for c in cs:
        labels = c.get("Labels") or {}
        cname = (c.get("Names") or [""])[0].lstrip("/")
        nets = list((c.get("NetworkSettings") or {}).get("Networks") or [])
        ports = []
        for p in c.get("Ports") or []:
            if p.get("Type") == "tcp":
                ports.append({"private": p.get("PrivatePort"), "public": p.get("PublicPort"), "ip": p.get("IP")})
        # 优先选有宿主发布的端口（与旧行为一致），并同时给出内部端口
        default = next((p for p in ports if p.get("public")), None) or (ports[0] if ports else None)
        default_public = default.get("public") if default else None
        default_private = default.get("private") if default else None
        route = route_by_meta(state, "docker", "container", cname)
        label_routes = _label_routes(labels, cname)
        out.append({
            "name": cname, "image": c.get("Image", ""), "state": c.get("State", ""),
            "status": c.get("Status", ""),
            "networks": nets, "ports": ports,
            "traefik_enable": labels.get("traefik.enable", ""),
            "compose_project": labels.get("com.docker.compose.project", ""),
            "label_routes": label_routes,
            "label_routed": bool(label_routes) and str(labels.get("traefik.enable", "true")).lower() != "false",
            "traefik_rule": label_routes[0]["rule"] if label_routes else "",
            "recommended_target": recommended_target(c, default_public, default_private),
            "proxy_route": route,
        })
    # label 已启用的容器排在前面，方便发现
    out.sort(key=lambda c: (0 if c.get("label_routed") else 1, c["name"].lower()))
    return {"ok": True, "containers": out}


_LOG_PORT_RE = re.compile(
    rb"(?:Rocket has launched from|listening on|Listening on|Uvicorn running on|Server listening on|Server is running at)"
    rb"\s+(?:https?://)?[^\s:]+:(\d{2,5})"
)


def _wizard_port(app_dir):
    """从 /host/apps/<app>/wizard/(upgrade|config|install) 的端口字段取实际值（Gitea/Lucky/WeKnora 等）。"""
    for name in ("upgrade", "config", "install"):
        fp = HOST_APPS / app_dir / "wizard" / name
        if not fp.is_file():
            continue
        try:
            data = json.loads(fp.read_text(encoding="utf-8", errors="ignore"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, list):
            continue
        found = ""
        for step in data:
            if not isinstance(step, dict):
                continue
            for item in step.get("items") or []:
                if not isinstance(item, dict):
                    continue
                field = str(item.get("field") or "")
                if field != "port" and not field.lower().endswith("_port"):
                    continue
                v = str(item.get("initValue") or "").strip()
                if v.isdigit() and 1 <= int(v) <= 65535:
                    if field == "port":
                        return v
                    found = found or v
        if found:
            return found
    return ""


def _find_json_http_port(obj):
    if isinstance(obj, dict):
        v = str(obj.get("http_port") or "").strip()
        if v.isdigit() and 1 <= int(v) <= 65535:
            return v
        for sub in obj.values():
            got = _find_json_http_port(sub)
            if got:
                return got
    elif isinstance(obj, list):
        for sub in obj:
            got = _find_json_http_port(sub)
            if got:
                return got
    return ""


def _runtime_config_port(app_dir):
    """从应用自身配置文件读取实际监听端口（Syncthing config.xml / OpenList config.json 等）。"""
    for root in APPDATA_ROOTS:
        ad = root / app_dir
        if not ad.is_dir():
            continue
        for xp in (ad / "config.xml", ad / "data" / "config.xml"):
            try:
                if not xp.is_file():
                    continue
                txt = xp.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            m = re.search(r"<gui\b[^>]*>(.*?)</gui>", txt, re.S)
            seg = m.group(1) if m else txt
            am = re.search(r"<address>[^<]*:(\d{2,5})</address>", seg)
            if am:
                return am.group(1)
        for jp in (ad / "data" / "config.json", ad / "config.json"):
            try:
                if not jp.is_file():
                    continue
                d = json.loads(jp.read_text(encoding="utf-8", errors="ignore"))
            except (OSError, ValueError):
                continue
            got = _find_json_http_port(d)
            if got:
                return got
            if isinstance(d, dict):
                for k in ("port", "Port", "web_port"):
                    v = str(d.get(k) or "").strip()
                    if v.isdigit() and 1 <= int(v) <= 65535:
                        return v
    return ""


def _scan_log_port(path, max_bytes=96 * 1024 * 1024):
    try:
        size = path.stat().st_size
        f = path.open("rb")
    except OSError:
        return ""
    pos = size
    carry = b""
    step = 1024 * 1024
    try:
        while pos > 0 and size - pos < max_bytes:
            start = max(0, pos - step, size - max_bytes)
            f.seek(start)
            buf = f.read(pos - start)
            data = buf + carry
            ms = list(_LOG_PORT_RE.finditer(data))
            if ms:
                return ms[-1].group(1).decode("ascii", "ignore")
            carry = buf[:256]
            pos = start
    except OSError:
        pass
    finally:
        f.close()
    return ""


def _log_port(app_dir):
    for root in APPDATA_ROOTS:
        ad = root / app_dir
        for name in ("info.log", "app.log", "server.log"):
            lp = ad / name
            if not lp.is_file():
                continue
            now = time.time()
            try:
                st = lp.stat()
                key = (str(lp), st.st_size, st.st_mtime)
            except OSError:
                continue
            hit = _PORT_CACHE.get(key)
            if hit and now - hit[0] < 300:
                return hit[1]
            if not hit:
                port = _scan_log_port(lp)
                _PORT_CACHE[key] = (now, port)
                if len(_PORT_CACHE) > 64:
                    _PORT_CACHE.clear()
            else:
                port = hit[1]
            if port:
                return port
    return ""


def resolve_app_port(app_dir, item):
    """解析应用实际访问端口：ui/config 字面量 > 应用运行时配置 > 运行日志 > wizard 实际值。"""
    port = str(item.get("port") or "").strip()
    if port.isdigit():
        return port
    for fn in (_runtime_config_port, _log_port, _wizard_port):
        v = fn(app_dir)
        if v and str(v).isdigit():
            return str(v)
    return ""


def _belongs_to_app(cname, c, app_dir):
    """只认确实归属于某个飞牛应用的容器，避免同名/前缀相同的独立 docker compose 串号。"""
    if cname == app_dir:
        return True
    labels = c.get("Labels") or {}
    marker = "/@appcenter/" + app_dir + "/"
    for key in ("com.docker.compose.project.working_dir", "com.docker.compose.project.config_files"):
        if marker in str(labels.get(key) or ""):
            return True
    return False


def installed_apps(state):
    """扫描所有已挂载卷的 @appcenter/*/ui/config + manifest + 运行配置/日志 + docker.sock。"""
    cs = containers() or []
    by_name = {(c.get("Names") or [""])[0].lstrip("/"): c for c in cs}
    compose_port_re = re.compile(r"^\s*-\s*[\"']?(?:\d+:)?(\d{2,5}):\d{2,5}")
    apps = []
    seen = set()
    roots = [r for r in APP_CENTER_ROOTS if r.is_dir()]
    if not roots:
        return {"ok": False, "error": "未挂载 @appcenter", "apps": []}
    for root in roots:
      for d in sorted(root.iterdir()):
        if not d.is_dir() or d.name == "narratorz-traefik":
            continue
        cfg = load_json(d / "ui" / "config", {}) or {}
        entries = cfg.get(".url") or {}
        if not entries:
            continue
        app_dir = d.name
        try:
            var_link = Path("/host/apps") / d.name / "var"
            if var_link.is_symlink():
                app_dir = var_link.resolve().name or d.name
        except OSError:
            pass
        manifest = {}
        mtext = ""
        mfile = Path("/host/apps") / d.name / "manifest"
        if not mfile.is_file():
            mfile = d / "manifest"
        try:
            mtext = mfile.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            pass
        for line in mtext.splitlines():
            if "=" in line and not line.strip().startswith("#"):
                k, _, v = line.partition("=")
                manifest[k.strip()] = v.strip().strip('"')
        for entry_id, item in entries.items():
            if not isinstance(item, dict) or item.get("noDisplay") or entry_id in seen:
                continue
            seen.add(entry_id)
            route = route_by_meta(state, "appcenter", "app_id", entry_id)
            saved_port = str((route.get("meta") or {}).get("port") or "").strip() if route else ""
            port = saved_port if saved_port.isdigit() else resolve_app_port(app_dir, item)
            if not port.isdigit():
                # 从 compose ports 或 docker.sock 补齐模板端口变量
                cfile = d / "docker" / "docker-compose.yaml"
                if not cfile.exists():
                    cfile = d / "docker" / "docker-compose.yml"
                if cfile.exists():
                    try:
                        for line in cfile.read_text(encoding="utf-8", errors="ignore").splitlines():
                            m = compose_port_re.match(line)
                            if m:
                                port = m.group(1)
                                break
                    except OSError:
                        pass
                if not port.isdigit():
                    for cname, c in by_name.items():
                        if _belongs_to_app(cname, c, d.name):
                            for p in c.get("Ports") or []:
                                if p.get("PublicPort"):
                                    port = str(p["PublicPort"])
                                    break
                            if port.isdigit():
                                break
            cinfo = by_name.get(d.name) or next((c for n, c in by_name.items()
                                                if _belongs_to_app(n, c, d.name)), None)
            if cinfo and port.isdigit():
                pub = next((p.get("PublicPort") for p in (cinfo.get("Ports") or [])
                            if str(p.get("PublicPort")) == str(port)), None)
                priv = next((p.get("PrivatePort") for p in (cinfo.get("Ports") or [])
                             if str(p.get("PublicPort")) == str(port) or str(p.get("PrivatePort")) == str(port)), None)
                target = recommended_target(cinfo, pub, priv or (int(port) if port.isdigit() else None))
            else:
                target = ("http://host.docker.internal:" + port) if port.isdigit() else ""
            apps.append({
                "app_id": entry_id, "app_dir": d.name,
                "title": next((x for x in (item.get("title"), manifest.get("display_name"))
                               if x and not str(x).startswith("${")), d.name),
                "desc": item.get("desc", ""), "protocol": item.get("protocol", "http"),
                "port": port, "url": item.get("url", "/"), "gatewayPrefix": item.get("gatewayPrefix", ""),
                "allUsers": item.get("allUsers", False),
                "container": ((cinfo.get("Names") or [""])[0].lstrip("/")) if cinfo else "",
                "networks": list((cinfo.get("NetworkSettings") or {}).get("Networks") or {}) if cinfo else [],
                "compose_project": ((cinfo.get("Labels") or {}).get("com.docker.compose.project", "")) if cinfo else "",
                "recommended_target": target,
                "proxy_route": route,
            })
    return {"ok": True, "apps": apps}


def traefik_rawdata():
    code, data = http_get("http://traefik:8080/api/rawdata")
    if code != 200:
        return {"ok": False, "error": data.get("error", "rawdata 不可用")}
    return {
        "ok": True,
        "routers": sorted((data.get("routers") or {}).keys()),
        "tcp_routers": sorted((data.get("tcpRouters") or {}).keys()),
        "tcp_services": sorted((data.get("tcpServices") or {}).keys()),
        "services": sorted((data.get("services") or {}).keys()),
        "middlewares": sorted((data.get("middlewares") or {}).keys()),
        "tls_certs": len(data.get("tls", {}).get("certificates") or []),
    }


def cert_info():
    rows = []
    cdir = DATA / "certificates"
    for p in sorted(cdir.iterdir()) if cdir.is_dir() else []:
        if not p.is_file() or p.suffix.lower() not in (".crt", ".pem", ".key"):
            continue
        row = {"name": p.name, "size": p.stat().st_size, "subject": "", "notAfter": ""}
        if p.suffix.lower() in (".crt", ".pem"):
            try:
                out = subprocess.check_output(["openssl", "x509", "-noout", "-subject", "-enddate", "-in", str(p)], stderr=subprocess.DEVNULL).decode("utf-8", "replace")
                row["subject"] = out.splitlines()[0].split("=", 1)[-1].strip()
                row["notAfter"] = out.splitlines()[-1].split("=", 1)[-1].strip()
            except Exception:
                pass
        rows.append(row)
    return rows


def proxies_summary(state, fnos, raw, disc=None):
    out = []
    if gen.as_bool(state.get("fnos_proxy_enabled"), True):
        out.append({
            "id": "fnos", "source": "fnos", "name": "fnos-system", "enabled": True,
            "domains": gen.fnos_domains(state), "path_prefix": "",
            "target": gen.fnos_proxy_backend(state)[3],
            "middlewares": ["global-security@file"], "priority": 1,
            "active": any(r.startswith("fnos-system-https@") for r in raw.get("routers", [])),
        })
    if gen.as_bool(state.get("wizard_wildcard")):
        bases = [b for b in [str(state.get("wizard_base_domain", "")).strip(".").lower()] + gen.base_like_aliases(state) if b]
        out.append({
            "id": "wildcard", "source": "wildcard", "name": "wildcard-catchall", "enabled": True,
            "domains": ["*." + b for b in bases], "path_prefix": "",
            "target": gen.fnos_proxy_backend(state)[3],
            "middlewares": ["global-security@file"], "priority": 1,
            "active": any(r.startswith("wildcard-catchall@") for r in raw.get("routers", [])),
        })
    for r in state.get("routes", []):
        is_tcp = r.get("source") == "tcp"
        mids = ["global-security"] if not is_tcp and not r.get("no_default_headers") else []
        mids += [m for m in (r.get("middlewares") or []) if m not in mids]
        out.append({
            "id": r.get("id", r["name"]), "source": r.get("source"), "name": r["name"],
            "enabled": r.get("enabled") is not False,
            "domains": r.get("domains", []) if is_tcp else gen.expand_domains(r.get("domains", []), state),
            "subdomain": r.get("subdomain", ""), "path_prefix": r.get("path_prefix", ""),
            "target": r.get("target", ""), "middlewares": mids,
            "priority": r.get("priority", 10),
            "active": (r["name"] + "@file" in raw.get("tcp_routers", []) or r["name"] + "@tcp" in raw.get("tcp_routers", []))
                      if is_tcp else (r["name"] + "@file" in raw.get("routers", [])),
        })
    # Docker 标签直接启用的路由（traefik.enable=true + traefik.http.routers.*.rule）
    label_names = set()
    for c in (disc or {}).get("containers", []):
        if not c.get("label_routed"):
            continue
        for lr in c.get("label_routes") or []:
            label_names.add(lr["name"])
            hosts = re.findall(r"Host\(`([^`]+)`\)", lr["rule"])
            prefix = re.search(r"PathPrefix\(`([^`]+)`\)", lr["rule"])
            mws = [m.strip() for m in str(lr.get("middlewares") or "").split(",") if m.strip()]
            out.append({
                "id": "label-" + c["name"] + "-" + lr["name"], "source": "docker-label",
                "name": lr["name"], "enabled": True,
                "domains": hosts, "path_prefix": prefix.group(1) if prefix else "",
                "target": c.get("recommended_target", ""), "middlewares": mws,
                "priority": int(lr["priority"]) if str(lr.get("priority") or "").isdigit() else 10,
                "active": (lr["name"] + "@docker") in raw.get("routers", []),
            })
    # 标签路由已接管时隐藏同名文件路由，避免总览出现重复/未加载误导
    out = [p for p in out if not (p["source"] in ("docker", "appcenter", "custom") and p["name"] in label_names)]
    return out


def docker_label_names(state):
    """容器 Docker labels 声明的 Traefik 路由名：文件路由无法修改/停用它们。"""
    names = set()
    for c in docker_discovery(state).get("containers", []):
        if not c.get("label_routed"):
            continue
        for lr in c.get("label_routes") or []:
            names.add(lr["name"])
    return names


def alerts(state, fnos, raw, disc):
    out = []
    hp, sp = str(state.get("http_port", "")), str(state.get("https_port", ""))
    if hp == sp:
        out.append({"level": "error", "text": "HTTP 与 HTTPS 入口端口不能相同"})
    for port in (hp, sp):
        if port in (str(fnos.get("http_port")), str(fnos.get("https_port"))):
            out.append({"level": "error", "text": "Traefik 入口端口 %s 与飞牛主入口端口冲突" % port})
    if state.get("wizard_tls_mode") == "acme" and not state.get("wizard_acme_email"):
        out.append({"level": "warn", "text": "ACME 模式未填写注册邮箱"})
    if gen.as_bool(state.get("wizard_dashboard_enable")) and not state.get("wizard_dashboard_pass"):
        out.append({"level": "warn", "text": "已启用远程 Dashboard 但未设置密码，Dashboard 路由未生成；请在「中间件」页填写 Dashboard 密码并保存"})
    if state.get("wizard_tls_mode") == "acme" and hp != "80":
        out.append({"level": "warn", "text": "HTTP-01 挑战默认需要 80 端口对外可达"})
    if state.get("wizard_tls_mode") == "fnos" and str(state.get("wizard_cert_host_dir", "")).rstrip("/") != "/usr/trim/var/trim_connect/ssls":
        if str(state.get("fnos_cert_fullchain", "")).startswith("/usr/trim/var/trim_connect/ssls/"):
            out.append({"level": "warn", "text": "证书中心挂载目录与权威证书路径不一致，请检查 wizard_cert_host_dir"})
    if gen.as_bool(state.get("wizard_wildcard")) and state.get("wizard_tls_mode") == "fnos":
        inv = fnos.get("cert_inventory") or []
        used = next((c for c in inv if c.get("used")), inv[0] if inv else {})
        san = " ".join(used.get("san") or [])
        base = state.get("wizard_base_domain", "")
        if base and ("*." + base) not in san and base not in san:
            out.append({"level": "warn", "text": "当前飞牛证书 SAN 未覆盖 *." + base + "，泛域名 HTTPS 可能不受信任"})
    if not raw.get("ok"):
        out.append({"level": "warn", "text": "Traefik 管理 API 暂不可用（容器可能未就绪）"})
    if not disc.get("ok"):
        out.append({"level": "warn", "text": "Docker 服务发现不可用"})
    if state.get("plugin_guard_note"):
        out.append({"level": "warn", "text": str(state["plugin_guard_note"])})
    return out


def _traefik_mw_status():
    code, data = http_get("http://traefik:8080/api/rawdata")
    if code != 200 or not isinstance(data, dict):
        return False, {}
    return True, (data.get("middlewares") or {})


PLUGIN_GUARD_RETRIES = 11
PLUGIN_GUARD_INTERVAL = 3


def _plugin_guard_check():
    """插件下载失败导致插件中间件不可用时，自动关闭对应开关并重建配置，避免全局链拖垮所有路由。
    Traefik API 比插件初始化更早监听（实测插件加载完成约需 18s），宽限窗口内未出现中间件属正常现象，不可误判为下载失败。"""
    for attempt in range(PLUGIN_GUARD_RETRIES):
        state = gen.load_state(DATA)
        need_waf = gen.as_bool(state.get("waf_enabled"), False)
        need_xff = gen.as_bool(state.get("xff_fix_enabled"), False)
        if not need_waf and not need_xff:
            return False
        ok, mws = _traefik_mw_status()
        if not ok:
            return False

        def mw_ok(name):
            item = mws.get(name)
            return isinstance(item, dict) and item.get("status") == "enabled" and not item.get("error")

        bad = []
        if need_waf and not mw_ok("my-waf@file"):
            bad.append("Coraza WAF")
        if need_xff and not mw_ok("xff2realip@file"):
            bad.append("xff-fix")
        if not bad:
            if state.get("plugin_guard_note"):
                state.pop("plugin_guard_note", None)
                gen.save_state(DATA, state)
            return False
        if attempt + 1 < PLUGIN_GUARD_RETRIES:
            time.sleep(PLUGIN_GUARD_INTERVAL)
    if need_waf:
        state["waf_enabled"] = False
    if need_xff:
        state["xff_fix_enabled"] = False
    state["plugin_guard_note"] = "、".join(bad) + " 插件下载失败（需访问 plugins.traefik.io），已自动关闭对应插件开关以恢复路由；如需启用请先确保插件源可达"
    try:
        regenerate(state)
    except Exception as e:
        print("plugin_guard regenerate failed: %s" % e, file=sys.stderr)
        return False
    return True


def _plugin_guard_loop():
    time.sleep(12)  # 等 Traefik 完成启动插件加载判定（默认超时约 10s）
    while True:
        try:
            _plugin_guard_check()
        except Exception as e:
            print("plugin_guard error: %s" % e, file=sys.stderr)
        time.sleep(20)


def regenerate(state):
    gen.migrate_state(state)
    gen.validate_state(state)
    gen.save_state(DATA, state)
    env = os.environ.copy()
    env["TRIM_DATA_SHARE_PATHS"] = str(DATA)
    env["TRIM_APPDEST"] = str(APPDEST)
    out = subprocess.run([sys.executable, str(CMD_DIR / "generate_config.py")], env=env, capture_output=True, text=True, timeout=30)
    if out.returncode != 0:
        raise ValueError(out.stderr.strip() or "配置生成失败")
    return {"ok": True, "message": out.stdout.strip()}


def appcenter_map(domain, port, path, url, mode):
    host, prefix = "", ""
    if url:
        try:
            u = urllib.parse.urlparse(url if "://" in url else "https://" + url)
            host, prefix = u.netloc, u.path.rstrip("/")
        except Exception:
            pass
    if not host:
        host = domain
    if not prefix:
        prefix = "/" + path.strip("/") if path.strip("/") else ""
    if port and not re.fullmatch(r"\d{2,5}", str(port)):
        raise ValueError("非法端口")
    target = "http://host.docker.internal:" + str(port) if port else ""
    name = re.sub(r"[^a-zA-Z0-9_-]", "-", (prefix or host).strip("/")).lower() or "app"
    if mode == "subdomain":
        sub = name + "." + domain if domain else name
        rule_host, suggested = [sub], "https://" + sub
    else:
        rule_host = [host] if host else ([domain] if domain else [])
        suggested = "https://" + (host or domain) + prefix
    return {
        "mode": mode, "name": name, "domains": rule_host,
        "path_prefix": prefix if mode != "subdomain" else "",
        "strip_prefix": bool(prefix) and mode != "subdomain",
        "target": target, "appcenter_custom_url": suggested,
        "label": ("Host(" + BT + rule_host[0] + BT + ")" + (" && PathPrefix(" + BT + prefix + BT + ")" if prefix and mode != "subdomain" else "")) if rule_host else "",
    }


DYNAMIC_NAME_RE = re.compile(r"^[A-Za-z0-9._-]+\.ya?ml$")


def dynamic_files():
    d = DATA / "dynamic"
    out = []
    for p in sorted(d.glob("*")) if d.is_dir() else []:
        if not p.is_file() or not DYNAMIC_NAME_RE.fullmatch(p.name):
            continue
        out.append({"name": p.name, "size": p.stat().st_size,
                    "mtime": int(p.stat().st_mtime), "generated": p.name.startswith("zz-generated-")})
    return out


def save_dynamic_file(name, content):
    if not DYNAMIC_NAME_RE.fullmatch(name) or ".." in name:
        raise ValueError("非法文件名（仅允许 .yml/.yaml）")
    if name.startswith("zz-generated-"):
        raise ValueError("zz-generated-* 由配置生成器覆盖，请改设置/路由或编辑 external-service.yml 等文件")
    if not isinstance(content, str) or len(content) > 512 * 1024 or not content.strip():
        raise ValueError("内容为空或超过 512KB")
    if "\t" in content or "\r" in content:
        raise ValueError("YAML 不允许 Tab 或 Windows 换行符")
    d = DATA / "dynamic"
    d.mkdir(parents=True, exist_ok=True)
    target = (d / name).resolve()
    if not str(target).startswith(str(d.resolve()) + os.sep):
        raise ValueError("路径越界")
    bak = DATA / "backups" / ("dynamic-edit-" + time.strftime("%Y%m%d-%H%M%S"))
    if target.exists():
        bak.mkdir(parents=True, exist_ok=True)
        shutil.copy2(target, bak / name)
    tmp = target.with_suffix(target.suffix + ".tmp")
    tmp.write_text(content, encoding="utf-8")
    os.replace(tmp, target)
    raw = traefik_rawdata()
    return {"ok": True, "saved": name, "backup": str(bak) if target.exists() else "", "traefik": raw}


class Handler(BaseHTTPRequestHandler):
    server_version = "TraefikFnosUI/2.1"

    def log_message(self, fmt, *args):
        pass

    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode("utf-8")
        elif isinstance(body, str):
            body = body.encode("utf-8")
        try:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass  # 客户端提前断开（浏览器刷新/取消请求），无需刷异常栈

    def _json_body(self):
        n = int(self.headers.get("Content-Length", "0") or 0)
        if n <= 0 or n > 512 * 1024:
            raise ValueError("请求体为空或超过 512KB")
        return json.loads(self.rfile.read(n).decode("utf-8"))

    def _ctx(self):
        path = urllib.parse.urlparse(self.path).path
        if not path.startswith(PREFIX):
            return None, None, None
        rest = path[len(PREFIX):]
        read_only = rest.startswith("/dir")
        if read_only:
            rest = rest[4:]
        uid = self.headers.get("X-Trim-Userid", "")
        is_admin = self.headers.get("X-Trim-Isadmin", "").lower() == "true"
        return rest or "/", read_only, {"uid": uid, "isAdmin": is_admin, "username": self.headers.get("X-Trim-Username", "")}

    def _require_admin(self, ctx, read_only):
        if not ctx["uid"]:
            return False, "缺少网关身份 X-Trim-Userid"
        if read_only or not ctx["isAdmin"]:
            return False, "需要管理员权限"
        return True, ""

    def do_GET(self):
        try:
            rest, read_only, ctx = self._ctx()
            if rest is None:
                return self._send(404, {"error": "Not Found"})
            if rest.startswith("/api/"):
                return self._api_get(rest, read_only, ctx)
            name = "index.html" if rest == "/" else rest.lstrip("/")
            if not re.fullmatch(r"[A-Za-z0-9._/-]+", name) or ".." in name:
                return self._send(400, "Bad Request", "text/plain; charset=utf-8")
            fp = (UI_DIR / name).resolve()
            if not str(fp).startswith(str(UI_DIR.resolve()) + os.sep) or not fp.is_file():
                return self._send(404, "Not Found", "text/plain; charset=utf-8")
            ctype = {
                ".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8",
                ".js": "text/javascript; charset=utf-8", ".json": "application/json; charset=utf-8",
                ".png": "image/png", ".svg": "image/svg+xml",
                ".bin": "text/javascript; charset=utf-8",
            }.get(fp.suffix.lower(), "application/octet-stream")
            return self._send(200, fp.read_bytes(), ctype)
        except Exception as e:
            try:
                return self._send(500, {"error": str(e)})
            except (BrokenPipeError, ConnectionResetError):
                return None

    def _api_get(self, rest, read_only, ctx):
        state = gen.load_state(DATA)
        if rest == "/api/session":
            return self._send(200, {"isAdmin": bool(ctx["uid"] and ctx["isAdmin"] and not read_only),
                                    "username": ctx["username"], "readOnly": read_only, "hasUid": bool(ctx["uid"])})
        if rest == "/api/overview":
            fnos = fnos_snapshot()
            raw = traefik_rawdata()
            disc = docker_discovery(state)
            return self._send(200, {
                "state": state, "fnos": fnos, "traefik": raw, "docker": disc,
                "certs": cert_info(), "alerts": alerts(state, fnos, raw, disc),
                "proxies": proxies_summary(state, fnos, raw, disc),
                "available_middlewares": ["global-security", "basic-auth", "strip-xff"] + [p["name"] for p in state.get("middleware_profiles", [])],
                "domain": {"base": state.get("wizard_base_domain", ""), "fnos_host": state.get("wizard_fnos_host", ""),
                           "aliases": state.get("domain_aliases", []), "wildcard": gen.as_bool(state.get("wizard_wildcard"))},
                "dashboardUrl": ("https://traefik." + state["wizard_base_domain"] + ":" + str(state.get("https_port") or "443")) if state.get("wizard_base_domain") else "",
            })
        if rest == "/api/config":
            ok, msg = self._require_admin(ctx, read_only)
            if not ok:
                return self._send(403, {"error": msg})
            return self._send(200, state)
        if rest == "/api/fnos":
            return self._send(200, fnos_snapshot())
        if rest == "/api/certs":
            return self._send(200, {"local": cert_info(), "fnos": fnos_snapshot()["cert_inventory"],
                                    "certHostDir": state.get("wizard_cert_host_dir", "")})
        if rest == "/api/discovery/docker":
            return self._send(200, docker_discovery(state))
        if rest == "/api/apps/installed":
            return self._send(200, installed_apps(state))
        if rest == "/api/traefik":
            return self._send(200, traefik_rawdata())
        if rest == "/api/dynamic":
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            fn = (q.get("file") or [""])[0]
            if fn:
                if not DYNAMIC_NAME_RE.fullmatch(fn):
                    return self._send(400, {"error": "非法文件名"})
                fp = DATA / "dynamic" / fn
                return self._send(200, {"name": fn, "content": fp.read_text(encoding="utf-8") if fp.is_file() else "", "generated": fn.startswith("zz-generated-")})
            return self._send(200, {"files": dynamic_files()})
        if rest == "/api/logs":
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            lines = min(max(int((q.get("lines") or ["200"])[0]), 1), 500)
            lp = DATA / "traefik.log"
            tail = lp.read_text(encoding="utf-8", errors="replace").splitlines()[-lines:] if lp.exists() else []
            return self._send(200, {"lines": tail})
        if rest == "/api/appcenter/map":
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            return self._send(200, appcenter_map(state.get("wizard_base_domain", ""),
                                                q.get("port", [""])[0], q.get("path", [""])[0],
                                                q.get("url", [""])[0], q.get("mode", ["subdomain"])[0]))
        return self._send(404, {"error": "Not Found"})

    def do_POST(self):
        try:
            rest, read_only, ctx = self._ctx()
            if rest is None:
                return self._send(404, {"error": "Not Found"})
            ok, msg = self._require_admin(ctx, read_only)
            if not ok:
                return self._send(403, {"error": msg})
            body = self._json_body()
            state = gen.load_state(DATA)
            if rest == "/api/config":
                list_keys = ("routes", "tcp_routes", "redirects", "basic_auth_users", "domain_aliases", "trusted_ips", "tls_curves", "cors_origins", "middleware_profiles")
                for k, v in body.items():
                    if k in list_keys and not isinstance(v, list):
                        raise ValueError("字段 %s 必须是数组" % k)
                    state[k] = v
                return self._send(200, regenerate(state))
            if rest == "/api/routes":
                item = dict(body.get("route") or {})
                if not NAME_RE.fullmatch(str(item.get("name", ""))):
                    raise ValueError("非法路由名")
                label_names = docker_label_names(state)
                replace_id = str(body.get("replace_id") or "")
                replaced = [r for r in state["routes"] if r.get("id") == replace_id]
                if item["name"] in label_names or any(r.get("name") in label_names for r in replaced):
                    raise ValueError("路由 %s 由容器 Docker 标签直接管理（traefik.http.routers.*），本应用无法修改或停用；请在容器标签中修改后重启容器" % item["name"])
                item.setdefault("id", item["source"] + "-" + item["name"] if item.get("source") else "r-" + item["name"])
                item.setdefault("enabled", True)
                norm_mids = []
                for m in item.get("middlewares") or []:
                    mn = str(m).replace("@file", "")
                    if mn in ("secure-headers", "global-security", "xff2realip", "my-waf", "strip-xff") or mn in norm_mids:
                        continue
                    norm_mids.append(mn)
                item["middlewares"] = norm_mids
                item["no_default_headers"] = bool(item.get("no_default_headers"))
                state["routes"] = [r for r in state["routes"] if r.get("id") != item["id"] and r.get("name") != item["name"]]
                if replace_id:
                    state["routes"] = [r for r in state["routes"] if r.get("id") != replace_id]
                state["routes"].append(item)
                return self._send(200, regenerate(state))
            if rest == "/api/restart":
                res = regenerate(state)
                status, resp = unix_post(DOCKER_SOCK, "/containers/narratorz-traefik/restart")
                if status >= 400:
                    raise ValueError("重启 Traefik 容器失败: HTTP %s" % status)
                return self._send(200, dict(res, restarted=True))
            if rest == "/api/routes/toggle":
                rid = str(body.get("id", ""))
                label_names = docker_label_names(state)
                for r in state["routes"]:
                    if r.get("id") == rid:
                        if r.get("name") in label_names:
                            raise ValueError("路由 %s 由容器 Docker 标签直接管理，停用文件路由不会生效；请在容器标签中修改" % r.get("name"))
                        r["enabled"] = bool(body.get("enabled"))
                        return self._send(200, regenerate(state))
                raise ValueError("路由不存在: " + rid)
            if rest == "/api/routes/delete":
                rid = str(body.get("id", ""))
                found = [r for r in state["routes"] if r.get("id") == rid]
                if not found:
                    raise ValueError("路由不存在: " + rid)
                label_names = docker_label_names(state)
                if found[0].get("name") in label_names:
                    raise ValueError("路由 %s 由容器 Docker 标签直接管理，删除文件路由不会停用它；请修改容器标签" % found[0].get("name"))
                state["routes"] = [r for r in state["routes"] if r.get("id") != rid]
                return self._send(200, regenerate(state))
            if rest == "/api/middlewares":
                item = dict(body.get("profile") or {})
                if not NAME_RE.fullmatch(str(item.get("name", ""))) or item.get("type") not in ("headers", "stripPrefix", "fixHost", "redirectRegex"):
                    raise ValueError("非法中间件预设")
                pname = item["name"]
                state["middleware_profiles"] = [p for p in state["middleware_profiles"] if p.get("name") != pname]
                state["middleware_profiles"].append(item)
                return self._send(200, regenerate(state))
            if rest == "/api/middlewares/delete":
                pname = str(body.get("name", ""))
                state["middleware_profiles"] = [p for p in state["middleware_profiles"] if p.get("name") != pname]
                for r in state["routes"]:
                    r["middlewares"] = [m for m in (r.get("middlewares") or []) if m.replace("@file", "") != pname]
                return self._send(200, regenerate(state))
            if rest == "/api/certs":
                cf, kf = str(body.get("certFile", "")), str(body.get("keyFile", ""))
                cp, kp = str(body.get("certPem", "")), str(body.get("keyPem", ""))
                if not FILE_RE.fullmatch(cf) or not FILE_RE.fullmatch(kf) or cf == kf:
                    raise ValueError("非法证书文件名")
                if len(cp) > 200000 or len(kp) > 200000 or "-----BEGIN" not in cp or "PRIVATE KEY" not in kp:
                    raise ValueError("证书或私钥内容无效/过大")
                cdir = DATA / "certificates"
                cdir.mkdir(parents=True, exist_ok=True)
                cp_path, kp_path = (cdir / cf).resolve(), (cdir / kf).resolve()
                if not str(cp_path).startswith(str(cdir.resolve()) + os.sep) or not str(kp_path).startswith(str(cdir.resolve()) + os.sep):
                    raise ValueError("路径越界")
                cp_path.write_text(cp, encoding="utf-8")
                kp_path.write_text(kp, encoding="utf-8")
                os.chmod(cp_path, 0o600)
                os.chmod(kp_path, 0o600)
                try:
                    # Python 内置 _ssl（容器内自带 libssl），无需外部 openssl 二进制即可校验 PEM 与公私钥配对
                    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
                    ctx.load_cert_chain(str(cp_path), str(kp_path))
                except Exception:
                    cp_path.unlink(missing_ok=True)
                    kp_path.unlink(missing_ok=True)
                    raise ValueError("证书或私钥格式无效，或证书与私钥不匹配")
                state["wizard_tls_mode"] = "custom"
                state["wizard_cert_file"] = cf
                state["wizard_key_file"] = kf
                return self._send(200, regenerate(state))
            if rest == "/api/auth":
                user, pw = str(body.get("user", "")), str(body.get("pass", ""))
                if not NAME_RE.fullmatch(user) or not (6 <= len(pw) <= 128):
                    raise ValueError("账号或密码不合法（密码至少 6 位）")
                h = gen.hash_password(pw)
                if not h:
                    raise ValueError("密码哈希生成失败")
                users = [u for u in state.get("basic_auth_users", []) if u.get("user") != user]
                users.append({"user": user, "hash": h})
                state["basic_auth_users"] = users
                return self._send(200, dict(regenerate(state), hash=h))
            if rest == "/api/reference/import":
                content = str(body.get("content", ""))
                if not content or len(content) > 512 * 1024:
                    raise ValueError("导入内容为空或过大")
                preview = importer.convert(content)
                if body.get("apply"):
                    existing = {r["name"] for r in state["routes"]}
                    for r in preview["routes"]:
                        if r["name"] not in existing:
                            state["routes"].append(r)
                            existing.add(r["name"])
                    for r in preview["tcp_routes"]:
                        if r["name"] not in existing:
                            state["routes"].append(r)
                            existing.add(r["name"])
                    state["redirects"] += preview["redirects"]
                    for u in preview["basic_auth_users"]:
                        if not any(x["user"] == u["user"] for x in state["basic_auth_users"]):
                            state["basic_auth_users"].append(u)
                    # 只自动合并纯原生中间件开关；插件类开关（waf/xff_fix）不随导入自动开启，避免外网插件下载失败拖垮全局链
                    safe_flags = {k: v for k, v in (preview.get("flags") or {}).items() if k in ("cors_enabled", "cors_origins")}
                    state.update(safe_flags)
                    return self._send(200, dict(regenerate(state), preview=preview))
                return self._send(200, {"preview": preview})
            if rest == "/api/dynamic":
                return self._send(200, save_dynamic_file(str(body.get("file", "")), body.get("content", "")))
            if rest == "/api/reload":
                return self._send(200, regenerate(state))
            return self._send(404, {"error": "Not Found"})
        except ValueError as e:
            return self._send(400, {"error": str(e)})
        except subprocess.CalledProcessError:
            return self._send(400, {"error": "openssl 校验失败"})
        except Exception as e:
            try:
                return self._send(500, {"error": str(e)})
            except (BrokenPipeError, ConnectionResetError):
                return None


class UnixHTTPServer(ThreadingHTTPServer):
    address_family = socket.AF_UNIX
    allow_reuse_address = True


def main():
    threading.Thread(target=_plugin_guard_loop, daemon=True).start()
    DATA.mkdir(parents=True, exist_ok=True)
    if SOCKET_PATH.exists():
        SOCKET_PATH.unlink()
    srv = UnixHTTPServer(str(SOCKET_PATH), Handler)
    os.chmod(SOCKET_PATH, 0o666)
    try:
        srv.serve_forever()
    finally:
        srv.server_close()
        SOCKET_PATH.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
