#!/usr/bin/env python3
import json, os, re, shutil, socket, subprocess, sys, tempfile, threading, time, http.server, importlib.util
from pathlib import Path
import yaml

BT = chr(96)
REPO = Path(__file__).resolve().parents[1]
TDIR = REPO
ROOT = Path(tempfile.mkdtemp(prefix='traefik-e2e-'))
(ROOT / 'data').mkdir(parents=True)
(ROOT / 'appdest').mkdir(parents=True)
(ROOT / 'appdest' / 'server').mkdir()
(ROOT / 'appdest' / 'ui').mkdir()
os.symlink(TDIR / 'app' / 'docker', ROOT / 'appdest' / 'docker')
for p in (TDIR / 'app' / 'server').glob('*.py'):
    shutil.copy2(p, ROOT / 'appdest' / 'server' / p.name)
for p in (TDIR / 'app' / 'ui').glob('*'):
    if p.is_file(): shutil.copy2(p, ROOT / 'appdest' / 'ui' / p.name)
shutil.copytree(TDIR / 'app' / 'ui' / 'vendor', ROOT / 'appdest' / 'ui' / 'vendor')

os.environ['TRIM_APPDEST'] = str(ROOT / 'appdest')
os.environ['TRIM_DATA_SHARE_PATHS'] = str(ROOT / 'data')
sys.dont_write_bytecode = True

results = []
def check(name, fn):
    try:
        fn()
        results.append((True, name, ''))
        print('PASS', name, flush=True)
    except Exception as e:
        import traceback
        results.append((False, name, str(e)))
        print('FAIL', name, '->', repr(e), flush=True)
        traceback.print_exc()

def assert_eq(a, b, msg=''):
    assert a == b, f'{msg} expected={b!r} got={a!r}'

def assert_true(v, msg=''):
    assert v, msg or 'assertion failed'

# ---------- 1. Static checks ----------
def t_py_syntax():
    files = list((TDIR / 'app/server').glob('*.py')) + list(TDIR.glob('cmd/*.py'))
    for p in files: compile(p.read_text(encoding='utf-8'), str(p), 'exec')
    assert len(files) == 5, len(files)
check('Python syntax compile (app/server + cmd .py)', t_py_syntax)

def t_sh_syntax():
    scripts = [p for p in (TDIR / 'cmd').iterdir() if p.is_file() and p.suffix != '.py' and p.name != '.DS_Store']
    for p in scripts: subprocess.run(['bash', '-n', str(p)], check=True)
check('Shell lifecycle scripts bash -n', t_sh_syntax)

def t_json_valid():
    for rel in ['wizard/config','wizard/install','wizard/uninstall','config/privilege','config/resource','app/ui/config']:
        d = json.loads((TDIR / rel).read_text(encoding='utf-8'))
        assert isinstance(d, (dict, list)), rel
check('Wizard / privilege / resource / ui-config JSON', t_json_valid)

def t_yaml_static():
    for p in list((TDIR / 'app/docker').glob('*.yaml')) + list((TDIR / 'app/docker/dynamic').glob('*.yml')):
        d = yaml.safe_load(p.read_text(encoding='utf-8'))
        assert isinstance(d, dict), str(p)
check('Static compose / traefik.yaml / dynamic YAML', t_yaml_static)

def t_compose_config():
    env = dict(os.environ, TRIM_DATA_SHARE_PATHS='/vol1/test-data', TRIM_APPDEST='/vol1/test-app', http_port='50080', https_port='50443')
    out = subprocess.run(['docker', 'compose', '-f', str(TDIR / 'app/docker/docker-compose.yaml'), 'config'], env=env, capture_output=True, text=True)
    assert_eq(out.returncode, 0, out.stderr)
    d = yaml.safe_load(out.stdout)
    assert set(d['services'].keys()) == {'traefik', 'traefik-ui'}
    ui_vols = [v for v in d['services']['traefik-ui']['volumes'] if isinstance(v, dict)]
    targets = {v['target'] for v in ui_vols}
    assert {'/app/server', '/app/ui', '/app/cmd', '/data'}.issubset(targets), targets
    res = json.loads((TDIR / 'config/resource').read_text())
    shares = [x['name'] for x in res['data-share']['shares']]
    assert shares == ['narratorz-traefik'], 'data-share must declare a single top-level share: ' + str(shares)
    mtext = (TDIR / 'manifest').read_text()
    assert 'maintainer            = narrator-z' in mtext, mtext
check('docker compose config render and mount targets', t_compose_config)

def t_parity_and_versions():
    assert (TDIR / 'app/server/generate_config.py').read_bytes() == (TDIR / 'cmd/generate_config.py').read_bytes(), 'generate_config copies differ'
    assert (TDIR / 'app/server/reference_importer.py').read_bytes() == (TDIR / 'cmd/reference_importer.py').read_bytes(), 'reference_importer copies differ'
    manifest = dict((k.strip(), v.strip()) for line in (TDIR / 'manifest').read_text().splitlines() if '=' in line for k, _, v in [line.partition('=')])
    fnpack = {'version': '1.0.0', 'download_url': ''}
    idx = (TDIR / 'app/ui/index.html').read_text()
    m = re.search(r'<span id="ver">v([^<]+)</span>', idx)
    readme_ver = re.search(r'当前版本：([0-9.]+)', (TDIR / 'README.md').read_text()).group(1)
    assert manifest['version'] == fnpack['version'] == readme_ver == (m.group(1) if m else None)
check('Script parity and version alignment across files', t_parity_and_versions)

def t_js_syntax():
    subprocess.run(['node', '--check', str(TDIR / 'app/ui/app.js')], check=True)
    subprocess.run(['node', '--check', str(TDIR / 'app/ui/i18n.js')], check=True)
check('Frontend JS node --check', t_js_syntax)

def t_unit_tests():
    r1 = subprocess.run(['python3', '-B', 'scripts/test_config.py'], cwd=TDIR, capture_output=True, text=True)
    assert r1.returncode == 0 and 'CONFIG_YAML_OK' in r1.stdout, r1.stdout + r1.stderr
    r2 = subprocess.run(['node', 'scripts/test_ui.mjs'], cwd=TDIR, capture_output=True, text=True)
    assert r2.returncode == 0 and 'ALL_UI_TESTS_PASSED' in r2.stdout, r2.stdout[-1000:] + r2.stderr[-1000:]
check('Built-in test_config.py and test_ui.mjs', t_unit_tests)

# ---------- 2. Fake Docker + Fake Traefik sandbox ----------
DOCKER_SOCK = str(ROOT / 'docker.sock')
restart_calls = []
wrong_mount = {'on': False}

class FakeDocker(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def _reply(self, code, obj=None):
        body = b'' if obj is None else json.dumps(obj).encode()
        self.send_response(code)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        if body: self.wfile.write(body)
    def do_GET(self):
        if self.path.startswith('/containers/json'):
            rule = 'Host(' + BT + 'app.example.com' + BT + ')'
            return self._reply(200, [
                {'Names': ['/ntfy'], 'Image': 'ntfy:latest', 'State': 'running', 'Status': 'Up 2 hours',
                 'Labels': {'com.docker.compose.project': 'notify'},
                 'Ports': [{'Type': 'tcp', 'PrivatePort': 80, 'PublicPort': 12380}],
                 'NetworkSettings': {'Networks': {'trim-default': {}, 'bridge': {}}}},
                {'Names': ['/labelled'], 'Image': 'app:latest', 'State': 'running', 'Status': 'Up 1 hour',
                 'Labels': {'traefik.enable': 'true', 'com.docker.compose.project': 'webstack',
                            'traefik.http.routers.app.rule': rule,
                            'traefik.http.routers.app.entrypoints': 'websecure',
                            'traefik.http.routers.app.priority': '20'},
                 'Ports': [{'Type': 'tcp', 'PrivatePort': 8080}],
                 'NetworkSettings': {'Networks': {'trim-default': {}}}},
            ])
        m = re.match(r'^/containers/([^/]+)/json$', self.path)
        if m:
            src = str(ROOT / 'data') if not (wrong_mount['on'] and m.group(1) == 'traefik') else '/wrong/data'
            return self._reply(200, {'Mounts': [{'Destination': '/data', 'Source': src}]})
        return self._reply(404, {})
    def do_POST(self):
        if self.path == '/containers/narratorz-traefik/restart':
            restart_calls.append(time.time())
            return self._reply(204)
        return self._reply(404)

class UnixHTTPServer(http.server.ThreadingHTTPServer):
    address_family = socket.AF_UNIX

if os.path.exists(DOCKER_SOCK): os.unlink(DOCKER_SOCK)
fake_docker = UnixHTTPServer(DOCKER_SOCK, FakeDocker)
threading.Thread(target=fake_docker.serve_forever, daemon=True).start()

spec = importlib.util.spec_from_file_location('traf_server', str(TDIR / 'app/server/server.py'))
server = importlib.util.module_from_spec(spec)
spec.loader.exec_module(server)
server.DATA = ROOT / 'data'
server.APPDEST = ROOT / 'appdest'
server.CMD_DIR = TDIR / 'app/server'
server.UI_DIR = TDIR / 'app/ui'
server.SOCKET_PATH = Path(ROOT / 'app.sock')
server.DOCKER_SOCK = DOCKER_SOCK

FAKE_RAW = {'routers': {'fnos-system-https@file': {}, 'web@file': {}, 'app@docker': {}},
            'tcpRouters': {'tcpx@file': {}}, 'tcpServices': {'tcpx-svc@file': {}},
            'services': {}, 'middlewares': {}, 'tls': {'certificates': [{'x': 1}]}}
orig_http_get = server.http_get
def fake_http_get(url, timeout=3):
    if url == 'http://traefik:8080/api/rawdata': return (200, FAKE_RAW)
    return orig_http_get(url, timeout)
server.http_get = fake_http_get

srv = server.UnixHTTPServer(str(server.SOCKET_PATH), server.Handler)
threading.Thread(target=srv.serve_forever, daemon=True).start()

def req(method, path, body=None, uid='1000', admin=True, headers=None):
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(15)
    s.connect(str(server.SOCKET_PATH))
    raw = b'' if body is None else (body if isinstance(body, bytes) else json.dumps(body).encode('utf-8'))
    h = [f'{method} {path} HTTP/1.1', 'Host: localhost', f'Content-Length: {len(raw)}', 'Connection: close']
    if uid is not None: h.append(f'X-Trim-Userid: {uid}')
    if admin: h.append('X-Trim-Isadmin: true')
    if headers: h.extend(f'{k}: {v}' for k, v in headers.items())
    s.sendall(('\r\n'.join(h) + '\r\n\r\n').encode() + raw)
    buf = b''
    while True:
        c = s.recv(65536)
        if not c: break
        buf += c
    s.close()
    head, _, resp_body = buf.partition(b'\r\n\r\n')
    code = int(head.split(b'\r\n')[0].split()[1])
    try: data = json.loads(resp_body.decode('utf-8'))
    except Exception: data = resp_body
    return code, data

# ---------- 3. Auth & static ----------
def t_auth():
    c, d = req('GET', '/app/narratorz-traefik-Application/api/session', uid=None, admin=False)
    assert c == 200 and d['isAdmin'] is False and d['hasUid'] is False, d
    c, d = req('GET', '/app/narratorz-traefik-Application/dir/api/session', uid='1000', admin=True)
    assert c == 200 and d['isAdmin'] is False and d['readOnly'] is True, d
    for kwargs in [{'uid': None, 'admin': False}, {'uid': '1000', 'admin': False}]:
        c, d = req('POST', '/app/narratorz-traefik-Application/api/config', body={}, **kwargs)
        assert c == 403, (kwargs, c, d)
    c, d = req('POST', '/app/narratorz-traefik-Application/dir/api/config', body={}, uid='1000', admin=True)
    assert c == 403, (c, d)
    c, d = req('POST', '/app/narratorz-traefik-Application/api/config', body={}, uid=None, admin=True)
    assert c == 403, (c, d)
    c, d = req('GET', '/app/narratorz-traefik-Application/api/config', uid='1000', admin=False)
    assert c == 403, (c, d)
    c, d = req('GET', '/app/narratorz-traefik-Application/api/config', uid='1000', admin=True)
    assert c == 200 and isinstance(d, dict) and 'routes' in d, (c, d)
check('Auth: missing uid / non-admin / read-only / forged header blocked', t_auth)

def t_static():
    c, d = req('GET', '/app/narratorz-traefik-Application/', admin=False)
    assert c == 200 and b'v1.0.0' in d and b'/app/narratorz-traefik-Application/app.js' in d and b'narrator-z' in d, (c, d[:100])
    for f in ['app.js', 'styles.css', 'i18n.js', 'logo.png', 'config', 'vendor/trim-web-app.bin']:
        c, _ = req('GET', '/app/narratorz-traefik-Application/' + f, admin=False)
        assert c == 200, (f, c)
    for bad in ['/app/narratorz-traefik-Application/../../etc/passwd', '/app/narratorz-traefik-Application/%2e%2e/manifest', '/app/narratorz-traefik-Application/nope.txt']:
        c, _ = req('GET', bad)
        assert c in (400, 404), (bad, c)
    c, _ = req('GET', '/other/')
    assert c == 404
check('Static assets and path traversal protection', t_static)

# ---------- 4. Config, trusted_ips, TLS switch ----------
def assert_yaml_outputs():
    dyn = ROOT / 'data' / 'dynamic'
    files = sorted(dyn.glob('zz-generated-*.yml'))
    assert len(files) == 8, [f.name for f in files]
    for f in files:
        txt = f.read_text(encoding='utf-8')
        if not txt.startswith('#'):
            doc = yaml.safe_load(txt)
            assert isinstance(doc, dict), f.name
    yaml.safe_load((ROOT / 'data' / 'traefik.yaml').read_text(encoding='utf-8'))

def t_config_save_and_tls():
    c, d = req('POST', '/app/narratorz-traefik-Application/api/config', body={'trusted_ips': ['192.0.2.10/32', '10.0.0.0/8']})
    assert_eq(c, 200, d)
    assert_yaml_outputs()
    ty = (ROOT / 'data' / 'traefik.yaml').read_text()
    assert_true('192.0.2.10/32' in ty, 'trusted_ips not written to traefik.yaml')
    # aliasHeadersStrategy configured on all entrypoints; no plugins declared by default
    tdoc = yaml.safe_load(ty)
    for ep in ('traefik', 'web', 'websecure'):
        assert tdoc['entryPoints'][ep]['http']['aliasHeadersStrategy'] == 'delete', (ep, tdoc['entryPoints'][ep])
    # 所有可用插件始终在静态 traefik.yaml 预配置；插件中间件预定义，但全局链只在开关开启时引用
    assert set(tdoc['experimental']['plugins'].keys()) == {'coraza-http-wasm-traefik', 'xff-fix'}, tdoc['experimental']
    mw_off = yaml.safe_load((ROOT / 'data/dynamic/zz-generated-middlewares.yml').read_text())['http']['middlewares']
    assert 'my-waf' not in mw_off and 'xff2realip' not in mw_off, list(mw_off)
    assert 'my-waf' not in str(mw_off['global-security']) and 'xff2realip' not in str(mw_off['global-security']), mw_off['global-security']
    assert req('POST', '/app/narratorz-traefik-Application/api/config', body={'waf_enabled': True, 'xff_fix_enabled': False})[0] == 200
    ty_on = yaml.safe_load((ROOT / 'data' / 'traefik.yaml').read_text())
    assert set(ty_on['experimental']['plugins'].keys()) == {'coraza-http-wasm-traefik', 'xff-fix'}, ty_on['experimental']
    mw_on = yaml.safe_load((ROOT / 'data/dynamic/zz-generated-middlewares.yml').read_text())['http']['middlewares']
    assert 'my-waf' in mw_on['global-security']['chain']['middlewares'] and 'xff2realip' not in mw_on['global-security']['chain']['middlewares'], mw_on['global-security']
    assert req('POST', '/app/narratorz-traefik-Application/api/config', body={'waf_enabled': False})[0] == 200
    ty_final = yaml.safe_load((ROOT / 'data' / 'traefik.yaml').read_text())
    assert set(ty_final['experimental']['plugins'].keys()) == {'coraza-http-wasm-traefik', 'xff-fix'}
    for k in ('trusted_ips', 'domain_aliases', 'routes', 'middleware_profiles', 'tls_curves'):
        bad_val = {} if k == 'routes' else 'not-a-list'
        c, d = req('POST', '/app/narratorz-traefik-Application/api/config', body={k: bad_val})
        assert c == 400 and '数组' in d['error'], (k, c, d)
    for mode, extra in [('acme', {'wizard_acme_email': 'admin@example.com'}), ('fnos', {}), ('custom', {}), ('selfsigned', {})]:
        body = {'wizard_tls_mode': mode, **extra}
        c, d = req('POST', '/app/narratorz-traefik-Application/api/config', body=body)
        if mode == 'custom' and c == 400:
            print('  custom mode without cert rejected:', d.get('error'))
            continue
        assert_eq(c, 200, (mode, d))
        _, st = req('GET', '/app/narratorz-traefik-Application/api/config')
        assert_eq(st['wizard_tls_mode'], mode, 'TLS mode not persisted')
        assert_yaml_outputs()
    c, d = req('POST', '/app/narratorz-traefik-Application/api/config', body={'wizard_tls_mode': 'acme', 'wizard_wildcard': 'true'})
    assert_eq(c, 400, d)
    assert_true('泛域名' in d['error'], d)
    assert req('POST', '/app/narratorz-traefik-Application/api/config', body={'wizard_tls_mode': 'selfsigned'})[0] == 200
    assert req('POST', '/app/narratorz-traefik-Application/api/config', body={'http_port': '50443', 'https_port': '50443'})[0] == 400
    assert req('POST', '/app/narratorz-traefik-Application/api/config', body={'wizard_base_domain': 'bad domain'})[0] == 400
    assert req('POST', '/app/narratorz-traefik-Application/api/config', body={'tls_min_version': 'SSLv3'})[0] == 400
    assert json.loads((ROOT / 'data/state.json').read_text())['http_port'] != '50443', '400 state polluted'
    assert req('POST', '/app/narratorz-traefik-Application/api/config', body={'wizard_base_domain': ''})[0] == 200
    assert req('POST', '/app/narratorz-traefik-Application/api/config', body={'wizard_base_domain': 'example.com'})[0] == 200
check('Config save: trusted_ips array, type checks, TLS switch persist, negatives', t_config_save_and_tls)

# ---------- 5. Routes & middleware profiles ----------
def t_routes_and_mw():
    # Preset TCP passthrough auto-added once, and not resurrected after deletion
    _, st0 = req('GET', '/app/narratorz-traefik-Application/api/config')
    preset = [r for r in st0['routes'] if r.get('source') == 'tcp' and r.get('name') == 'feiniu-grpc']
    assert_eq(len(preset), 1, st0['routes'])
    assert st0['tcp_preset_added'] is True
    tb0 = yaml.safe_load((ROOT / 'data/dynamic/zz-generated-tcp.yml').read_text())
    assert tb0['tcp']['routers']['feiniu-grpc']['tls']['passthrough'] is True, tb0
    assert 'HostSNI(' in tb0['tcp']['routers']['feiniu-grpc']['rule'], tb0
    assert req('POST', '/app/narratorz-traefik-Application/api/routes/delete', body={'id': preset[0]['id']})[0] == 200
    assert req('POST', '/app/narratorz-traefik-Application/api/reload', body={})[0] == 200
    _, st_del = req('GET', '/app/narratorz-traefik-Application/api/config')
    assert all(r['name'] != 'feiniu-grpc' for r in st_del['routes']), st_del['routes']
    c, d = req('POST', '/app/narratorz-traefik-Application/api/middlewares', body={'profile': {'name': 'my-hdr', 'type': 'headers', 'headers': {'X-Test': '1'}}})
    assert_eq(c, 200, d)
    mwy = yaml.safe_load((ROOT / 'data/dynamic/zz-generated-middlewares.yml').read_text())
    assert mwy['http']['middlewares']['my-hdr']['headers']['customResponseHeaders']['X-Test'] == '1'

    route = {'id': 'cu-web1', 'name': 'web1', 'source': 'custom', 'enabled': True, 'subdomain': 'web1',
             'domains': ['web1.example.com'], 'path_prefix': '/api', 'strip_prefix': False,
             'target': 'http://192.0.2.20:8080', 'entrypoints': ['websecure'], 'tls': True,
             'priority': 10, 'middlewares': ['global-security@file', 'strip-xff', 'my-hdr@file', 'my-hdr']}
    c, d = req('POST', '/app/narratorz-traefik-Application/api/routes', body={'route': route})
    assert_eq(c, 200, d)
    _, st = req('GET', '/app/narratorz-traefik-Application/api/config')
    saved = [r for r in st['routes'] if r['name'] == 'web1']
    assert_eq(len(saved), 1)
    assert_eq(saved[0]['middlewares'], ['my-hdr'], saved[0]['middlewares'])
    rb = yaml.safe_load((ROOT / 'data/dynamic/zz-generated-routes.yml').read_text())
    assert 'web1' in rb['http']['routers']
    assert 'my-hdr@file' in rb['http']['routers']['web1']['middlewares'], rb['http']['routers']['web1']

    route2 = dict(route, id='cu-web1-new', name='web1v2', domains=['web2.example.com'])
    c, d = req('POST', '/app/narratorz-traefik-Application/api/routes', body={'route': route2, 'replace_id': 'cu-web1'})
    assert_eq(c, 200, d)
    _, st = req('GET', '/app/narratorz-traefik-Application/api/config')
    names = [r['name'] for r in st['routes']]
    assert 'web1' not in names and 'web1v2' in names, names

    c, d = req('POST', '/app/narratorz-traefik-Application/api/routes', body={'route': dict(route2, id='another-id')})
    assert_eq(c, 200, d)
    _, st = req('GET', '/app/narratorz-traefik-Application/api/config')
    assert_eq([r['name'] for r in st['routes']].count('web1v2'), 1)

    assert req('POST', '/app/narratorz-traefik-Application/api/routes/toggle', body={'id': 'another-id', 'enabled': False})[0] == 200
    _, st = req('GET', '/app/narratorz-traefik-Application/api/config')
    assert [r for r in st['routes'] if r['id'] == 'another-id'][0]['enabled'] is False
    assert req('POST', '/app/narratorz-traefik-Application/api/routes/toggle', body={'id': 'missing-id', 'enabled': True})[0] == 400
    assert req('POST', '/app/narratorz-traefik-Application/api/routes/delete', body={'id': 'missing-id'})[0] == 400
    label_route = {'id': 'cu-app', 'name': 'app', 'source': 'custom', 'enabled': True, 'subdomain': 'app',
                   'domains': ['app.example.com'], 'path_prefix': '', 'strip_prefix': False,
                   'target': 'http://192.0.2.30:80', 'entrypoints': ['websecure'], 'tls': True, 'priority': 10}
    assert req('POST', '/app/narratorz-traefik-Application/api/routes', body={'route': label_route})[0] == 400, 'Docker label route must not be overridable by a file route'
    assert req('POST', '/app/narratorz-traefik-Application/api/routes', body={'route': {'name': 'bad name!', 'source': 'custom'}})[0] == 400
    assert req('POST', '/app/narratorz-traefik-Application/api/routes', body={'route': dict(route2, id='bad-target', target='ftp://x')})[0] == 400
    assert req('POST', '/app/narratorz-traefik-Application/api/routes', body={'route': dict(route2, id='bad-mid', name='badmid', middlewares=['not-exist-mw'])})[0] == 400
    https_route = dict(route, id='cu-https1', name='https1', domains=['https1.example.com'],
                       target='https://192.0.2.20:8443', servers_transport='insecure-skip')
    c, d = req('POST', '/app/narratorz-traefik-Application/api/routes', body={'route': https_route})
    assert_eq(c, 200, d)
    rb_https = yaml.safe_load((ROOT / 'data/dynamic/zz-generated-routes.yml').read_text())
    svc = rb_https['http']['services']['https1-svc']['loadBalancer']
    assert svc['serversTransport'] == 'insecure-skip' and svc['servers'][0]['url'] == 'https://192.0.2.20:8443', svc
    assert req('POST', '/app/narratorz-traefik-Application/api/routes', body={'route': dict(https_route, name='badtrans', servers_transport='evil')})[0] == 400

    c, d = req('POST', '/app/narratorz-traefik-Application/api/middlewares/delete', body={'name': 'my-hdr'})
    assert_eq(c, 200, d)
    _, st = req('GET', '/app/narratorz-traefik-Application/api/config')
    assert all(p['name'] != 'my-hdr' for p in st['middleware_profiles'])
    for r in st['routes']: assert 'my-hdr' not in r['middlewares'], r
    tcp_route = {'id': 'tcp-test1', 'name': 'tcpt1', 'source': 'tcp', 'enabled': True, 'target': 'host.docker.internal:56667', 'entrypoints': ['websecure'], 'passthrough': True, 'priority': 100, 'middlewares': []}
    c, d = req('POST', '/app/narratorz-traefik-Application/api/routes', body={'route': tcp_route})
    assert_eq(c, 200, d)
    tb = yaml.safe_load((ROOT / 'data/dynamic/zz-generated-tcp.yml').read_text())
    assert 'tcpt1' in tb['tcp']['routers'], tb
    for r in list(st['routes']) + [{'id': 'tcp-test1'}]:
        assert req('POST', '/app/narratorz-traefik-Application/api/routes/delete', body={'id': r['id']})[0] == 200
    _, st = req('GET', '/app/narratorz-traefik-Application/api/config')
    assert_eq(len(st['routes']), 0)
check('Routes CRUD: replace_id, dedupe, toggle, middleware refs & cascade delete', t_routes_and_mw)

# ---------- 6. BasicAuth & Certs ----------
def t_auth_and_certs():
    c, d = req('POST', '/app/narratorz-traefik-Application/api/auth', body={'user': 'alice', 'pass': 'secret123'})
    assert c == 200 and d['hash'].startswith(('$2', '$apr1$')), (c, d)
    mwy = yaml.safe_load((ROOT / 'data/dynamic/zz-generated-middlewares.yml').read_text())
    _, st_auth = req('GET', '/app/narratorz-traefik-Application/api/config')
    urec = [u for u in st_auth['basic_auth_users'] if u['user'] == 'alice'][0]
    assert urec['hash'] == d['hash'] and len(urec['hash']) > 20, urec
    sys.path.insert(0, str(TDIR / 'app/server'))
    import generate_config as g
    old_env = os.environ.get('TRIM_DATA_SHARE_PATHS')
    os.environ['TRIM_DATA_SHARE_PATHS'] = str(ROOT / 'no-seed-data')
    try:
        gen_txt = chr(10).join(g.gen_middlewares(st_auth))
    finally:
        if old_env: os.environ['TRIM_DATA_SHARE_PATHS'] = old_env
    gd = yaml.safe_load(gen_txt)
    users = gd['http']['middlewares']['basic-auth']['basicAuth']['users']
    assert any(u.startswith('alice:' + urec['hash'][:10]) for u in users), users
    assert req('POST', '/app/narratorz-traefik-Application/api/auth', body={'user': 'bob', 'pass': '123'})[0] == 400
    assert req('POST', '/app/narratorz-traefik-Application/api/auth', body={'user': 'bad user', 'pass': 'secret123'})[0] == 400

    cert_dir = ROOT / 'openssl'
    cert_dir.mkdir(exist_ok=True)
    for tag in ('a', 'b'):
        subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1',
                        '-keyout', str(cert_dir / f'{tag}.key'), '-out', str(cert_dir / f'{tag}.crt'),
                        '-subj', f'/CN={tag}.example.com'], check=True, capture_output=True)
    cp_a = (cert_dir / 'a.crt').read_text(); kp_a = (cert_dir / 'a.key').read_text(); kp_b = (cert_dir / 'b.key').read_text()
    c, d = req('POST', '/app/narratorz-traefik-Application/api/certs', body={'certFile': 'mismatch.crt', 'keyFile': 'mismatch.key', 'certPem': cp_a, 'keyPem': kp_b})
    assert_eq(c, 400, d)
    assert not (ROOT / 'data/certificates/mismatch.crt').exists() and not (ROOT / 'data/certificates/mismatch.key').exists()
    assert req('POST', '/app/narratorz-traefik-Application/api/certs', body={'certFile': '../evil.crt', 'keyFile': 'k.key', 'certPem': cp_a, 'keyPem': kp_a})[0] == 400
    assert req('POST', '/app/narratorz-traefik-Application/api/certs', body={'certFile': 'same.pem', 'keyFile': 'same.pem', 'certPem': cp_a, 'keyPem': kp_a})[0] == 400
    orig_co = server.subprocess.check_output
    def no_openssl_cli(*a, **k):
        if a and isinstance(a[0], (list, tuple)) and 'openssl' in str(a[0][0]):
            raise FileNotFoundError(2, 'No such file or directory', 'openssl')
        return orig_co(*a, **k)
    server.subprocess.check_output = no_openssl_cli
    try:
        c, d = req('POST', '/app/narratorz-traefik-Application/api/certs', body={'certFile': 'my.crt', 'keyFile': 'my.key', 'certPem': cp_a, 'keyPem': kp_a})
        assert_eq(c, 200, d)
        c2, d2 = req('POST', '/app/narratorz-traefik-Application/api/certs', body={'certFile': 'bad.crt', 'keyFile': 'bad.key', 'certPem': cp_a, 'keyPem': kp_b})
        assert_eq(c2, 400, d2)
        assert not (ROOT / 'data/certificates/bad.crt').exists()
    finally:
        server.subprocess.check_output = orig_co
    _, st = req('GET', '/app/narratorz-traefik-Application/api/config')
    assert st['wizard_tls_mode'] == 'custom' and st['wizard_cert_file'] == 'my.crt' and st['wizard_key_file'] == 'my.key'
    assert (os.stat(ROOT / 'data/certificates/my.key').st_mode & 0o777) == 0o600
    c, clist = req('GET', '/app/narratorz-traefik-Application/api/certs')
    assert c == 200 and any(x['name'] == 'my.crt' and x['subject'] for x in clist['local']), clist
    assert req('POST', '/app/narratorz-traefik-Application/api/config', body={'wizard_tls_mode': 'selfsigned'})[0] == 200
check('BasicAuth hash and cert upload / pair match / 0600 / traversal guard', t_auth_and_certs)

# ---------- 7. Dynamic / import / misc / restart / self-heal ----------
def t_dynamic_import_misc():
    c, lst = req('GET', '/app/narratorz-traefik-Application/api/dynamic')
    assert c == 200 and any(f['name'] == 'zz-generated-routes.yml' and f['generated'] for f in lst['files'])
    c, r = req('GET', '/app/narratorz-traefik-Application/api/dynamic?file=zz-generated-routes.yml')
    assert c == 200 and r['generated'] is True
    good_yaml = 'http:\n  routers: {}\n  services: {}\n'
    assert req('POST', '/app/narratorz-traefik-Application/api/dynamic', body={'file': 'my-extra.yml', 'content': good_yaml})[0] == 200
    assert req('POST', '/app/narratorz-traefik-Application/api/dynamic', body={'file': 'my-extra.yml', 'content': good_yaml + '#v2\n'})[0] == 200
    assert any((ROOT / 'data/backups').glob('dynamic-edit-*/my-extra.yml')), 'backup missing before overwrite'
    for bad_name in ['../x.yml', 'zz-generated-routes.yml', 'evil.txt', '.yml']:
        assert req('POST', '/app/narratorz-traefik-Application/api/dynamic', body={'file': bad_name, 'content': good_yaml})[0] == 400, bad_name
    for bad_content in ['', '   ', 'a:\tb: 1\n', 'a: 1\r\n']:
        assert req('POST', '/app/narratorz-traefik-Application/api/dynamic', body={'file': 'bad.yml', 'content': bad_content})[0] == 400, repr(bad_content)

    ref = 'http:\n  routers:\n    ref-web:\n      rule: Host(' + BT + 'ref.example.com' + BT + ') && PathPrefix(' + BT + '/p' + BT + ')\n      entryPoints:\n        - websecure\n      service: ref-svc\n  services:\n    ref-svc:\n      loadBalancer:\n        servers:\n          - url: http://192.0.2.30:9000\n'
    c, prev = req('POST', '/app/narratorz-traefik-Application/api/reference/import', body={'content': ref})
    assert c == 200 and len(prev['preview']['routes']) >= 1, (c, prev)
    _, st_before = req('GET', '/app/narratorz-traefik-Application/api/config')
    c, applied = req('POST', '/app/narratorz-traefik-Application/api/reference/import', body={'content': ref, 'apply': True})
    assert_eq(c, 200, applied)
    _, st_mid = req('GET', '/app/narratorz-traefik-Application/api/config')
    assert len(st_mid['routes']) >= len(st_before['routes']), (st_mid['routes'], applied['preview'])
    req('POST', '/app/narratorz-traefik-Application/api/reference/import', body={'content': ref, 'apply': True})
    _, st_after = req('GET', '/app/narratorz-traefik-Application/api/config')
    assert_eq(len(st_after['routes']), len(st_mid['routes']), 'repeated import duplicated routes')
    for r in list(st_after['routes']):
        req('POST', '/app/narratorz-traefik-Application/api/routes/delete', body={'id': r['id']})
    ref_waf = ref + '  middlewares:\n    secure-headers:\n      chain:\n        middlewares:\n          - my-waf\n          - xff\n'
    assert req('POST', '/app/narratorz-traefik-Application/api/reference/import', body={'content': ref_waf, 'apply': True})[0] == 200
    _, st_imp = req('GET', '/app/narratorz-traefik-Application/api/config')
    assert st_imp['waf_enabled'] is False and st_imp['xff_fix_enabled'] is False, (st_imp['waf_enabled'], st_imp['xff_fix_enabled'])
    for r in list(st_imp['routes']):
        req('POST', '/app/narratorz-traefik-Application/api/routes/delete', body={'id': r['id']})

    c, m1 = req('GET', '/app/narratorz-traefik-Application/api/appcenter/map?port=18090&path=&url=&mode=subdomain')
    assert c == 200 and m1['appcenter_custom_url'].startswith('https://'), m1
    c, m2 = req('GET', '/app/narratorz-traefik-Application/api/appcenter/map?port=18090&path=panel&url=&mode=path')
    assert c == 200 and m2['path_prefix'] == '/panel' and m2['strip_prefix'] is True, m2

    (ROOT / 'data/traefik.log').write_text('\n'.join(f'line{i}' for i in range(20)) + '\n')
    c, lg = req('GET', '/app/narratorz-traefik-Application/api/logs?lines=3')
    assert_eq(c, 200); assert_eq(lg['lines'], ['line17', 'line18', 'line19'])

    c, disc = req('GET', '/app/narratorz-traefik-Application/api/discovery/docker')
    assert c == 200 and disc['ok'] is True and len(disc['containers']) == 2, disc
    lab = [x for x in disc['containers'] if x['name'] == 'labelled'][0]
    assert lab['label_routed'] is True and lab['compose_project'] == 'webstack', lab

    c, ov = req('GET', '/app/narratorz-traefik-Application/api/overview')
    assert c == 200 and ov['traefik']['ok'] is True and ov['docker']['ok'] is True
    assert any(p['id'] == 'fnos' for p in ov['proxies']), ov['proxies']
    assert ov.get('dashboardUrl', '') and not ov['dashboardUrl'].endswith('/dashboard'), ov.get('dashboardUrl')

    c, rs = req('POST', '/app/narratorz-traefik-Application/api/restart', body={})
    assert c == 200 and rs.get('restarted') is True, (c, rs)
    assert_eq(len(restart_calls), 1, 'restart endpoint did not call docker restart')

    assert not hasattr(server, 'self_heal_data_mount'), 'broken in-container self-heal must be removed'
check('Dynamic files / import idempotency / AppCenter map / logs / docker disc / overview / restart / mount check', t_dynamic_import_misc)

# ---------- 8. config_callback lifecycle in sandbox ----------
def t_callback():
    cb_root = ROOT / 'cbtest'
    (cb_root / 'appdest' / 'docker').mkdir(parents=True)
    (cb_root / 'data').mkdir(parents=True)
    cmd_copy = cb_root / 'cmd'
    shutil.copytree(TDIR / 'cmd', cmd_copy, ignore=shutil.ignore_patterns('__pycache__'))
    share = str(cb_root / 'data')
    raw_compose = (TDIR / 'app/docker/docker-compose.yaml').read_text()
    mutated = raw_compose.replace('${TRIM_DATA_SHARE_PATHS}:/data', share + '/data')
    (cb_root / 'appdest/docker/docker-compose.yaml').write_text(mutated)
    bin_dir = cb_root / 'bin'; bin_dir.mkdir()
    log_file = cb_root / 'docker-calls.log'
    fake_bin = bin_dir / 'docker'
    fake_bin.write_text('#!/bin/bash\necho "$@" >> ' + str(log_file) + '\nif [[ "$1" == "inspect" ]]; then echo "/data=' + share + '/data"; exit 0; fi\nexit 0\n')
    fake_bin.chmod(0o755)
    env = dict(os.environ, PATH=str(bin_dir) + ':' + os.environ['PATH'],
               TRIM_DATA_SHARE_PATHS=share, TRIM_APPDEST=str(cb_root / 'appdest'),
               http_port='50080', https_port='50443', wizard_base_domain='cb.example.com',
               wizard_fnos_host='nas.example.com', wizard_tls_mode='selfsigned',
               domain_aliases='alt1.example.com, alt2.example.com')
    p = subprocess.run(['bash', str(cmd_copy / 'config_callback')], env=env, capture_output=True, text=True, timeout=60)
    assert_eq(p.returncode, 0, p.stdout + p.stderr)
    fixed = (cb_root / 'appdest/docker/docker-compose.yaml').read_text()
    assert share + ':/data' in fixed and (share + '/data') not in fixed, fixed
    calls = log_file.read_text()
    assert 'compose -p narratorz-traefik' in calls and '--force-recreate traefik traefik-ui' in calls, calls
    st = json.loads((cb_root / 'data/state.json').read_text())
    assert st['wizard_base_domain'] == 'cb.example.com'
    assert st['domain_aliases'] == ['alt1.example.com', 'alt2.example.com'], st['domain_aliases']
    dotenv = (cb_root / 'appdest/docker/.env').read_text()
    assert 'http_port=50080' in dotenv and 'https_port=50443' in dotenv, dotenv
    for f in (cb_root / 'data/dynamic').glob('zz-generated-*.yml'):
        txt = f.read_text()
        if not txt.startswith('#'): yaml.safe_load(txt)
    # simulate upgrade callback with no wizard env vars: keep existing state and routes
    sdata = json.loads((cb_root / 'data/state.json').read_text())
    sdata['routes'] = [{'id': 'keep1', 'name': 'keeproute', 'source': 'custom', 'enabled': True, 'domains': ['keep.example.com'], 'target': 'http://192.0.2.50:8080', 'priority': 10, 'middlewares': []}]
    (cb_root / 'data/state.json').write_text(json.dumps(sdata, ensure_ascii=False))
    env2 = {k: v for k, v in env.items() if k not in ('http_port', 'https_port', 'wizard_base_domain', 'domain_aliases', 'wizard_tls_mode')}
    p2 = subprocess.run(['bash', str(cmd_copy / 'config_callback')], env=env2, capture_output=True, text=True, timeout=60)
    assert_eq(p2.returncode, 0, p2.stdout + p2.stderr)
    st2 = json.loads((cb_root / 'data/state.json').read_text())
    assert st2['http_port'] == '50080' and st2['https_port'] == '50443', (st2['http_port'], st2['https_port'])
    assert st2['wizard_base_domain'] == 'cb.example.com' and st2['wizard_tls_mode'] == 'selfsigned'
    assert st2['domain_aliases'] == ['alt1.example.com', 'alt2.example.com']
    assert [r['name'] for r in st2['routes']] == ['keeproute'], st2['routes']
check('cmd/config_callback: mount fix, recreate, state persist, YAML gen', t_callback)

# ---------- 9. Clean fpk build & unpack verification ----------
def t_fpk_build():
    clean_app = ROOT / 'clean-src/appname-match'
    shutil.copytree(TDIR, clean_app, ignore=shutil.ignore_patterns('__pycache__', '*.pyc', '.DS_Store', '*.fpk'))
    out_dir = ROOT / 'fpk-out'
    p = subprocess.run(['fnpack', 'build', '--nosign'], cwd=clean_app, capture_output=True, text=True)
    assert_eq(p.returncode, 0, p.stdout + p.stderr)
    fpk = clean_app / 'narratorz-traefik.Application.fpk'
    extract = ROOT / 'fpk-extract'; extract.mkdir()
    subprocess.run(['tar', '-xzf', str(fpk), '-C', str(extract)], check=True)
    outer = subprocess.run(['tar', '-tzf', str(fpk)], capture_output=True, text=True).stdout.splitlines()
    assert not any('__pycache__' in x or '.DS_Store' in x for x in outer), outer
    mtext = (extract / 'manifest').read_text()
    assert any(line.strip().startswith('version') and line.strip().endswith('= 1.0.0') for line in mtext.splitlines()), mtext
    app_dir = ROOT / 'fpk-app'; app_dir.mkdir()
    subprocess.run(['tar', '-xzf', str(extract / 'app.tgz'), '-C', str(app_dir)], check=True)
    idx = (app_dir / 'ui/index.html').read_text()
    assert 'v1.0.0' in idx
    js = (app_dir / 'ui/app.js').read_text()
    assert 'f.trusted_ips = splitLines(val("trusted_ips"))' in js and 'bindTlsChips' in js and 'grpToggle' in js
    for rel in ['server/server.py', 'server/generate_config.py', 'server/reference_importer.py', 'ui/app.js', 'ui/styles.css', 'ui/index.html', 'docker/docker-compose.yaml', 'docker/traefik.yaml']:
        assert (app_dir / rel).read_bytes() == (TDIR / 'app' / rel).read_bytes(), rel + ' differs from source'
check('Clean fpk build, unpack verification of version and byte-identical files', t_fpk_build)

# ---------- Extra E2E: fnOS upstream selection & plugin self-heal guard ----------
def t_fnos_upstream_and_guard():
    sys.path.insert(0, str(TDIR / 'app/server'))
    import generate_config as g
    _, st_base = req('GET', '/app/narratorz-traefik-Application/api/config')
    st_copy = dict(st_base, wizard_base_domain='example.com', wizard_fnos_host='fn.example.com', domain_aliases=[], http_port='50080', https_port='50443')
    old_fgs = g.fnos_gateway_setting
    try:
        g.fnos_gateway_setting = lambda: {'schema': {'http': {'port': 16666}, 'https': {'port': 56667}}, 'force_https': False}
        f1 = yaml.safe_load(chr(10).join(g.gen_fnos(st_copy)))
        svcs = f1['http']['services']
        assert svcs['fnos-system-http']['loadBalancer']['servers'][0]['url'] == 'http://host.docker.internal:16666', svcs
        assert svcs['fnos-system-https']['loadBalancer']['servers'][0]['url'] == 'http://host.docker.internal:16666', svcs
        assert 'serversTransport' not in svcs['fnos-system-https']['loadBalancer'], svcs['fnos-system-https']
        g.fnos_gateway_setting = lambda: {'schema': {'https': {'port': 56667}}, 'force_https': False}
        f2 = yaml.safe_load(chr(10).join(g.gen_fnos(st_copy)))
        svcs2 = f2['http']['services']
        assert svcs2['fnos-system-http']['loadBalancer']['servers'][0]['url'] == 'https://host.docker.internal:56667', svcs2
        assert svcs2['fnos-system-http']['loadBalancer']['serversTransport'] == 'fnos-skip-tls', svcs2['fnos-system-http']
        g.fnos_gateway_setting = lambda: {'schema': {'http': {'port': 16666}, 'https': {'port': 56667}}, 'force_https': True}
        f3 = yaml.safe_load(chr(10).join(g.gen_fnos(st_copy)))
        assert f3['http']['services']['fnos-system-https']['loadBalancer']['servers'][0]['url'] == 'https://host.docker.internal:56667'
    finally:
        g.fnos_gateway_setting = old_fgs

    assert req('POST', '/app/narratorz-traefik-Application/api/config', body={'waf_enabled': True, 'xff_fix_enabled': False})[0] == 200
    orig_mw_status, orig_retries, orig_sleep = server._traefik_mw_status, server.PLUGIN_GUARD_RETRIES, server.time.sleep
    # 宽限窗口内加载完成的插件不得被误关闭（模拟前 2 次未就绪、第 3 次就绪）
    seq = [(True, {}), (True, {}), (True, {'my-waf@file': {'status': 'enabled'}})]
    try:
        server.PLUGIN_GUARD_RETRIES = 5
        server.time.sleep = lambda s: None
        server._traefik_mw_status = lambda: seq.pop(0) if seq else (True, {'my-waf@file': {'status': 'enabled'}})
        assert server._plugin_guard_check() is False, 'late-loading plugin must not be disabled by guard'
        assert json.loads((ROOT / 'data/state.json').read_text())['waf_enabled'] is True

        server.PLUGIN_GUARD_RETRIES = 2
        server._traefik_mw_status = lambda: (True, {'my-waf@file': {'status': 'disabled', 'error': ['plugin not loaded']}})
        healed = server._plugin_guard_check()
    finally:
        server._traefik_mw_status, server.PLUGIN_GUARD_RETRIES, server.time.sleep = orig_mw_status, orig_retries, orig_sleep
    assert healed is True, 'plugin guard should have auto-disabled broken waf toggle'
    st_after = json.loads((ROOT / 'data/state.json').read_text())
    assert st_after['waf_enabled'] is False and st_after.get('plugin_guard_note'), st_after
    mw_final = yaml.safe_load((ROOT / 'data/dynamic/zz-generated-middlewares.yml').read_text())['http']['middlewares']
    assert 'my-waf' not in mw_final and 'my-waf' not in str(mw_final['global-security']), mw_final
    c, ov = req('GET', '/app/narratorz-traefik-Application/api/overview')
    assert c == 200 and any('自动关闭' in a.get('text', '') for a in ov.get('alerts', [])), ov.get('alerts')
    assert server._plugin_guard_check() is False
check('fnOS upstream scheme selection + WAF plugin failure self-heal', t_fnos_upstream_and_guard)

def t_https_only_dual_and_pq():
    rt = {'id': 'cu-dual1', 'name': 'dualone', 'source': 'custom', 'enabled': True, 'subdomain': 'dualone',
          'domains': ['dual.example.com'], 'path_prefix': '', 'strip_prefix': False,
          'target': 'http://192.0.2.60:8080', 'entrypoints': ['websecure'], 'tls': True, 'priority': 10, 'middlewares': []}
    assert req('POST', '/app/narratorz-traefik-Application/api/routes', body={'route': rt})[0] == 200
    assert req('POST', '/app/narratorz-traefik-Application/api/config', body={'wizard_https_only': 'false'})[0] == 200
    ry_off = yaml.safe_load((ROOT / 'data/dynamic/zz-generated-routes.yml').read_text())['http']['routers']['dualone']
    assert ry_off['entryPoints'] == ['web', 'websecure'], ry_off
    assert 'tls' not in ry_off, ry_off
    rd_off = yaml.safe_load((ROOT / 'data/dynamic/zz-generated-redirect.yml').read_text())
    assert 'http-to-https' not in ((rd_off.get('http') or {}).get('routers') or {}), rd_off
    assert req('POST', '/app/narratorz-traefik-Application/api/config', body={'wizard_https_only': 'true'})[0] == 200
    ry_on = yaml.safe_load((ROOT / 'data/dynamic/zz-generated-routes.yml').read_text())['http']['routers']['dualone']
    assert ry_on['entryPoints'] == ['websecure'] and 'tls' in ry_on, ry_on
    rd_on = yaml.safe_load((ROOT / 'data/dynamic/zz-generated-redirect.yml').read_text())['http']['routers']['http-to-https']
    assert rd_on['priority'] == 10000 and 'redirect-to-https@file' in rd_on['middlewares'], rd_on
    assert req('POST', '/app/narratorz-traefik-Application/api/config', body={'wizard_https_only': 'false', 'wizard_tls_mode': 'acme', 'wizard_acme_email': 'a@example.com'})[0] == 200
    rts_acme = yaml.safe_load((ROOT / 'data/dynamic/zz-generated-routes.yml').read_text())['http']['routers']
    assert rts_acme['dualone']['entryPoints'] == ['web'] and rts_acme['dualone-secure']['entryPoints'] == ['websecure'], rts_acme['dualone']
    assert req('POST', '/app/narratorz-traefik-Application/api/config', body={'wizard_tls_mode': 'selfsigned'})[0] == 200
    assert req('POST', '/app/narratorz-traefik-Application/api/config', body={'tls_min_version': 'VersionTLS12'})[0] == 200
    td = yaml.safe_load((ROOT / 'data/traefik.yaml').read_text())
    assert td['serversTransport']['minVersion'] == 'VersionTLS12', td['serversTransport']
    assert req('POST', '/app/narratorz-traefik-Application/api/config', body={'tls_min_version': 'VersionTLS11'})[0] == 200
    assert req('POST', '/app/narratorz-traefik-Application/api/routes/delete', body={'id': 'cu-dual1'})[0] == 200
check('HTTPS Only off dual proxy / on redirect + PQ transport sync', t_https_only_dual_and_pq)

# ---------- 19. App Center port discovery accuracy ----------
def t_app_port_resolution():
    assert server._LOG_PORT_RE.search(b'Server is running at 0.0.0.0:58080').group(1) == b'58080'
    assert server._LOG_PORT_RE.search(b'Uvicorn running on http://0.0.0.0:8080').group(1) == b'8080'
    old = (server.HOST_APPS, server.APPDATA_ROOTS, server.APP_CENTER_ROOTS, server.containers)
    try:
        base = ROOT / 'porttest'
        apps = base / 'apps' / 'weknora'
        (apps / 'wizard').mkdir(parents=True)
        (apps / 'wizard' / 'config').write_text(json.dumps([
            {'items': [{'field': 'SERVER_PORT', 'initValue': '58080'}]}
        ]), encoding='utf-8')
        adata = base / 'appdata' / 'weknora'
        adata.mkdir(parents=True)
        (adata / 'info.log').write_text('INFO main.go:151 | Server is running at 0.0.0.0:58080\n', encoding='utf-8')
        acenter = base / 'appcenter' / 'weknora'
        (acenter / 'ui').mkdir(parents=True)
        (acenter / 'ui' / 'config').write_text(json.dumps({
            '.url': {'weknora.Application': {'title': 'WeKnora', 'port': '${SERVER_PORT}', 'url': ''}}
        }), encoding='utf-8')
        server.HOST_APPS = base / 'apps'
        server.APPDATA_ROOTS = [base / 'appdata']
        server.APP_CENTER_ROOTS = [base / 'appcenter']
        standalone = {'Names': ['/weknora-app'], 'Image': 'app',
                      'Labels': {'com.docker.compose.project': 'weknora',
                                 'com.docker.compose.project.working_dir': '/vol1/1000/docker/weknora'},
                      'Ports': [{'Type': 'tcp', 'PrivatePort': 8080, 'PublicPort': 18081}],
                      'NetworkSettings': {'Networks': {'weknora': {}}}}
        server.containers = lambda: [standalone]
        assert_eq(server._wizard_port('weknora'), '58080', 'SERVER_PORT wizard field')
        assert_eq(server._log_port('weknora'), '58080', 'Server is running at log')
        assert server._belongs_to_app('weknora-app', standalone, 'weknora') is False

        got = server.installed_apps({'routes': []})['apps'][0]
        assert_eq(got['port'], '58080', 'app port from log/wizard')
        assert_eq(got['container'], '', 'standalone compose must not be attached to fnOS app')
        assert_eq(got['recommended_target'], 'http://host.docker.internal:58080', 'target from correct port')
        saved = server.installed_apps({'routes': [
            {'id': 'app-weknora', 'name': 'weknora', 'source': 'appcenter', 'enabled': True,
             'meta': {'app_id': 'weknora.Application', 'port': '58081'}}
        ]})['apps'][0]
        assert_eq(saved['port'], '58081', 'saved user port must win')
        assert_eq(saved['recommended_target'], 'http://host.docker.internal:58081', 'saved target')
    finally:
        server.HOST_APPS, server.APPDATA_ROOTS, server.APP_CENTER_ROOTS, server.containers = old
check('App Center port discovery: log/wizard, saved port, standalone compose isolation', t_app_port_resolution)
srv.shutdown()
fake_docker.shutdown()
shutil.rmtree(ROOT, ignore_errors=True)
passed = sum(1 for ok, _, _ in results if ok)
print(f'\n===== SUMMARY: {passed}/{len(results)} PASSED =====')
for ok, name, err in results:
    if not ok: print('FAILED:', name, err)
sys.exit(0 if passed == len(results) else 1)
