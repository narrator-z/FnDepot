#!/usr/bin/env python3
"""Agents Anywhere 飞牛统一网关控制台服务（仅 Python 标准库）。

监听应用目录下的 Unix Socket（app.sock），由飞牛统一网关代理到 /app/agents-anywhere。
飞牛网关已完成 NAS 登录校验并注入可信 Header：
  X-Trim-Userid / X-Trim-Isadmin / X-Trim-Username
本服务提供：管理台静态页面、状态 API、日志查看、重启/停止动作与自签根证书下载。
"""
from __future__ import annotations

import json
import os
import signal
import socket
import socketserver
import subprocess
import sys
import threading
import time
import urllib.request
from collections import deque
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
APP_NAME = "agents-anywhere"
PREFIX = "/app/" + APP_NAME
UI_DIR = ROOT / "ui"

LOG_SERVICES = {
    "supervisor": "supervisor.log",
    "postgres": "postgres.log",
    "gateway": "gateway.log",
    "router": "router.log",
    "control": "control.log",
    "web": "web.log",
    "proxy": "proxy.log",
    "connector": "connector.log",
}
COMPONENT_LABELS = {
    "supervisor": "进程监督器",
    "gateway": "管理台网关",
    "postgres": "PostgreSQL 17",
    "router": "MeshCall 路由",
    "control": "控制面 API",
    "web": "Web 工作台",
    "proxy": "反向代理（Node）",
    "connector": "本机 Connector",
}
MIME = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".png": "image/png",
    ".svg": "image/svg+xml",
    ".ico": "image/x-icon",
    ".crt": "application/x-x509-ca-cert",
}


def env_dir(name: str, default: Path) -> Path:
    raw = os.environ.get(name, "").strip()
    return Path(raw) if raw else default


ETC = env_dir("TRIM_PKGETC", ROOT / "etc")
VAR = env_dir("TRIM_PKGVAR", ROOT / "var")
APPDEST = env_dir("TRIM_APPDEST", ROOT)
LOG_DIR = VAR / "logs"


def load_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def runtime_info() -> dict:
    return load_json(ETC / "runtime.json", {}) or {}


def tcp_ok(port: int, timeout: float = 1.0) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", int(port)), timeout=timeout):
            return True
    except Exception:
        return False


def http_ok(port: int, path: str = "/readyz", timeout: float = 1.5) -> bool:
    try:
        with urllib.request.urlopen("http://127.0.0.1:%d%s" % (int(port), path), timeout=timeout) as resp:
            return 200 <= resp.status < 400
    except Exception:
        return False


def pid_alive(pid: int) -> bool:
    try:
        if pid <= 1:
            return False
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def read_pid(path: Path) -> int:
    try:
        return int(path.read_text(encoding="utf-8").strip())
    except Exception:
        return 0


def collect_status() -> dict:
    rt = runtime_info()
    sup_state = load_json(VAR / "run" / "supervisor.json", {}) or {}
    sup_pid = read_pid(VAR / "run" / "supervisor.pid")
    sup_alive = pid_alive(sup_pid)
    children = sup_state.get("children") or {}
    control_ok = http_ok(rt.get("control_port", 28787), "/readyz")
    probes = {
        "gateway": True,
        "supervisor": sup_alive,
        "postgres": (VAR / "pgdata" / "PG_VERSION").is_file() and bool(sup_alive),
        "router": tcp_ok(rt.get("router_port", 28765)),
        "control": control_ok,
        "web": tcp_ok(rt.get("web_port", 23000)),
        "proxy": tcp_ok(rt.get("port", 18443)),
    }
    components = []
    order = ["supervisor", "gateway", "postgres", "router", "control", "web", "proxy", "connector"]
    for name in order:
        if name == "connector" and not rt.get("connector_enabled"):
            continue
        info = children.get(name) or {}
        alive = bool(probes.get(name))
        if name in ("postgres", "supervisor") and not sup_alive:
            alive = False
        if name == "connector":
            alive = pid_alive(int(info.get("pid") or 0))
        state = "running" if alive else "stopped"
        if not alive and info.get("state") in ("failed",) or str(info.get("state", "")).startswith("exited"):
            state = "failed"
        components.append(
            {
                "name": name,
                "label": COMPONENT_LABELS.get(name, name),
                "state": state,
                "pid": info.get("pid") or 0,
                "restarts": info.get("restarts") or 0,
            }
        )
    warnings = list(rt.get("warnings") or [])
    if sup_alive and not control_ok:
        warnings.append("控制面尚未就绪（可能正在启动或初始化数据库，请查看 control / supervisor 日志）")
    return {
        "app": APP_NAME,
        "version": "1.0.0",
        "running": bool(sup_alive and control_ok),
        "supervisor_alive": sup_alive,
        "public_url": rt.get("public_url", ""),
        "canonical_origin": rt.get("canonical_origin", ""),
        "sync_peers": rt.get("sync_peers", []),
        "origin_patterns": rt.get("origin_patterns", []),
        "setup_token": rt.get("setup_token", ""),
        "tls_mode": rt.get("tls_mode", "selfsigned"),
        "prefix": rt.get("prefix", PREFIX),
        "ca_url": (rt.get("prefix", PREFIX) + "/api/ca.crt") if rt.get("tls_mode") == "selfsigned" else "",
        "warnings": warnings,
        "components": components,
        "connector_enabled": bool(rt.get("connector_enabled")),
        "api_url": (rt.get("public_url", "").rstrip("/") + "/api/control") if rt.get("public_url") else "",
    }


def find_cmd_main() -> Path | None:
    candidates = [
        Path("/var/apps") / APP_NAME / "cmd" / "main",
        ROOT.parent / "cmd" / "main",
        ROOT / "cmd" / "main",
    ]
    for c in candidates:
        if c.is_file():
            return c
    return None


def spawn_action(action: str) -> None:
    main = find_cmd_main()
    if not main:
        return
    logfile = LOG_DIR / "supervisor.log"
    try:
        with open(logfile, "ab") as fh:
            subprocess.Popen(
                ["/bin/bash", str(main), action],
                stdin=subprocess.DEVNULL,
                stdout=fh,
                stderr=subprocess.STDOUT,
                start_new_session=True,
                close_fds=True,
            )
    except Exception:
        pass


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "AgentsAnywhereConsole/1.0"

    def log_message(self, fmt, *args):  # noqa: A003
        # Unix Socket 下 client_address 为空字符串，不能用 address_string()（会抛 IndexError）
        sys.stdout.write("[%s] - %s\n" % (time.strftime("%H:%M:%S"), fmt % args))
        sys.stdout.flush()

    def _path(self) -> str:
        path = urlparse(self.path).path
        if path == PREFIX:
            return "/"
        if path.startswith(PREFIX + "/"):
            return path[len(PREFIX):] or "/"
        return path

    def _user(self) -> tuple[str, bool, str]:
        return (
            str(self.headers.get("X-Trim-Userid") or "").strip(),
            str(self.headers.get("X-Trim-Isadmin") or "").strip().lower() in ("true", "1"),
            str(self.headers.get("X-Trim-Username") or "").strip(),
        )

    def _send(self, status: int, body: bytes, ctype: str, extra: dict | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(body)
        except BrokenPipeError:
            pass

    def _json(self, status: int, obj) -> None:
        self._send(status, json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

    def _text(self, status: int, text: str) -> None:
        self._send(status, text.encode("utf-8"), "text/plain; charset=utf-8")

    def _require_auth(self) -> bool:
        uid, _admin, _name = self._user()
        if not uid:
            self._json(403, {"error": "forbidden", "message": "请通过飞牛应用入口访问管理台"})
            return False
        return True

    def _require_admin(self) -> bool:
        if not self._require_auth():
            return False
        _uid, admin, _name = self._user()
        if not admin:
            self._json(403, {"error": "forbidden", "message": "仅管理员可执行该操作"})
            return False
        return True

    def do_GET(self):  # noqa: N802
        path = self._path()
        if path == "/api/status":
            if not self._require_auth():
                return
            self._json(200, collect_status())
            return
        if path == "/api/logs":
            if not self._require_auth():
                return
            query = parse_qs(urlparse(self.path).query)
            name = (query.get("name") or ["control"])[0]
            try:
                lines = max(10, min(500, int((query.get("lines") or ["200"])[0])))
            except ValueError:
                lines = 200
            fname = LOG_SERVICES.get(name)
            if not fname:
                self._json(400, {"error": "bad_request", "message": "未知日志名称"})
                return
            logfile = LOG_DIR / fname
            text = ""
            if logfile.is_file():
                try:
                    with open(logfile, "r", encoding="utf-8", errors="replace") as fh:
                        text = "".join(deque(fh, maxlen=lines))
                except OSError as exc:
                    text = "读取日志失败: %s" % exc
            else:
                text = "(暂无日志: %s)" % fname
            self._json(200, {"name": name, "text": text})
            return
        if path == "/api/ca.crt":
            if not self._require_auth():
                return
            rt = runtime_info()
            ca = Path(rt.get("ca_cert") or "")
            if rt.get("tls_mode") == "selfsigned" and ca.is_file():
                self._send(200, ca.read_bytes(), "application/x-x509-ca-cert", {"Content-Disposition": 'attachment; filename="agents-anywhere-ca.crt"'})
            else:
                self._json(404, {"error": "not_found", "message": "当前未使用自签证书"})
            return
        # 静态文件
        if path == "/":
            path = "/index.html"
        rel = unquote(path).lstrip("/")
        target = (UI_DIR / rel).resolve()
        ui_root = UI_DIR.resolve()
        if target != ui_root and ui_root not in target.parents:
            self._text(403, "Forbidden")
            return
        if not target.is_file():
            self._text(404, "Not Found")
            return
        ctype = MIME.get(target.suffix.lower(), "application/octet-stream")
        try:
            self._send(200, target.read_bytes(), ctype)
        except OSError:
            self._text(500, "Read error")

    def do_POST(self):  # noqa: N802
        path = self._path()
        if path in ("/api/restart", "/api/stop"):
            if not self._require_admin():
                return
            action = "restart" if path == "/api/restart" else "stop"
            if find_cmd_main() is None:
                self._json(500, {"error": "internal", "message": "未找到 cmd/main"})
                return
            self._json(202, {"ok": True, "action": action, "message": "操作已受理"})
            timer = threading.Timer(0.6, spawn_action, args=(action,))
            timer.daemon = True
            timer.start()
            return
        self._json(404, {"error": "not_found", "message": "未知接口"})


class ThreadingUnixHTTPServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True
    allow_reuse_address = True


def bind_sockets() -> list[tuple[str, ThreadingUnixHTTPServer]]:
    rt = runtime_info()
    sockets = list(rt.get("sockets") or [])
    if not sockets:
        sockets = [str(APPDEST / "app.sock")]
    servers: list[tuple[str, ThreadingUnixHTTPServer]] = []
    for sock_path in sockets:
        p = Path(sock_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        try:
            if p.exists():
                p.unlink()
        except OSError:
            pass
        try:
            srv = ThreadingUnixHTTPServer(str(p), Handler)
            servers.append((str(p), srv))
            print("[gateway] listening on unix:%s" % p, flush=True)
        except OSError as exc:
            print("[gateway] WARN cannot bind %s: %s" % (p, exc), flush=True)
    return servers


def main() -> int:
    os.umask(0o077)
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    servers = bind_sockets()
    if not servers:
        print("[gateway] ERROR: no unix socket could be bound", flush=True)
        return 1
    def _stop(_signum, _frame):
        for _path, srv in servers:
            threading.Thread(target=srv.shutdown, daemon=True).start()
    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    for _path, srv in servers[1:]:
        threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        servers[0][1].serve_forever()
    finally:
        for path, srv in servers:
            try:
                srv.server_close()
                os.unlink(path)
            except OSError:
                pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
