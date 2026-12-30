#!/bin/bash
# 公共环境定位，供 cmd/* 脚本 source（不要直接执行）。
export PATH="/var/apps/python312/target/bin:/var/apps/nodejs_v22/target/bin:${PATH:-/usr/bin:/bin}"

APP_DIR=""
for cand in "/var/apps/agents-anywhere" "${TRIM_APPDEST:-}" "/usr/local/apps/@appcenter/agents-anywhere"; do
    [ -n "$cand" ] && [ -d "$cand" ] && { APP_DIR="$cand"; break; }
done
[ -z "$APP_DIR" ] && APP_DIR="${TRIM_APPDEST:-/var/apps/agents-anywhere}"

RUNTIME_DIR="$APP_DIR/target"
[ -d "$RUNTIME_DIR" ] || RUNTIME_DIR="$APP_DIR"

# app.tgz 解包后内容铺在应用根（server/ ui/ web/ control/ ...），仓库源码里在 app/ 下
SERVER_ROOT=""
for cand in "$RUNTIME_DIR/server" "$APP_DIR/server" "$APP_DIR/app/server"; do
    [ -f "$cand/config_gen.py" ] && { SERVER_ROOT="$cand"; break; }
done
[ -z "$SERVER_ROOT" ] && SERVER_ROOT="$RUNTIME_DIR/server"
ROOT_DIR="$(dirname "$SERVER_ROOT")"

PY="/var/apps/python312/target/bin/python3"
[ -x "$PY" ] || PY="$(command -v python3)"
NODE="/var/apps/nodejs_v22/target/bin/node"

ETC="${TRIM_PKGETC:-$ROOT_DIR/etc}"
VAR="${TRIM_PKGVAR:-$ROOT_DIR/var}"
TMP="${TRIM_PKGTMP:-$ROOT_DIR/tmp}"
HOME_DIR="${TRIM_PKGHOME:-$ROOT_DIR/home}"
APPDEST="${TRIM_APPDEST:-$ROOT_DIR}"

export TRIM_APPDEST="$APPDEST" TRIM_PKGETC="$ETC" TRIM_PKGVAR="$VAR" TRIM_PKGTMP="$TMP" TRIM_PKGHOME="$HOME_DIR"
export TRIM_SERVER_ROOT="$SERVER_ROOT" TRIM_APP_ROOT="$ROOT_DIR"
SOCKET="$APPDEST/app.sock"

mkdir -p "$ETC" "$VAR/logs" "$VAR/run" "$VAR/pgsock" "$TMP" "$HOME_DIR" 2>/dev/null
chmod 700 "$VAR/pgsock" 2>/dev/null

log() {
    echo "[$(date '+%F %T')] $*"
    echo "[$(date '+%F %T')] $*" >>"$VAR/logs/lifecycle.log" 2>/dev/null
    return 0
}
