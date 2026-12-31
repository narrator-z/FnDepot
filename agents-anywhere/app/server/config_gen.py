#!/usr/bin/env python3
"""Agents Anywhere fnOS 配置生成器（仅 Python 标准库）。

职责：
  1. 把飞牛向导字段（wizard_* 环境变量）合并进 etc/state.json；
  2. 首次生成并持久化本实例密钥（etc/secrets.json，0600）；
  3. 生成各组件环境变量（etc/env.json）、反向代理配置（etc/proxy.json）与运行信息（etc/runtime.json）。

子命令：
  init        安装回调：合并向导字段 + 生成配置
  update      配置回调：合并向导字段 + 生成配置
  regenerate  启动时：仅按已有 state/secrets 重新生成配置（自动推导当前 IP）
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import secrets
import socket
import sys
from pathlib import Path
from urllib.parse import quote, urlparse

APP_NAME = "agents-anywhere"
PREFIX = "/app/agents-anywhere"
DEFAULT_PORT = 18443
WEB_PORT = int(os.environ.get("AA_WEB_PORT") or 23000)
CONTROL_PORT = int(os.environ.get("AA_CONTROL_PORT") or 28787)
ROUTER_PORT = int(os.environ.get("AA_ROUTER_PORT") or 28765)
PG_PORT = int(os.environ.get("AA_PG_PORT") or 25432)
DEFAULT_REDIS = "redis://127.0.0.1:6379/3"

WIZARD_KEYS = (
    "wizard_port",
    "wizard_public_url",
    "wizard_extra_origins",
    "wizard_allowed_origins",
    "wizard_tls_mode",
    "wizard_cert_file",
    "wizard_key_file",
    "wizard_setup_token",
    "wizard_connector_enable",
    "wizard_redis_url",
)

APP_ROOT = Path(__file__).resolve().parent.parent


def is_true(value) -> bool:
    return str(value or "").strip().lower() in ("1", "true", "yes", "on")


def paths() -> dict:
    def env_dir(name: str, default: Path) -> Path:
        raw = os.environ.get(name, "").strip()
        return Path(raw) if raw else default

    appdest = env_dir("TRIM_APPDEST", APP_ROOT)
    etc = env_dir("TRIM_PKGETC", APP_ROOT / "etc")
    var = env_dir("TRIM_PKGVAR", APP_ROOT / "var")
    tmp = env_dir("TRIM_PKGTMP", APP_ROOT / "tmp")
    home = env_dir("TRIM_PKGHOME", APP_ROOT / "home")
    return {
        "app_root": APP_ROOT,
        "appdest": appdest,
        "etc": etc,
        "var": var,
        "tmp": tmp,
        "home": home,
    }


def load_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def save_json(path: Path, data, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.chmod(tmp, mode)
    os.replace(tmp, path)


def merge_wizard(state: dict) -> dict:
    for key in WIZARD_KEYS:
        if key in os.environ:
            state[key] = str(os.environ.get(key) or "").strip()
    return state


def ensure_secrets(secrets_path: Path) -> dict:
    data = load_json(secrets_path, {})
    if not isinstance(data, dict):
        data = {}
    if not data.get("postgres_password"):
        data["postgres_password"] = secrets.token_urlsafe(24)
    if not data.get("control_secret") or len(str(data["control_secret"])) < 32:
        data["control_secret"] = secrets.token_hex(32)
    if not data.get("router_password"):
        data["router_password"] = secrets.token_urlsafe(24)
    router_pw = str(data["router_password"])
    salt = hashlib.sha256(("aa-router:" + router_pw).encode()).digest()[:16]
    dk = hashlib.pbkdf2_hmac("sha256", router_pw.encode(), salt, 600000)
    data["meshcall_router_auth"] = json.dumps(
        {
            "users": [
                {
                    "username": "control",
                    "password_hash": "pbkdf2-sha256$600000$" + salt.hex() + "$" + dk.hex(),
                    "roles": ["client", "server"],
                    "register": ["*"],
                    "call": ["*"],
                }
            ]
        },
        separators=(",", ":"),
    )
    if not data.get("setup_token"):
        data["setup_token"] = secrets.token_urlsafe(24)
    save_json(secrets_path, data, 0o600)
    return data


def detect_ip() -> str:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("10.255.255.255", 1))
            ip = s.getsockname()[0]
            if ip and not ip.startswith("127."):
                return ip
        finally:
            s.close()
    except Exception:
        pass
    try:
        ip = socket.gethostbyname(socket.gethostname())
        if ip and not ip.startswith("127."):
            return ip
    except Exception:
        pass
    return "127.0.0.1"


def normalize_public_url(state: dict, port: int, tls_mode: str) -> tuple[str, list[str]]:
    warnings: list[str] = []
    scheme = "http" if tls_mode == "http" else "https"
    raw = str(state.get("wizard_public_url") or "").strip().rstrip("/")
    if raw:
        if "://" not in raw:
            raw = scheme + "://" + raw
        parsed = urlparse(raw)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            warnings.append("对外访问地址格式无效，已回退为自动推导的局域网地址")
            raw = ""
        elif parsed.path not in ("", "/") or parsed.query or parsed.fragment:
            warnings.append("对外访问地址不应包含路径/查询参数，已仅保留 scheme://host[:port]")
            raw = parsed.scheme + "://" + parsed.netloc
    if not raw:
        host = detect_ip()
        default_port = 443 if scheme == "https" else 80
        raw = scheme + "://" + host + ("" if port == default_port else ":" + str(port))
    return raw, warnings


def normalize_origin(url: str, scheme: str) -> str:
    raw = str(url or "").strip().rstrip("/")
    if "://" not in raw:
        raw = scheme + "://" + raw
    parsed = urlparse(raw)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return ""
    host = parsed.hostname
    if ":" in host:
        host = "[" + host + "]"
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    default = 443 if parsed.scheme == "https" else 80
    return parsed.scheme + "://" + host + ("" if port == default else ":" + str(port))


def parse_origin_list(raw: str, scheme: str, warnings: list[str], label: str) -> list[str]:
    out: list[str] = []
    for part in str(raw or "").replace("\n", ",").replace(" ", ",").split(","):
        part = part.strip()
        if not part:
            continue
        o = normalize_origin(part, scheme)
        if not o:
            warnings.append("%s %r 不合法，已忽略" % (label, part))
        elif o not in out:
            out.append(o)
    return out


def build_sync_peers(canonical: str, state: dict, scheme: str, warnings: list[str]) -> list[str]:
    """已知同步对端入口（可选）；动态域名/端口由前端 pull-from-canonical 自动覆盖，无需枚举。"""
    peers = [canonical] if canonical else []
    for o in parse_origin_list(state.get("wizard_extra_origins", ""), scheme, warnings, "额外同步入口"):
        if o not in peers:
            peers.append(o)
    return peers


def build_origin_patterns(state: dict, warnings: list[str]) -> list[str]:
    """动态跨域允许模式，如 https://*.example.com:*；为空表示信任到达本代理端口的任意来源。"""
    patterns: list[str] = []
    for part in str(state.get("wizard_allowed_origins") or "").replace("\n", ",").replace(" ", ",").split(","):
        part = part.strip().rstrip("/")
        if not part:
            continue
        if part.startswith("http://") or part.startswith("https://"):
            patterns.append(part)
        else:
            warnings.append("允许来源 %r 需以 http:// 或 https:// 开头，已忽略" % part)
    return patterns


def resolve_tls(state: dict, warnings: list[str]) -> tuple[str, str, str]:
    mode = str(state.get("wizard_tls_mode") or "selfsigned").strip().lower()
    if mode not in ("selfsigned", "custom", "http"):
        warnings.append("未知 TLS 模式 %r，已回退为自签证书" % mode)
        mode = "selfsigned"
    cert = str(state.get("wizard_cert_file") or "").strip()
    key = str(state.get("wizard_key_file") or "").strip()
    if mode == "custom":
        ok = bool(cert and key and os.path.isfile(cert) and os.path.isfile(key) and os.access(cert, os.R_OK) and os.access(key, os.R_OK))
        if not ok:
            warnings.append("自有证书/私钥不可读或不存在，已回退为自签证书")
            mode = "selfsigned"
    return mode, cert, key


def generate(mode: str) -> dict:
    p = paths()
    for key in ("etc", "var", "tmp", "home"):
        p[key].mkdir(parents=True, exist_ok=True)
    (p["var"] / "logs").mkdir(parents=True, exist_ok=True)
    (p["var"] / "run").mkdir(parents=True, exist_ok=True)
    (p["var"] / "pgsock").mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(p["var"] / "pgsock", 0o700)
    except OSError:
        pass

    state_path = p["etc"] / "state.json"
    secrets_path = p["etc"] / "secrets.json"
    state = load_json(state_path, {})
    if not isinstance(state, dict):
        state = {}
    if mode in ("init", "update"):
        state = merge_wizard(state)
    save_json(state_path, state, 0o600)
    secrets = ensure_secrets(secrets_path)

    warnings: list[str] = []
    port_raw = str(state.get("wizard_port") or os.environ.get("TRIM_SERVICE_PORT") or DEFAULT_PORT).strip()
    try:
        port = int(port_raw)
        if not (2 <= port <= 65535):
            raise ValueError
    except ValueError:
        warnings.append("端口 %r 不合法，已回退为 %d" % (port_raw, DEFAULT_PORT))
        port = DEFAULT_PORT

    tls_mode, custom_cert, custom_key = resolve_tls(state, warnings)
    public_url, url_warnings = normalize_public_url(state, port, tls_mode)
    warnings += url_warnings
    scheme = "http" if tls_mode == "http" else "https"
    canonical_origin = normalize_origin(public_url, scheme)
    sync_peers = build_sync_peers(canonical_origin, state, scheme, warnings)
    origin_patterns = build_origin_patterns(state, warnings)
    connector_enabled = is_true(state.get("wizard_connector_enable"))
    redis_url = str(state.get("wizard_redis_url") or DEFAULT_REDIS).strip() or DEFAULT_REDIS
    if not redis_url.startswith(("redis://", "rediss://")):
        warnings.append("Redis 连接串无效，已回退为 " + DEFAULT_REDIS)
        redis_url = DEFAULT_REDIS

    ws_scheme = "wss" if public_url.startswith("https://") else "ws"
    parsed_public = urlparse(public_url)
    ws_public = ws_scheme + "://" + parsed_public.netloc + "/mesh"
    setup_token = str(state.get("wizard_setup_token") or "").strip() or str(secrets["setup_token"])

    appdest = p["appdest"]
    sockets = [str(appdest / "app.sock")]
    for extra in (appdest / "target", Path("/var/apps") / APP_NAME / "target"):
        try:
            if extra.is_dir() and extra.resolve() != appdest.resolve():
                candidate = str(extra / "app.sock")
                if candidate not in sockets:
                    sockets.append(candidate)
        except OSError:
            pass

    tls_dir = p["var"] / "tls"
    if tls_mode == "selfsigned":
        cert_file = str(tls_dir / "server.crt")
        key_file = str(tls_dir / "server.key")
        ca_cert = str(tls_dir / "ca.crt")
    elif tls_mode == "custom":
        cert_file, key_file, ca_cert = custom_cert, custom_key, ""
    else:
        cert_file, key_file, ca_cert = "", "", ""

    runtime = {
        "app_name": APP_NAME,
        "prefix": PREFIX,
        "port": port,
        "canonical_origin": canonical_origin,
        "sync_peers": sync_peers,
        "origin_patterns": origin_patterns,
        "public_url": public_url,
        "tls_mode": tls_mode,
        "tls_cert_file": cert_file,
        "tls_key_file": key_file,
        "ca_cert": ca_cert,
        "web_port": WEB_PORT,
        "control_port": CONTROL_PORT,
        "router_port": ROUTER_PORT,
        "pg_port": PG_PORT,
        "connector_enabled": connector_enabled,
        "etc_dir": str(p["etc"]),
        "var_dir": str(p["var"]),
        "tmp_dir": str(p["tmp"]),
        "home_dir": str(p["home"]),
        "app_root": str(p["app_root"]),
        "appdest": str(appdest),
        "sockets": sockets,
        "setup_token": setup_token,
        "warnings": warnings,
    }

    proxy_config = {
        "port": port,
        "canonicalOrigin": canonical_origin,
        "peerOrigins": sync_peers,
        "originPatterns": origin_patterns,
        "tlsMode": tls_mode,
        "certFile": cert_file,
        "keyFile": key_file,
        "controlPort": CONTROL_PORT,
        "routerPort": ROUTER_PORT,
        "webPort": WEB_PORT,
    }

    env = {
        "TZ": os.environ.get("TRIM_SYS_TIMEZONE") or os.environ.get("TZ") or "Asia/Shanghai",
        "TRIM_APPDEST": str(appdest),
        "TRIM_PKGETC": str(p["etc"]),
        "TRIM_PKGVAR": str(p["var"]),
        "TRIM_PKGTMP": str(p["tmp"]),
        "TRIM_PKGHOME": str(p["home"]),
        "AA_CONTROL_DB_URL": "postgresql+asyncpg://aa:" + quote(str(secrets["postgres_password"]), safe="") + "@127.0.0.1:" + str(PG_PORT) + "/aa",
        "AA_CONTROL_REDIS_URL": redis_url,
        "AA_CONTROL_SECRET": str(secrets["control_secret"]),
        "AA_CONTROL_AUTH_MODE": "local",
        "AA_CONTROL_SETUP_TOKEN": setup_token,
        "AA_CONTROL_REGISTRATION_OPEN": "false",
        "AA_CONTROL_PUBLIC_ORIGIN": public_url + "/api/control",
        "AA_CONTROL_WEB_ORIGIN": public_url,
        "AA_CONTROL_CORS_ORIGINS": ",".join(sync_peers),
        "AA_CONTROL_ROUTER_URL": "ws://127.0.0.1:" + str(ROUTER_PORT),
        "AA_CONTROL_ROUTER_PUBLIC_URL": ws_public,
        "AA_CONTROL_ROUTER_USERNAME": "control",
        "AA_CONTROL_ROUTER_PASSWORD": str(secrets["router_password"]),
        "AA_CONTROL_HOST": "127.0.0.1",
        "AA_CONTROL_PORT": str(CONTROL_PORT),
        "AA_CONTROL_WORKERS": "1",
        "AA_CONTROL_FORWARDED_ALLOW_IPS": "127.0.0.1,::1",
        "AA_CONTROL_DB_POOL_SIZE": "10",
        "AA_CONTROL_DB_MAX_OVERFLOW": "15",
        "AA_CONTROL_REDIS_MAX_CONNECTIONS": "128",
        "AA_CONTROL_PREVIEW_ENABLED": "false",
        "MESHCALL_ROUTER_AUTH": str(secrets["meshcall_router_auth"]),
        # 浏览器从任意动态域名/端口访问 /mesh 时，WS Upgrade 的 Origin 会不同；
        # 由 proxy.mjs 按 wizard_allowed_origins 统一鉴权，router 侧放宽为 *。
        "MESHCALL_ROUTER_HTTP_CORS_ORIGIN": "*",
        "MESHCALL_ROUTER_IDLE_TIMEOUT": "30s",
        "NODE_ENV": "production",
        "NEXT_TELEMETRY_DISABLED": "1",
        "HOSTNAME": "127.0.0.1",
        "PORT": str(WEB_PORT),
        "AA_CONTROL_SERVER_URL": "http://127.0.0.1:" + str(CONTROL_PORT),
        "AA_CONNECTOR_DATA_DIR": str(p["var"] / "connector"),
        "AA_SERVER_URL": public_url,
        # Node.js 默认不读系统 CA；自签模式下让随应用的 Node 进程信任本实例 CA
        "NODE_USE_SYSTEM_CA": "1",
    }
    if tls_mode == "selfsigned":
        env["NODE_EXTRA_CA_CERTS"] = ca_cert

    save_json(p["etc"] / "env.json", env, 0o600)
    save_json(p["etc"] / "runtime.json", runtime, 0o600)
    save_json(p["etc"] / "proxy.json", proxy_config, 0o600)
    return runtime


def main() -> int:
    parser = argparse.ArgumentParser(description="Agents Anywhere fnOS config generator")
    parser.add_argument("action", choices=("init", "update", "regenerate"))
    args = parser.parse_args()
    runtime = generate(args.action)
    print("config %s ok: public_url=%s port=%s tls=%s warnings=%d" % (
        args.action, runtime["public_url"], runtime["port"], runtime["tls_mode"], len(runtime["warnings"])))
    for w in runtime["warnings"]:
        print("WARN:", w)
    return 0


if __name__ == "__main__":
    sys.exit(main())
