import sys, os, yaml
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "cmd"))
import generate_config as g
base = {
    "wizard_base_domain": "example.com", "wizard_fnos_host": "fn.example.com",
    "domain_aliases": ["alt.net"], "wizard_wildcard": "true",
    "wizard_tls_mode": "selfsigned", "wizard_acme_email": "", "wizard_acme_ca": "prod",
    "fnos_proxy_enabled": "true", "fnos_http_port": "16666", "fnos_https_port": "56667",
    "http_port": "50080", "https_port": "50443", "wizard_https_only": "true",
    "cors_enabled": True, "cors_origins": ["*"], "xff_fix_enabled": True, "waf_enabled": True,
    "routes": [], "basic_auth_users": [], "middleware_profiles": [], "redirects": [],
    "wizard_dashboard_enable": "false", "wizard_dashboard_pass": "", "wizard_dashboard_user": "admin",
    "tls_min_version": "VersionTLS13", "tls_curves": ["X25519MLKEM768", "X25519"],
    "wizard_cert_file": "fullchain.pem", "wizard_key_file": "privkey.pem", "wizard_cert_host_dir": "/tmp",
}
route = {"id": "cu-web", "name": "web", "source": "custom", "enabled": True, "subdomain": "web",
         "domains": ["web.example.com"], "path_prefix": "/p", "strip_prefix": False,
         "target": "http://192.168.1.2:8080", "entrypoints": ["websecure"], "tls": True,
         "priority": 10, "middlewares": []}
base["routes"] = [route]
# 1) 中间件 YAML：CORS 在 headers 内，且不再生成不可用的 my-waf
body = chr(10).join(g.gen_middlewares(base))
data = yaml.safe_load(body)
mws = data["http"]["middlewares"]
headers = mws["http-header"]["headers"]
assert "accessControlAllowMethods" in headers, headers
assert "accessControlAllowOriginList" in headers, headers
assert mws["global-security"]["chain"]["middlewares"] == ["http-header", "xff2realip", "my-waf"], mws["global-security"]
assert "my-waf" in mws and "xff2realip" in mws
assert headers["accessControlAllowMethods"] == ["GET", "OPTIONS", "PUT", "POST", "DELETE", "PATCH"]
# 2) 路由默认应用全局安全组 + 别名域名 + PathPrefix 括号优先级
rb = yaml.safe_load(chr(10).join(g.gen_routes(base)))
r = rb["http"]["routers"]["web"]
assert r["middlewares"] == ["global-security@file"], r
assert "web.alt.net" in r["rule"] and "(Host(`web.example.com`) || Host(`web.alt.net`)) && PathPrefix(`/p`)" == r["rule"], r["rule"]
# 3) no_default_headers 时才不应用全局安全组
route2 = dict(route, id="cu-off", name="globaloff", domains=["off.example.com"], no_default_headers=True)
base["routes"] = [route, route2]
rb2 = yaml.safe_load(chr(10).join(g.gen_routes(base)))
assert "middlewares" not in rb2["http"]["routers"]["globaloff"], rb2["http"]["routers"]["globaloff"]
# 4) 飞牛主页 + 泛域名 + TCP SNI 均覆盖别名
assert g.fnos_domains(base) == ["fn.example.com", "fn.alt.net", "alt.net"], g.fnos_domains(base)
wb = yaml.safe_load(chr(10).join(g.gen_wildcard(base)))
assert "alt\\.net" in wb["http"]["routers"]["wildcard-catchall"]["rule"], wb
base["routes"] = [{"id":"tcp-x","name":"x","source":"tcp","enabled":True,"target":"host.docker.internal:56667","entrypoints":["websecure"],"passthrough":True,"priority":100,"middlewares":[]}]
tb = yaml.safe_load(chr(10).join(g.gen_tcp(base)))
assert "HostSNI(`fn.alt.net`)" in tb["tcp"]["routers"]["x"]["rule"], tb
assert tb["tcp"]["routers"]["x"]["priority"] == 100
print("CONFIG_YAML_OK")