#!/usr/bin/env bash
# 构建 Agents Anywhere 飞牛应用的原生运行产物到 app/。
#
# 用法：
#   bash agents-anywhere/build/build.sh [amd64|arm64]
#
# 说明：
#   - 不产出 Docker 镜像；所有产物都是本机可直接运行的二进制 / 静态资源 / Python 依赖。
#   - 飞牛应用中心依赖（manifest 的 install_dep_apps）：
#       nodejs_v22  → Web 工作台（Next.js standalone）与按需安装的 anywhere-cli（Connector）
#       python312   → 控制面（FastAPI）与管理台/监督器（标准库脚本）
#       redis       → 控制面缓存/事件总线（默认 127.0.0.1:6379/3）
#   - 随包自带的原生二进制：meshcall-router（Go）、PostgreSQL 17（可重定位构建）。
#   - 对外 HTTPS/路由由 app/server/proxy.mjs（Node 内置模块）承担，不打包 Caddy/FRP/MinIO。
#   - 本机 Connector（anywhere-cli）不随包分发：首次在向导中开启时由监督器用 nodejs_v22 的 npm 安装到应用数据目录（避免 ~450MB 依赖进入 fpk）。
#
# 依赖：bash、curl、tar、sha256sum、node >= 22.5（含 corepack）、python3.12（含 pip）。
set -euo pipefail

APP_DIR="$(cd "$(dirname "$0")/.." && pwd)"
ARCH="${1:-amd64}"
case "$ARCH" in
  amd64) PG_ARCH="x86_64"; BIN_ARCH="amd64"; PIP_PLATFORM="manylinux2014_x86_64" ;;
  arm64) PG_ARCH="aarch64"; BIN_ARCH="arm64"; PIP_PLATFORM="manylinux2014_aarch64" ;;
  *) echo "unsupported arch: $ARCH (use amd64 or arm64)" >&2; exit 2 ;;
esac

AA_VERSION="${AA_VERSION:-3.0.1}"
MESHCALL_VERSION="${MESHCALL_VERSION:-0.5.3}"
PG_VERSION="${PG_VERSION:-17.12.0}"
CLI_VERSION="${CLI_VERSION:-$AA_VERSION}"

if [ -x /var/apps/nodejs_v22/target/bin/node ]; then
  export PATH="/var/apps/nodejs_v22/target/bin:$PATH"
fi
if [ -x /var/apps/python312/target/bin/python3 ]; then
  PY="/var/apps/python312/target/bin/python3"
else
  PY="${PYTHON:-python3.12}"
fi
command -v node >/dev/null 2>&1 || { echo "node >= 22.5 is required" >&2; exit 1; }
node -e 'const [a,b]=process.versions.node.split(".").map(Number); process.exit(a>22||(a===22&&b>=5)?0:1)' || { echo "node >= 22.5 is required (got $(node -v))" >&2; exit 1; }
command -v "$PY" >/dev/null 2>&1 || { echo "python3.12 is required" >&2; exit 1; }

WORK="${WORK:-$APP_DIR/build/.work}"
CACHE="${CACHE:-$APP_DIR/build/.cache}"
mkdir -p "$WORK" "$CACHE" "$CACHE/home" "$CACHE/home/.cache"
# 构建工具的全局缓存（yarn / corepack / pip）默认落在 HOME，这里统一指到可写的构建缓存目录
export HOME="$CACHE/home"
export XDG_CACHE_HOME="$CACHE/home/.cache"
export NPM_CONFIG_CACHE="$CACHE/npm-cache"
mkdir -p "$NPM_CONFIG_CACHE"
mkdir -p "$APP_DIR/app/control" "$APP_DIR/app/router" "$APP_DIR/app/postgres"

clean_dir() {
  "$PY" - "$1" <<'PY'
import shutil, sys
shutil.rmtree(sys.argv[1], ignore_errors=True)
PY
}

fetch() { # fetch <url> <dest>
  local url="$1" dest="$2"
  if [ ! -s "$dest" ]; then
    echo "==> download $url"
    curl -fsSL --retry 3 -o "$dest.part" "$url"
    mv "$dest.part" "$dest"
  fi
}

# ---------- 1. 上游源码（固定 tag） ----------
SRC="$WORK/Agents-Anywhere-$AA_VERSION"
if [ ! -d "$SRC/web-v3" ]; then
  TAR="$CACHE/Agents-Anywhere-$AA_VERSION.tar.gz"
  fetch "https://github.com/anywhere-labs/Agents-Anywhere/archive/refs/tags/v$AA_VERSION.tar.gz" "$TAR"
  clean_dir "$WORK/extract"
  mkdir -p "$WORK/extract"
  tar -xzf "$TAR" -C "$WORK/extract"
  mv "$WORK/extract/Agents-Anywhere-$AA_VERSION" "$SRC"
fi

# ---------- 2. Web 工作台（Next.js standalone） ----------
echo "==> build web-v3 ($AA_VERSION)"
(
  cd "$SRC/web-v3"
  mkdir -p "$CACHE/home" "$CACHE/corepack" "$CACHE/yarn-web" "$CACHE/yarn-global"
  export HOME="$CACHE/home"
  export XDG_CACHE_HOME="$CACHE/home/.cache"
  export COREPACK_ENABLE_DOWNLOAD_PROMPT=0
  export COREPACK_HOME="$CACHE/corepack"
  export YARN_CACHE_FOLDER="$CACHE/yarn-web"
  export YARN_GLOBAL_FOLDER="$CACHE/yarn-global"
  export NEXT_TELEMETRY_DISABLED=1
  export NEXT_PUBLIC_AA_CONTROL_URL=/api/control
  corepack yarn install --no-immutable
  # 前置反代可能把页面请求直接转到 web:23000 而绕过 proxy.mjs；
  # 在根布局 <head> 注入代理提供的 /__aa/sync/bootstrap.js，保证任何入口都执行跨 origin 同步。
  "$PY" - "$SRC/web-v3/app/layout.tsx" <<'PY'
import sys
from pathlib import Path
p = Path(sys.argv[1])
s = p.read_text(encoding="utf-8")
loader = '<script dangerouslySetInnerHTML={{ __html: "var s=document.createElement(\'script\');s.src=\'/__aa/sync/bootstrap.js\';s.defer=true;document.head.appendChild(s);" }} />'
if 'bootstrap.js' not in s and '<head>' in s:
    s = s.replace('<head>', '<head>\n        {!IS_MOBILE_EMBED && ' + loader + '}', 1)
    p.write_text(s, encoding="utf-8")
    print("injected sync bootstrap loader into root layout")
PY
  corepack yarn build
)
clean_dir "$APP_DIR/app/web"
mkdir -p "$APP_DIR/app/web/.next"
"$PY" - "$APP_DIR/app/web" <<'PY'
import shutil, sys
shutil.rmtree(sys.argv[1], ignore_errors=True)
PY
cp -a "$SRC/web-v3/.next/standalone/." "$APP_DIR/app/web/"
cp -a "$SRC/web-v3/.next/static" "$APP_DIR/app/web/.next/static"
cp -a "$SRC/web-v3/public" "$APP_DIR/app/web/public"
# 前置反代可能把 / 直接转到 web:23000 而绕过 proxy.mjs；在 Next.js HTML shell 中嵌入同步脚本，
# 无论页面由 proxy 还是 web 直接返回，都能加载 /__aa/sync/bootstrap.js 完成跨 origin 状态同步。
"$PY" - "$APP_DIR/app/web/.next/server/app" <<'PY'
import sys
from pathlib import Path
tag = '<script src="/__aa/sync/bootstrap.js" defer></script>'
root = Path(sys.argv[1])
count = 0
for page in root.rglob("*.html"):
    text = page.read_text(encoding="utf-8")
    if tag in text or "<head" not in text:
        continue
    idx = text.index(">") + 1
    page.write_text(text[:idx] + tag + text[idx:], encoding="utf-8")
    count += 1
print("injected bootstrap into", count, "html shells")
PY
[ -f "$APP_DIR/app/web/server.js" ] || { echo "web standalone missing server.js" >&2; exit 1; }

# ---------- 3. 控制面（Python 3.12 依赖装到可重定位目录） ----------
echo "==> build control-plane ($AA_VERSION)"
CTRL="$APP_DIR/app/control"
clean_dir "$CTRL/site-packages"
mkdir -p "$CTRL/site-packages"
REQ="$WORK/requirements.txt"
"$PY" - "$SRC/server-v3/pyproject.toml" "$REQ" <<'PY'
import sys, tomllib
with open(sys.argv[1], "rb") as fh:
    data = tomllib.load(fh)
deps = data["project"]["dependencies"]
with open(sys.argv[2], "w", encoding="utf-8") as fh:
    fh.write("\n".join(deps) + "\n")
PY
PIP_INDEX="${PIP_INDEX_URL:-https://pypi.tuna.tsinghua.edu.cn/simple}"
PIP_ARGS=(install --disable-pip-version-check --no-compile --upgrade --index-url "$PIP_INDEX" --target "$CTRL/site-packages" -r "$REQ")
HOST_ARCH="$(uname -m)"
if [ "$PG_ARCH" != "$HOST_ARCH" ]; then
  PIP_ARGS+=(--platform "$PIP_PLATFORM" --python-version 3.12 --implementation cp --abi cp312 --only-binary=:all:)
fi
"$PY" -m pip "${PIP_ARGS[@]}"
clean_dir "$CTRL/aa_control"
clean_dir "$CTRL/migrations"
cp -a "$SRC/server-v3/aa_control" "$CTRL/aa_control"
cp -a "$SRC/server-v3/migrations" "$CTRL/migrations"
cp -a "$SRC/server-v3/alembic.ini" "$CTRL/alembic.ini"

# ---------- 4. MeshCall Router（Go 静态二进制） ----------
echo "==> meshcall-router $MESHCALL_VERSION"
RTAR="meshcall-router_${MESHCALL_VERSION}_linux_${BIN_ARCH}.tar.gz"
fetch "https://github.com/t4wefan/meshcall/releases/download/v${MESHCALL_VERSION}/${RTAR}" "$CACHE/$RTAR"
fetch "https://github.com/t4wefan/meshcall/releases/download/v${MESHCALL_VERSION}/checksums.txt" "$CACHE/meshcall-checksums-${MESHCALL_VERSION}.txt"
( cd "$CACHE" && grep "  ${RTAR}\$" "meshcall-checksums-${MESHCALL_VERSION}.txt" | sha256sum -c - )
clean_dir "$APP_DIR/app/router"
mkdir -p "$APP_DIR/app/router"
tar -xzf "$CACHE/$RTAR" -C "$APP_DIR/app/router" meshcall-router
chmod +x "$APP_DIR/app/router/meshcall-router"

# ---------- 5. PostgreSQL 17（theseus-rs 可重定位构建，随包运行） ----------
echo "==> PostgreSQL $PG_VERSION"
PTAR="postgresql-${PG_VERSION}-${PG_ARCH}-unknown-linux-gnu.tar.gz"
fetch "https://github.com/theseus-rs/postgresql-binaries/releases/download/${PG_VERSION}/${PTAR}" "$CACHE/$PTAR"
fetch "https://github.com/theseus-rs/postgresql-binaries/releases/download/${PG_VERSION}/${PTAR}.sha256" "$CACHE/$PTAR.sha256"
EXPECTED="$(awk '{print $1}' "$CACHE/$PTAR.sha256")"
ACTUAL="$(sha256sum "$CACHE/$PTAR" | awk '{print $1}')"
[ -n "$EXPECTED" ] && [ "$EXPECTED" = "$ACTUAL" ] || { echo "postgresql checksum mismatch" >&2; exit 1; }
clean_dir "$WORK/pg-$PG_ARCH"
mkdir -p "$WORK/pg-$PG_ARCH"
tar -xzf "$CACHE/$PTAR" -C "$WORK/pg-$PG_ARCH"
PG_TOP="$(find "$WORK/pg-$PG_ARCH" -mindepth 1 -maxdepth 1 -type d | head -n 1)"
[ -n "$PG_TOP" ] || { echo "postgresql tarball layout unexpected" >&2; exit 1; }
clean_dir "$APP_DIR/app/postgres"
mkdir -p "$APP_DIR/app/postgres"
cp -a "$PG_TOP/." "$APP_DIR/app/postgres/"
chmod +x "$APP_DIR/app/postgres/bin/"* 2>/dev/null || true
# 运行期不需要头文件、文档与静态库，裁掉以减小 fpk 体积
"$PY" - "$APP_DIR/app/postgres" <<'PY'
import glob, os, shutil, sys
root = sys.argv[1]
for rel in ("include", "dependency-notices", "share/doc", "share/man"):
    shutil.rmtree(os.path.join(root, rel), ignore_errors=True)
for pattern in ("lib/*.a", "lib/*.o"):
    for path in glob.glob(os.path.join(root, pattern)):
        try:
            os.unlink(path)
        except OSError:
            pass
PY
for b in postgres initdb pg_ctl pg_isready psql createdb pg_dump; do
  [ -x "$APP_DIR/app/postgres/bin/$b" ] || { echo "postgresql binary missing: $b" >&2; exit 1; }
done

# ---------- 7. 本机 Connector 不随包分发 ----------
# anywhere-cli 及其依赖（@anthropic-ai/claude-agent-sdk 等）解压后约 450MB，且仅在用户启用
# 「本机工作节点」时才需要。监督器在首次启用时用飞牛 nodejs_v22 的 npm 安装 anywhere-cli@${CLI_VERSION}
# 到应用数据目录（\$TRIM_PKGVAR/connector-runtime），版本号记录在 BUILD_INFO.json。
echo "==> anywhere-cli $CLI_VERSION will be installed on demand by supervisor"

# ---------- 8. 构建信息 ----------
cat >"$APP_DIR/app/BUILD_INFO.json" <<EOF
{
  "app": "agents-anywhere",
  "arch": "$ARCH",
  "upstream": "anywhere-labs/Agents-Anywhere",
  "upstream_version": "$AA_VERSION",
  "meshcall_router": "$MESHCALL_VERSION",
  "postgresql": "$PG_VERSION",
  "anywhere_cli": "$CLI_VERSION",
  "built_at": "$(date -u '+%Y-%m-%dT%H:%M:%SZ')"
}
EOF

echo "==> done: $APP_DIR/app"
du -sh "$APP_DIR/app"/* 2>/dev/null | sort -h
