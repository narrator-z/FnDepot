#!/usr/bin/env python3
"""参考 compose 动态配置导入转换器（Python 3 标准库）。

把 /vol1/1000/docker/traefik-proxy/config/dynamic/*.yml 的路由、TCP 透传、
中间件与 TLS 提示转换为 state.json 片段。剥离个性化域名/密码哈希。
"""
import json
import re
import sys
from pathlib import Path

BT = chr(96)
HOST_RE = re.compile(r"Host\(" + BT + r"([^" + BT + r"]+)" + BT + r"\)")
PREFIX_RE = re.compile(r"PathPrefix\(" + BT + r"([^" + BT + r"]+)" + BT + r"\)")
SNI_RE = re.compile(r"HostSNI\(" + BT + r"([^" + BT + r"]+)" + BT + r"\)")


def parse_subset(text):
    """解析参考文件使用的 YAML 子集（块映射/块序列/内联标量，忽略注释）。"""
    root = {}
    stack = [(-1, root)]
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].rstrip() if not raw.lstrip().startswith("#") else ""
        if not line.strip():
            continue
        indent = len(line) - len(line.lstrip(" "))
        s = line.strip()
        while len(stack) > 1 and indent <= stack[-1][0]:
            stack.pop()
        parent = stack[-1][1]
        if s.startswith("- "):
            if isinstance(parent, dict):
                lst = []
                grand = stack[-2][1] if len(stack) > 1 else None
                if isinstance(grand, dict):
                    for k, v in grand.items():
                        if v is parent:
                            grand[k] = lst
                            break
                elif isinstance(grand, list):
                    for obj in grand:
                        if isinstance(obj, dict):
                            for k, v in obj.items():
                                if v is parent:
                                    obj[k] = lst
                                    break
                stack[-1] = (stack[-1][0], lst)
                parent = lst
            if not isinstance(parent, list):
                continue
            raw_item = s[2:].strip()
            if ":" in raw_item and not raw_item.startswith(('"', "'")):
                ik, _, iv = raw_item.partition(":")
                item = {ik.strip().strip('"'): scalar(iv.strip())}
            else:
                item = scalar(raw_item)
            parent.append(item)
            if isinstance(item, dict):
                stack.append((indent + 2, item))
            continue
        if ":" not in s:
            continue
        key, _, val = s.partition(":")
        key = key.strip().strip('"')
        val = val.strip()
        if not val:
            nxt = {}
            if isinstance(parent, list):
                obj = {key: nxt}
                parent.append(obj)
                stack.append((indent, obj))
            else:
                parent[key] = nxt
                stack.append((indent, nxt))
        else:
            if isinstance(parent, list):
                obj = {key: scalar(val)}
                parent.append(obj)
            else:
                parent[key] = scalar(val)
    return root


def scalar(v):
    if v.startswith('"') and v.endswith('"'):
        return v[1:-1].replace('\\"', '"')
    if v.startswith("'") and v.endswith("'"):
        return v[1:-1]
    if v in ("{}", "[]", "~", ""):
        return {}
    if v.lower() in ("true", "false"):
        return v.lower() == "true"
    if re.fullmatch(r"-?\d+", v):
        return int(v)
    return v


def normalize_target(url):
    if not isinstance(url, str):
        return ""
    if url.startswith("http://:"):
        return "http://host.docker.internal:" + url[len("http://:"):]
    if url.startswith("https://:"):
        return "https://host.docker.internal:" + url[len("https://:"):]
    return url


def convert(text):
    doc = parse_subset(text)
    result = {"routes": [], "tcp_routes": [], "redirects": [], "basic_auth_users": [], "flags": {}, "cert_hint": {}}
    http = doc.get("http") or {}
    services = http.get("services") or {}
    routers = http.get("routers") or {}
    mids = http.get("middlewares") or {}

    ba = mids.get("basic-auth") or {}
    users = ((ba.get("basicAuth") or {}).get("users") or [])
    for u in users:
        if isinstance(u, str) and ":" in u:
            result["basic_auth_users"].append({
                "user": u.split(":", 1)[0],
                "hash": "$2y$05$REPLACE_WITH_YOUR_htpasswd_OUTPUT",
            })

    for k, v in mids.items():
        rr = v.get("redirectRegex") if isinstance(v, dict) else None
        if isinstance(rr, dict) and rr.get("regex") and rr.get("replacement"):
            # 从规则里取域名做脱敏，不硬编码任何真实域名
            repl = str(rr["replacement"])
            for d in (HOST_RE.findall(str(rr["regex"])) + SNI_RE.findall(str(rr["regex"]))):
                repl = repl.replace(d, "${domain}")
            result["redirects"].append({"regex": str(rr["regex"]), "replacement": repl})

    sh = mids.get("secure-headers") or {}
    chain = ((sh.get("chain") or {}).get("middlewares") or [])
    if not isinstance(chain, list):
        chain = [chain]
    result["flags"]["xff_fix_enabled"] = any("xff" in str(c) for c in chain)
    result["flags"]["waf_enabled"] = any("waf" in str(c) for c in chain)
    hh = mids.get("http-header") or {}
    if (hh.get("headers") or {}).get("accessControlAllowOriginList"):
        result["flags"]["cors_enabled"] = True
        result["flags"]["cors_origins"] = hh["headers"]["accessControlAllowOriginList"]

    for name, r in routers.items():
        if not isinstance(r, dict) or not r.get("rule"):
            continue
        rule = str(r["rule"])
        domains = HOST_RE.findall(rule)
        if not domains:
            continue
        prefixes = PREFIX_RE.findall(rule)
        svc = services.get(str(r.get("service") or "")) or {}
        lb = svc.get("loadBalancer") or {}
        servers = lb.get("servers") or []
        if isinstance(servers, dict):
            servers = [servers]
        url = normalize_target((servers[0] or {}).get("url", "")) if servers else ""
        if not url:
            continue
        entrypoints = r.get("entryPoints") or ["websecure"]
        if isinstance(entrypoints, str):
            entrypoints = [entrypoints]
        name_clean = re.sub(r"[^a-zA-Z0-9_-]", "-", name).lower()
        result["routes"].append({
            "id": "imp-" + name_clean,
            "name": name_clean,
            "source": "custom",
            "enabled": True,
            "domains": domains,
            "path_prefix": prefixes[0] if prefixes else "",
            "strip_prefix": False,
            "target": url,
            "entrypoints": entrypoints,
            "tls": "websecure" in entrypoints,
            "middlewares": [],
            "servers_transport": lb.get("serversTransport", ""),
            "pass_host_header": bool(lb.get("passHostHeader", False)),
            "priority": int(r.get("priority", 10) or 10),
            "note": "从参考 compose 导入",
        })

    tcp = doc.get("tcp") or {}
    tcp_services = tcp.get("services") or {}
    for name, r in (tcp.get("routers") or {}).items():
        if not isinstance(r, dict):
            continue
        m = SNI_RE.search(str(r.get("rule") or ""))
        if not m:
            continue
        svc = tcp_services.get(str(r.get("service") or "")) or {}
        servers = ((svc.get("loadBalancer") or {}).get("servers") or [])
        if isinstance(servers, dict):
            servers = [servers]
        addr = (servers[0] or {}).get("address", "")
        if not addr:
            continue
        # 把内网 IP 形式的地址统一改为 host.docker.internal，不硬编码具体 IP
        addr = re.sub(r"^([a-z]+://)?[0-9]{1,3}(?:\.[0-9]{1,3}){3}", r"\1host.docker.internal", addr)
        result["tcp_routes"].append({
            "id": "imp-tcp-" + name,
            "name": re.sub(r"[^a-zA-Z0-9_-]", "-", name).lower(),
            "source": "tcp",
            "enabled": True,
            "sni": m.group(1),
            "address": addr,
            "target": ("https://" if "443" in addr.split(":")[-1] else "http://") + addr,
            "entrypoints": r.get("entryPoints") or ["websecure"],
            "passthrough": bool(((r.get("tls") or {}).get("passthrough"))) if isinstance(r.get("tls"), dict) else True,
        })

    store = (((doc.get("tls") or {}).get("stores") or {}).get("default") or {}).get("defaultCertificate") or {}
    if store.get("certFile") and store.get("keyFile"):
        result["cert_hint"] = {"certFile": store["certFile"], "keyFile": store["keyFile"]}
    return result


def main():
    if len(sys.argv) < 2:
        print("用法: reference_importer.py <file.yml> [file2.yml ...]", file=sys.stderr)
        sys.exit(1)
    merged = {"routes": [], "tcp_routes": [], "redirects": [], "basic_auth_users": [], "flags": {}, "cert_hint": {}}
    for arg in sys.argv[1:]:
        part = convert(Path(arg).read_text(encoding="utf-8"))
        for k in ("routes", "tcp_routes", "redirects", "basic_auth_users"):
            merged[k].extend(part[k])
        merged["flags"].update(part["flags"])
        if part["cert_hint"]:
            merged["cert_hint"] = part["cert_hint"]
    print(json.dumps(merged, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
