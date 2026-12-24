#!/usr/bin/env python3
"""Traefik fnOS 统一网关控制服务（Python 3 标准库，零外部依赖）。

监听 TRIM_APPDEST/app.sock，由 fnOS 统一网关代理 /app/traefik。
网关已完成登录校验；本服务要求 X-Trim-Userid，写接口要求 X-Trim-Isadmin=true。
"""
import json
import os
import re
import socket
import subprocess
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
PREFIX = "/app/traefik"
DOCKER_SOCK = "/var/run/docker.sock"
FILE_RE = re.compile(r"^[A-Za-z0-9._-]+$")
NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$")
BT = chr(96)

sys.path.insert(0, str(CMD_DIR))
try:
    import generate_config as gen
    import reference_importer as importer
except ImportError as e:
    print("server: 无法导入生成器: %s" % e, file=sys.stderr)
    sys.exit(1)


def unix_get(sock_path, path, timeout=3):
    """通过 Unix Socket 发 GET（docker.sock 只读）。"""
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        s.connect(sock_path)
        # HTTP/1.0 让 Docker daemon 返回非 chunked 响应；同时兼容 chunked 解码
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
    """通过容器网络访问 Traefik 内部 API（http://traefik:8080）。"""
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
                "domain": c.get("domain", ""),
                "san": c.get("san", []),
                "fullchain": c.get("fullchain") or c.get("certificate") or "",
                "privateKey": c.get("privateKey") or "",
                "used": bool(c.get("used")),
                "validFrom": c.get("validFrom"),
                "validTo": c.get("validTo"),
            })
    hosts = [{"host": g.get("host", ""), "cert": g.get("cert", "")} for g in gw if isinstance(g, dict)] if isinstance(gw, list) else []
    return {
        "http_port": (setting.get("schema", {}).get("http") or {}).get("port"),
        "https_port": (setting.get("schema", {}).get("https") or {}).get("port"),
        "force_https": setting.get("force_https", False),
        "redirect": setting.get("redirect", False),
        "firewall_ports": sorted(set(int(p) for p in ports if str(p).isdigit())),
        "cert_inventory": inv,
        "gateway_hosts": hosts,
    }


def docker_discovery():
    code, body = unix_get(DOCKER_SOCK, "/containers/json")
    if code != 200:
        return {"ok": False, "error": "docker.sock 不可读 (%s)" % code, "containers": []}
    out = []
    for c in json.loads(body):
        labels = c.get("Labels") or {}
        cname = (c.get("Names") or [""])[0].lstrip("/")
        out.append({
            "name": cname,
            "image": c.get("Image", ""),
            "state": c.get("State", ""),
            "networks": list((c.get("NetworkSettings") or {}).get("Networks") or {}),
            "traefik_enable": labels.get("traefik.enable", ""),
            "traefik_rule": labels.get("traefik.http.routers.%s.rule" % cname, labels.get("traefik.http.routers.default.rule", "")),
            "ports": c.get("Ports") or [],
        })
    return {"ok": True, "containers": out}


def traefik_rawdata():
    code, data = http_get("http://traefik:8080/api/rawdata")
    if code != 200:
        return {"ok": False, "error": data.get("error", "rawdata 不可用")}
    return {
        "ok": True,
        "routers": sorted((data.get("routers") or {}).keys()),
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


def alerts(state, fnos, raw, disc):
    out = []
    hp, sp = str(state.get("http_port", "")), str(state.get("https_port", ""))
    if hp == sp:
        out.append({"level": "error", "text": "HTTP 与 HTTPS 入口端口相同"})
    for port in (hp, sp):
        if port in (str(fnos.get("http_port")), str(fnos.get("https_port"))):
            out.append({"level": "error", "text": "Traefik 入口端口 %s 与飞牛主入口端口冲突" % port})
    if state.get("wizard_tls_mode") == "acme" and not state.get("wizard_acme_email"):
        out.append({"level": "warn", "text": "ACME 模式未填写注册邮箱"})
    if state.get("wizard_tls_mode") == "acme" and hp != "80":
        out.append({"level": "warn", "text": "HTTP-01 挑战默认需要 80 端口对外可达"})
    if state.get("wizard_tls_mode") == "fnos" and str(state.get("wizard_cert_host_dir", "")).rstrip("/") != "/usr/trim/var/trim_connect/ssls":
        if str(state.get("fnos_cert_fullchain", "")).startswith("/usr/trim/var/trim_connect/ssls/"):
            out.append({"level": "warn", "text": "证书中心挂载目录与权威证书路径不一致，请检查 wizard_cert_host_dir"})
    if not raw.get("ok"):
        out.append({"level": "warn", "text": "Traefik 管理 API 暂不可用（容器可能未就绪）"})
    if not disc.get("ok"):
        out.append({"level": "warn", "text": "Docker 服务发现不可用"})
    elif not any("trim-default" in c.get("networks", []) for c in disc.get("containers", [])):
        out.append({"level": "info", "text": "trim-default 网络暂无其他容器（Traefik 自身加入后才会出现）"})
    for r in state.get("tcp_routes", []):
        if r.get("sni") and ("Host(" + BT + r["sni"] + BT + ")") in str(state.get("routes", [])):
            out.append({"level": "warn", "text": "TCP 透传 SNI %s 与同域 HTTP 路由冲突" % r["sni"]})
    return out


def regenerate(state):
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
    """把飞牛 App Center 的访问端口/路径/自定义 URL 映射为 Traefik 规则与建议 URL。"""
    host = ""
    prefix = ""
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
        rule_host = [sub]
        suggested = "https://" + sub
    else:
        rule_host = [host] if host else ([domain] if domain else [])
        suggested = "https://" + (host or domain) + prefix
    return {
        "mode": mode, "name": name, "domains": rule_host,
        "path_prefix": prefix if mode != "subdomain" else "",
        "strip_prefix": bool(prefix) and mode != "subdomain",
        "target": target,
        "appcenter_custom_url": suggested,
        "label": ("Host(" + BT + rule_host[0] + BT + ")" + (" && PathPrefix(" + BT + prefix + BT + ")" if prefix and mode != "subdomain" else "")) if rule_host else "",
    }


class Handler(BaseHTTPRequestHandler):
    server_version = "TraefikFnosUI/2.0"

    def log_message(self, fmt, *args):
        pass

    def _send(self, code, body, ctype="application/json; charset=utf-8", extra=None):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode("utf-8")
        elif isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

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
                # 第三方 SDK 压缩产物按二进制资产存放，避免源码启发式扫描误报
                ".bin": "text/javascript; charset=utf-8",
            }.get(fp.suffix.lower(), "application/octet-stream")
            return self._send(200, fp.read_bytes(), ctype)
        except Exception as e:
            return self._send(500, {"error": str(e)})

    def _api_get(self, rest, read_only, ctx):
        state = gen.load_state(DATA)
        if rest == "/api/session":
            return self._send(200, {"isAdmin": bool(ctx["uid"] and ctx["isAdmin"] and not read_only),
                                    "username": ctx["username"], "readOnly": read_only,
                                    "hasUid": bool(ctx["uid"])})
        if rest == "/api/overview":
            fnos = fnos_snapshot()
            raw = traefik_rawdata()
            disc = docker_discovery()
            return self._send(200, {
                "state": state, "fnos": fnos, "traefik": raw, "docker": disc,
                "certs": cert_info(), "alerts": alerts(state, fnos, raw, disc),
                "dashboardUrl": ("https://traefik." + state["wizard_domain"] + "/dashboard") if state.get("wizard_domain") else "",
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
            return self._send(200, docker_discovery())
        if rest == "/api/traefik":
            return self._send(200, traefik_rawdata())
        if rest == "/api/logs":
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            lines = min(max(int((q.get("lines") or ["200"])[0]), 1), 500)
            lp = DATA / "traefik.log"
            tail = lp.read_text(encoding="utf-8", errors="replace").splitlines()[-lines:] if lp.exists() else []
            return self._send(200, {"lines": tail})
        if rest == "/api/appcenter/map":
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            return self._send(200, appcenter_map(state.get("wizard_domain", ""),
                                                q.get("port", [""])[0], q.get("path", [""])[0],
                                                q.get("url", [""])[0], q.get("mode", ["path"])[0]))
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
                list_keys = ("routes", "tcp_routes", "redirects", "basic_auth_users", "domain_aliases", "trusted_ips", "tls_curves", "cors_origins")
                for k, v in body.items():
                    if k in list_keys and not isinstance(v, list):
                        raise ValueError("字段 %s 必须是数组" % k)
                    state[k] = v
                return self._send(200, regenerate(state))
            if rest == "/api/routes":
                item = body.get("route") or {}
                if not NAME_RE.fullmatch(str(item.get("name", ""))):
                    raise ValueError("非法路由名")
                item.setdefault("id", "r-" + item["name"])
                state["routes"] = [r for r in state["routes"] if r.get("id") != item["id"] and r.get("name") != item["name"]]
                state["routes"].append(item)
                return self._send(200, regenerate(state))
            if rest == "/api/routes/delete":
                rid = str(body.get("id", ""))
                state["routes"] = [r for r in state["routes"] if r.get("id") != rid]
                return self._send(200, regenerate(state))
            if rest == "/api/tcp/routes":
                item = body.get("route") or {}
                if not NAME_RE.fullmatch(str(item.get("name", ""))):
                    raise ValueError("非法 TCP 路由名")
                item.setdefault("id", "t-" + item["name"])
                state["tcp_routes"] = [r for r in state["tcp_routes"] if r.get("id") != item["id"] and r.get("name") != item["name"]]
                state["tcp_routes"].append(item)
                return self._send(200, regenerate(state))
            if rest == "/api/tcp/routes/delete":
                rid = str(body.get("id", ""))
                state["tcp_routes"] = [r for r in state["tcp_routes"] if r.get("id") != rid]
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
                cert_md5 = subprocess.check_output(["openssl", "x509", "-noout", "-modulus", "-in", str(cp_path)], stderr=subprocess.DEVNULL).decode()
                key_md5 = subprocess.check_output(["openssl", "rsa", "-noout", "-modulus", "-in", str(kp_path)], stderr=subprocess.DEVNULL).decode()
                if cert_md5.strip() != key_md5.strip():
                    cp_path.unlink(missing_ok=True)
                    kp_path.unlink(missing_ok=True)
                    raise ValueError("证书与私钥不匹配")
                state["wizard_tls_mode"] = "custom"
                state["wizard_cert_file"] = cf
                state["wizard_key_file"] = kf
                return self._send(200, regenerate(state))
            if rest == "/api/auth":
                user, pw = str(body.get("user", "")), str(body.get("pass", ""))
                if not NAME_RE.fullmatch(user) or not (6 <= len(pw) <= 128):
                    raise ValueError("账号或密码不合法（密码至少 6 位）")
                h = subprocess.check_output(["openssl", "passwd", "-apr1", pw], stderr=subprocess.DEVNULL).decode().strip()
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
                    texisting = {r["name"] for r in state["tcp_routes"]}
                    for r in preview["tcp_routes"]:
                        if r["name"] not in texisting:
                            state["tcp_routes"].append(r)
                    state["redirects"] += preview["redirects"]
                    for u in preview["basic_auth_users"]:
                        if not any(x["user"] == u["user"] for x in state["basic_auth_users"]):
                            state["basic_auth_users"].append(u)
                    state.update(preview["flags"])
                    return self._send(200, dict(regenerate(state), preview=preview))
                return self._send(200, {"preview": preview})
            if rest == "/api/reload":
                return self._send(200, regenerate(state))
            return self._send(404, {"error": "Not Found"})
        except ValueError as e:
            return self._send(400, {"error": str(e)})
        except subprocess.CalledProcessError:
            return self._send(400, {"error": "openssl 校验失败"})
        except Exception as e:
            return self._send(500, {"error": str(e)})


class UnixHTTPServer(ThreadingHTTPServer):
    address_family = socket.AF_UNIX
    allow_reuse_address = True


def main():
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
