import sys, os, yaml
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "cmd"))
import generate_config as g
state = {
    "xff_fix_enabled": True, "waf_enabled": True, "cors_enabled": True,
    "cors_origins": ["*"], "routes": [], "basic_auth_users": [],
    "wizard_dashboard_enable": False, "wizard_dashboard_pass": "", "wizard_dashboard_user": "admin",
    "middleware_profiles": [],
    "tls_min_version": "VersionTLS13",
    "tls_curves": ["X25519MLKEM768", "X25519"],
}
body = chr(10).join(g.gen_middlewares(state))
data = yaml.safe_load(body)
headers = data["http"]["middlewares"]["http-header"]["headers"]
assert "accessControlAllowMethods" in headers, headers
assert "accessControlAllowOriginList" in headers, headers
assert headers["accessControlAllowOriginList"] == ["*"], headers
assert "secure-headers" in data["http"]["middlewares"]
print("CONFIG_YAML_OK")
