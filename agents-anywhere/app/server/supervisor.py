#!/usr/bin/env python3
"""Agents Anywhere fnOS 原生进程监督器（仅 Python 标准库）。

由 cmd/main start 以 setsid 后台启动，负责：
  - 首次初始化 PostgreSQL 17 数据目录（随包可重定位二进制，运行在包用户下）；
  - 启动 PostgreSQL、执行 Alembic 数据库迁移；
  - 拉起并守护 gateway / router / control / web / proxy /（可选）connector；
  - 收到 SIGTERM 时优雅停止全部子进程与 PostgreSQL。
"""
from __future__ import annotations

import ipaddress
import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
import config_gen  # noqa: E402

STOPPING = False
CHILDREN: dict[str, dict] = {}


def log(msg: str) -> None:
    print("[%s] %s" % (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), msg), flush=True)


def load_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def write_json(path: Path, data) -> None:
    try:
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        pass


def on_signal(signum, _frame) -> None:
    global STOPPING
    STOPPING = True
    log("received signal %s, stopping..." % signum)


def node_bin() -> str:
    candidate = Path("/var/apps/nodejs_v22/target/bin/node")
    if candidate.is_file():
        return str(candidate)
    found = shutil.which("node")
    if not found:
        raise RuntimeError("未找到 nodejs_v22 运行时（/var/apps/nodejs_v22/target/bin/node）")
    return found


def pg_env(base_env: dict) -> dict:
    env = dict(base_env)
    lib = str(ROOT / "postgres" / "lib")
    old = env.get("LD_LIBRARY_PATH", "")
    env["LD_LIBRARY_PATH"] = lib + (":" + old if old else "")
    return env


def run_capture(cmd: list[str], *, cwd: Path | None = None, env: dict | None = None, timeout: int = 120) -> tuple[int, str]:
    try:
        proc = subprocess.run(cmd, cwd=str(cwd) if cwd else None, env=env, capture_output=True, text=True, timeout=timeout)
        out = (proc.stdout or "") + (proc.stderr or "")
        return proc.returncode, out.strip()
    except Exception as exc:  # noqa: BLE001
        return 1, "%s: %s" % (type(exc).__name__, exc)


def ensure_tls(env: dict, runtime: dict) -> bool:
    """自签模式：用系统 openssl 生成 CA + 服务器证书（SAN 覆盖对外主机、本机 IP、localhost）。"""
    if runtime.get("tls_mode") != "selfsigned":
        return True
    tls_dir = Path(runtime["var_dir"]) / "tls"
    tls_dir.mkdir(parents=True, exist_ok=True)
    ca_key, ca_crt = tls_dir / "ca.key", tls_dir / "ca.crt"
    key, crt = tls_dir / "server.key", tls_dir / "server.crt"
    hosts: list[str] = []
    public_host = urlparse(runtime.get("public_url") or "").hostname
    for h in (public_host, config_gen.detect_ip(), "localhost", "127.0.0.1"):
        if h and h not in hosts:
            hosts.append(h)
    hosts_file = tls_dir / "hosts.txt"
    want = ",".join(sorted(hosts))
    have = hosts_file.read_text(encoding="utf-8").strip() if hosts_file.is_file() else ""
    if crt.is_file() and key.is_file() and have == want:
        return True
    openssl = shutil.which("openssl")
    if not openssl:
        log("ERROR: 未找到 openssl，无法生成自签证书；请在应用设置改用自有证书或 HTTP 模式")
        return False
    if not ca_crt.is_file() or not ca_key.is_file():
        code, out = run_capture(
            [openssl, "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", str(ca_key), "-out", str(ca_crt),
             "-days", "3650", "-subj", "/CN=Agents Anywhere Local CA"],
            env=env, timeout=60,
        )
        if code != 0:
            log("ERROR: 生成自签 CA 失败: %s" % out[-800:])
            return False
    san: list[str] = []
    for h in hosts:
        try:
            ipaddress.ip_address(h)
            san.append("IP:" + h)
        except ValueError:
            san.append("DNS:" + h)
    ext = tls_dir / "san.cnf"
    ext.write_text(
        "basicConstraints=CA:FALSE\nkeyUsage=digitalSignature,keyEncipherment\nextendedKeyUsage=serverAuth\nsubjectAltName="
        + ",".join(san) + "\n",
        encoding="utf-8",
    )
    code, out = run_capture(
        [openssl, "req", "-newkey", "rsa:2048", "-nodes", "-keyout", str(key), "-out", str(tls_dir / "server.csr"),
         "-subj", "/CN=agents-anywhere"],
        env=env, timeout=60,
    )
    if code != 0:
        log("ERROR: 生成服务器证书请求失败: %s" % out[-800:])
        return False
    code, out = run_capture(
        [openssl, "x509", "-req", "-in", str(tls_dir / "server.csr"), "-CA", str(ca_crt), "-CAkey", str(ca_key),
         "-CAcreateserial", "-out", str(crt), "-days", "825", "-sha256", "-extfile", str(ext)],
        env=env, timeout=60,
    )
    if code != 0:
        log("ERROR: 签发自签服务器证书失败: %s" % out[-800:])
        return False
    for f in (ca_key, key):
        try:
            os.chmod(f, 0o600)
        except OSError:
            pass
    hosts_file.write_text(want + "\n", encoding="utf-8")
    log("已生成自签证书: %s (SAN=%s)" % (crt, ",".join(san)))
    return True


def ensure_postgres(env: dict, var: Path, pg_port: int) -> bool:
    pgbin = ROOT / "postgres" / "bin"
    pgdata = var / "pgdata"
    pgsock = var / "pgsock"
    logdir = var / "logs"
    pgsock.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(pgsock, 0o700)
    except OSError:
        pass
    penv = pg_env(env)
    for name in ("postgres", "initdb", "pg_ctl", "pg_isready", "psql", "createdb", "pg_dump"):
        if not (pgbin / name).is_file():
            log("ERROR: 缺少 PostgreSQL 二进制 %s" % (pgbin / name))
            return False

    if not (pgdata / "PG_VERSION").is_file():
        log("初始化 PostgreSQL 数据目录: %s" % pgdata)
        pwfile = var / "run" / "pgpass.tmp"
        pwfile.write_text(str(env["AA_CONTROL_PG_PASSWORD"]) + "\n", encoding="utf-8")
        os.chmod(pwfile, 0o600)
        try:
            code, out = run_capture(
                [
                    str(pgbin / "initdb"),
                    "-D", str(pgdata),
                    "-U", "aa",
                    "--pwfile", str(pwfile),
                    "--auth-local=trust",
                    "--auth-host=scram-sha-256",
                    "--encoding=UTF8",
                    "--locale=C",
                ],
                env=penv,
                timeout=180,
            )
        finally:
            try:
                pwfile.unlink()
            except OSError:
                pass
        if code != 0:
            log("ERROR: initdb 失败: %s" % out[-2000:])
            return False

    status_code, _ = run_capture([str(pgbin / "pg_ctl"), "-D", str(pgdata), "status"], env=penv, timeout=20)
    if status_code != 0:
        log("启动 PostgreSQL (127.0.0.1:%d)" % pg_port)
        options = "-h 127.0.0.1 -p %d -k %s -c listen_addresses=127.0.0.1 -c max_connections=200" % (pg_port, pgsock)
        code, out = run_capture(
            [
                str(pgbin / "pg_ctl"), "-D", str(pgdata),
                "-l", str(logdir / "postgres.log"),
                "-o", options,
                "-w", "-t", "60", "start",
            ],
            env=penv,
            timeout=90,
        )
        if code != 0:
            log("ERROR: PostgreSQL 启动失败: %s" % out[-2000:])
            return False

    ready = False
    for _ in range(60):
        code, _ = run_capture([str(pgbin / "pg_isready"), "-h", str(pgsock), "-p", str(pg_port), "-U", "aa"], env=penv, timeout=10)
        if code == 0:
            ready = True
            break
        time.sleep(1)
    if not ready:
        log("ERROR: PostgreSQL 未在 60 秒内就绪")
        return False

    code, out = run_capture(
        [str(pgbin / "psql"), "-h", str(pgsock), "-p", str(pg_port), "-U", "aa", "-d", "postgres", "-tAc", "SELECT 1 FROM pg_database WHERE datname='aa'"],
        env=penv,
        timeout=20,
    )
    if code != 0:
        log("ERROR: 查询数据库失败: %s" % out[-1000:])
        return False
    if out.strip() != "1":
        code, out = run_capture([str(pgbin / "createdb"), "-h", str(pgsock), "-p", str(pg_port), "-U", "aa", "aa"], env=penv, timeout=30)
        if code != 0:
            log("ERROR: 创建数据库 aa 失败: %s" % out[-1000:])
            return False
        log("已创建数据库 aa")
    return True


def run_migrations(env: dict) -> bool:
    control = ROOT / "control"
    control_env = dict(env)
    control_env["PYTHONPATH"] = str(control / "site-packages") + os.pathsep + str(control)
    code, out = run_capture(
        [sys.executable, "-m", "alembic", "-c", str(control / "alembic.ini"), "upgrade", "head"],
        cwd=control,
        env=control_env,
        timeout=300,
    )
    if code != 0:
        log("ERROR: 数据库迁移失败: %s" % out[-3000:])
        return False
    if out:
        log("迁移完成: %s" % out.splitlines()[-1][:300])
    return True


def ensure_connector(env: dict, runtime: dict) -> Path | None:
    """本机 Connector（anywhere-cli）按需安装：首次启用时用飞牛 nodejs_v22 的 npm 装到应用数据目录。"""
    var = Path(runtime["var_dir"])
    runtime_dir = var / "connector-runtime"
    cli = runtime_dir / "node_modules" / "anywhere-cli" / "bin" / "anywhere-cli.mjs"
    if cli.is_file():
        return cli
    npm = Path("/var/apps/nodejs_v22/target/bin/npm")
    if not npm.is_file():
        found = shutil.which("npm")
        if not found:
            log("ERROR: 未找到 npm，无法安装 anywhere-cli（请确认 nodejs_v22 应用已就绪）")
            return None
        npm = Path(found)
    version = "3.0.1"
    info = load_json(ROOT / "BUILD_INFO.json", {})
    if isinstance(info, dict) and info.get("anywhere_cli"):
        version = str(info["anywhere_cli"])
    install_env = dict(env)
    install_env["HOME"] = str(var / "connector-home")
    install_env["NPM_CONFIG_CACHE"] = str(var / "npm-cache")
    Path(install_env["HOME"]).mkdir(parents=True, exist_ok=True)
    registry = os.environ.get("AA_NPM_REGISTRY") or "https://registry.npmmirror.com"
    log("首次启用本机 Connector：安装 anywhere-cli@%s（npm，可能需要数分钟）" % version)
    code, out = run_capture(
        [str(npm), "install", "--prefix", str(runtime_dir), "--omit=dev", "--no-audit", "--no-fund", "--registry", registry, "anywhere-cli@" + version],
        env=install_env,
        timeout=420,
    )
    if code != 0 or not cli.is_file():
        log("ERROR: anywhere-cli 安装失败（可稍后重启重试）: %s" % out[-1500:])
        return None
    log("anywhere-cli 已安装: %s" % cli)
    return cli


def child_specs(env: dict, runtime: dict, connector_cli: Path | None = None) -> list[dict]:
    node = node_bin()
    control = ROOT / "control"
    control_env = dict(env)
    control_env["PYTHONPATH"] = str(control / "site-packages") + os.pathsep + str(control)
    web_env = dict(env)
    web_env.update({
        "NODE_ENV": "production",
        "NEXT_TELEMETRY_DISABLED": "1",
        "HOSTNAME": "127.0.0.1",
        "PORT": str(runtime["web_port"]),
        "AA_CONTROL_SERVER_URL": "http://127.0.0.1:%d" % runtime["control_port"],
    })
    specs = [
        {
            "name": "gateway",
            "label": "管理台网关",
            "cmd": [sys.executable, str(HERE / "gateway.py")],
            "cwd": ROOT,
            "env": env,
        },
        {
            "name": "router",
            "label": "MeshCall 路由",
            "cmd": [str(ROOT / "router" / "meshcall-router"), "-host", "127.0.0.1", "-port", str(runtime["router_port"])],
            "cwd": ROOT,
            "env": env,
        },
        {
            "name": "control",
            "label": "控制面 API",
            "cmd": [sys.executable, "-m", "aa_control.main"],
            "cwd": control,
            "env": control_env,
        },
        {
            "name": "web",
            "label": "Web 工作台",
            "cmd": [node, "server.js"],
            "cwd": ROOT / "web",
            "env": web_env,
        },
        {
            "name": "proxy",
            "label": "反向代理（Node）",
            "cmd": [node, str(HERE / "proxy.mjs")],
            "cwd": ROOT,
            "env": env,
        },
    ]
    if runtime.get("connector_enabled") and connector_cli is not None:
        specs.append(connector_spec(env, runtime, connector_cli))
    return specs


def connector_spec(env: dict, runtime: dict, cli: Path) -> dict:
    node = node_bin()
    connector_env = dict(env)
    # Connector 自己会启动本地 meshcall-router；不能继承控制面 router 的鉴权/路由环境变量
    for key in list(connector_env):
        if key.startswith("MESHCALL_ROUTER_") or key.startswith("AA_CONTROL_ROUTER_"):
            connector_env.pop(key, None)
    connector_env["AA_CONNECTOR_DATA_DIR"] = str(Path(runtime["var_dir"]) / "connector")
    return {
        "name": "connector",
        "label": "本机 Connector",
        "cmd": [node, str(cli), "serve"],
        "cwd": ROOT,
        "env": connector_env,
    }


def start_child(spec: dict, runtime: dict, state: dict) -> bool:
    name = spec["name"]
    logfile = Path(runtime["var_dir"]) / "logs" / (name + ".log")
    try:
        logfile.parent.mkdir(parents=True, exist_ok=True)
        handle = open(logfile, "ab", buffering=0)
        proc = subprocess.Popen(
            spec["cmd"],
            cwd=str(spec["cwd"]),
            env=spec["env"],
            stdin=subprocess.DEVNULL,
            stdout=handle,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        handle.close()
    except Exception as exc:  # noqa: BLE001
        log("ERROR: 启动 %s 失败: %s" % (name, exc))
        return False
    entry = CHILDREN.setdefault(name, {"restarts": 0, "failures": [], "label": spec.get("label", name)})
    entry.update({"proc": proc, "pid": proc.pid, "started_at": time.time(), "state": "running"})
    log("started %s pid=%d" % (name, proc.pid))
    state["children"][name] = {"pid": proc.pid, "label": spec.get("label", name), "state": "running", "restarts": entry["restarts"]}
    write_json(Path(runtime["var_dir"]) / "run" / "supervisor.json", state)
    return True


def stop_child(name: str, timeout: float = 10.0) -> None:
    entry = CHILDREN.get(name)
    if not entry:
        return
    proc = entry.get("proc")
    if proc is not None and proc.poll() is None:
        try:
            proc.terminate()
            proc.wait(timeout=timeout)
        except Exception:  # noqa: BLE001
            try:
                proc.kill()
            except Exception:  # noqa: BLE001
                pass
    entry["state"] = "stopped"


def stop_postgres(env: dict, var: Path) -> None:
    pgbin = ROOT / "postgres" / "bin"
    pgdata = var / "pgdata"
    if (pgbin / "pg_ctl").is_file() and (pgdata / "PG_VERSION").is_file():
        code, _ = run_capture([str(pgbin / "pg_ctl"), "-D", str(pgdata), "status"], env=pg_env(env), timeout=20)
        if code == 0:
            log("停止 PostgreSQL")
            run_capture([str(pgbin / "pg_ctl"), "-D", str(pgdata), "-m", "fast", "-w", "-t", "30", "stop"], env=pg_env(env), timeout=45)


def main() -> int:
    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)

    etc = Path(os.environ.get("TRIM_PKGETC") or ROOT / "etc")
    var = Path(os.environ.get("TRIM_PKGVAR") or ROOT / "var")
    runtime = load_json(etc / "runtime.json", None)
    env = load_json(etc / "env.json", None)
    if not runtime or not env:
        log("ERROR: 缺少 etc/runtime.json 或 etc/env.json，请先运行 config_gen.py")
        return 1
    merged_env = dict(os.environ)
    merged_env.update({str(k): str(v) for k, v in env.items()})
    env = merged_env
    if not (Path(runtime["etc_dir"]) / "runtime.json").is_file():
        runtime = config_gen.generate("regenerate")
        env = load_json(etc / "env.json", {})

    run_dir = var / "run"
    run_dir.mkdir(parents=True, exist_ok=True)
    pid_file = run_dir / "supervisor.pid"
    status_file = run_dir / "supervisor.json"
    if pid_file.is_file():
        try:
            old = int(pid_file.read_text().strip())
            if old != os.getpid():
                os.kill(old, 0)
                log("ERROR: 已有 supervisor 在运行 pid=%d" % old)
                return 4
        except (ValueError, OSError):
            pass
    pid_file.write_text(str(os.getpid()) + "\n", encoding="utf-8")

    # 把数据库密码从 DB URL 中拆出，供 initdb --pwfile 使用
    try:
        from urllib.parse import unquote
        db_url = env["AA_CONTROL_DB_URL"]
        creds = db_url.split("://", 1)[1].split("@", 1)[0]
        password = unquote(creds.split(":", 1)[1])
    except Exception:  # noqa: BLE001
        log("ERROR: AA_CONTROL_DB_URL 格式无法解析")
        return 1
    env["AA_CONTROL_PG_PASSWORD"] = password

    os.environ.update({k: str(v) for k, v in env.items() if k != "AA_CONTROL_PG_PASSWORD"})
    state = {"pid": os.getpid(), "started_at": time.time(), "children": {}}
    write_json(status_file, state)

    log("supervisor starting pid=%d root=%s" % (os.getpid(), ROOT))
    if not ensure_postgres(env, var, int(runtime["pg_port"])):
        stop_postgres(env, var)
        return 1
    if not run_migrations(env):
        stop_postgres(env, var)
        return 1
    env.pop("AA_CONTROL_PG_PASSWORD", None)
    if not ensure_tls(env, runtime):
        stop_postgres(env, var)
        return 1

    specs = {s["name"]: s for s in child_specs(env, runtime, None)}
    order = [name for name in ("gateway", "router", "control", "web", "proxy") if name in specs]
    for name in order:
        if STOPPING:
            break
        start_child(specs[name], runtime, state)
        if name == "router":
            time.sleep(0.5)
        if name == "control":
            time.sleep(0.5)

    # 本机 Connector 按需安装不阻塞核心服务启动：后台线程安装完成后再拉起并纳入守护
    if runtime.get("connector_enabled"):
        def _prepare_connector() -> None:
            cli = ensure_connector(env, runtime)
            if cli is None or STOPPING:
                return
            spec = connector_spec(env, runtime, cli)
            specs["connector"] = spec
            if "connector" not in order:
                order.append("connector")
            if not STOPPING:
                start_child(spec, runtime, state)

        threading.Thread(target=_prepare_connector, name="connector-install", daemon=True).start()

    try:
        while not STOPPING:
            time.sleep(1)
            for name in order:
                entry = CHILDREN.get(name)
                if not entry:
                    continue
                proc = entry.get("proc")
                if proc is None or proc.poll() is None:
                    continue
                code = proc.returncode
                now = time.time()
                entry["failures"] = [t for t in entry.get("failures", []) if now - t < 60]
                entry["failures"].append(now)
                entry["state"] = "exited"
                state["children"][name] = {"pid": 0, "label": entry.get("label", name), "state": "exited(%s)" % code, "restarts": entry["restarts"]}
                write_json(status_file, state)
                log("child %s exited code=%s" % (name, code))
                if len(entry["failures"]) > 5:
                    entry["state"] = "failed"
                    state["children"][name] = {"pid": 0, "label": entry.get("label", name), "state": "failed", "restarts": entry["restarts"]}
                    write_json(status_file, state)
                    log("child %s 连续失败超过 5 次/分钟，不再自动重启" % name)
                    continue
                time.sleep(1)
                if STOPPING:
                    break
                entry["restarts"] += 1
                log("restarting %s (restart #%d)" % (name, entry["restarts"]))
                start_child(specs[name], runtime, state)
    finally:
        log("shutting down children...")
        for name in reversed(order):
            stop_child(name)
        stop_postgres(env, var)
        try:
            pid_file.unlink()
        except OSError:
            pass
        write_json(status_file, {"pid": 0, "children": {}, "stopped_at": time.time()})
        log("supervisor stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
