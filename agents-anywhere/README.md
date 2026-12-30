# Agents Anywhere（飞牛 fnOS 原生应用）

跨设备的开源 Agent 工作台 [Agents Anywhere](https://github.com/anywhere-labs/Agents-Anywhere) v3 的**飞牛原生自托管版本**：不用 Docker，把上游的 Web 工作台、控制面、MeshCall 路由与 PostgreSQL 17 作为本机进程运行在飞牛应用沙箱内，依赖优先复用飞牛应用中心的应用。

- 上游版本：`v3.0.1`（可通过 `AA_VERSION` 重新构建升级）
- 应用包名：`agents-anywhere`
- 运行身份：包用户（`run-as: package`，非 root）
- 管理台：飞牛统一网关 `/app/agents-anywhere`（仅管理员，复用 NAS 登录态）
- 对外服务：`https://<飞牛地址>:18443`（单端口承载 Web + 控制面 API + Mesh WebSocket）

---

## 1. 架构（精简版）

```text
                    ┌──────────────────── 飞牛统一网关（NAS 登录校验）────────────────────┐
                    │  /app/agents-anywhere → unix:app.sock → gateway.py（管理台，标准库）  │
                    └────────────────────────────────────────────────────────────────────┘

  浏览器 / 桌面端 / 手机端 / anywhere-cli
              │  HTTPS / WSS（service_port，默认 18443）
              ▼
        proxy.mjs（Node 内置模块，约 120 行；HTTPS/HTTP + WebSocket Upgrade + 路径分发）
              ├─ /                → web（Next.js standalone，nodejs_v22，127.0.0.1:23000）
              ├─ /api/control/*   → control（FastAPI，python312，127.0.0.1:28787，去掉前缀）
              ├─ /mesh, /mesh/*   → meshcall-router（Go 二进制，127.0.0.1:28765）
              └─ /d/*、/.well-known/*、/healthz、/readyz、/mcp → control

        supervisor.py（python312，标准库）守护：
          gateway / router / control / web / proxy /（可选）connector
          PostgreSQL 17（随包可重定位二进制，127.0.0.1:25432，数据在应用数据目录）
          Redis  → 飞牛应用中心「Redis」应用（默认 127.0.0.1:6379/3，按库隔离）
```

### 上游组件 → 飞牛方案

| 上游组件 | 飞牛方案 | 说明 |
| --- | --- | --- |
| Caddy（HTTPS 入口/路由） | **内置 Node 反向代理 `app/server/proxy.mjs`** | 仅用 `node:http/https/net`，复用 `nodejs_v22`，不打包 Caddy 二进制；自签证书由系统 `openssl` 生成 CA + 服务器证书，管理台可下载 CA |
| web-v3（Next.js） | **飞牛 `nodejs_v22` 运行时** | 构建期产出 Next.js standalone，运行期 `node server.js` |
| server-v3（FastAPI） | **飞牛 `python312` 运行时** | 依赖装到 `control/site-packages`（可重定位），`PYTHONPATH` 启动，无需 venv |
| meshcall-router | **随包静态 Go 二进制 v0.5.3** | 上游 release 资产，SHA-256 校验 |
| PostgreSQL 17 | **随包 theseus-rs 可重定位二进制 17.12.0** | 飞牛没有官方 PostgreSQL 中间件应用；以包用户身份运行、数据在应用数据目录，不碰系统自带 PostgreSQL 15 |
| Redis | **飞牛应用中心 `redis` 应用** | `install_dep_apps` 声明；使用 3 号数据库隔离，连接串可在设置中改 |
| 管理台/统一网关 | **飞牛统一网关 + `gateway.py`** | Unix Socket `app.sock`，校验 `X-Trim-*` Header，写操作要求管理员 |
| anywhere-cli（Connector） | **按需安装**（飞牛 `nodejs_v22` 的 npm） | 不随包分发（依赖解压后约 450MB）；首次启用时安装到数据目录 |

**不包含**：Caddy、FRP/frps（端口预览）、MinIO/S3（云盘）、离线推送。上游对应功能保持关闭，核心对话 / 终端 / 文件 / 审批 / 多 Agent 功能完整。

### 依赖声明（manifest）

```ini
install_dep_apps = redis:nodejs_v22:python312
service_port     = ${wizard_port}
os_min_version   = 1.2.1200
platform         = x86
```

---

## 2. 目录与数据

```text
agents-anywhere/
├── manifest / ICON*.PNG
├── config/{privilege,resource}
├── wizard/{install,config,upgrade,uninstall}
├── cmd/
│   ├── _common.sh              # 路径/运行时定位（TRIM_* 环境变量）
│   ├── main                    # start / stop / restart / status
│   ├── install_init|callback   # 生成初始配置与密钥
│   ├── config_init|callback    # 配置变更后重新生成并重启
│   ├── upgrade_init|callback   # 升级前 pg_dump 备份；升级后刷新配置
│   └── uninstall_init|callback # 停止；按向导 keep/delete 处理应用数据
├── app/
│   ├── server/                 # config_gen.py / supervisor.py / gateway.py / proxy.mjs
│   ├── ui/                     # 统一网关管理台（index.html / app.js / styles.css / images）
│   ├── web/                    # 构建产物：Next.js standalone
│   ├── control/                # 构建产物：aa_control + migrations + site-packages
│   ├── router/                 # 构建产物：meshcall-router
│   └── postgres/               # 构建产物：PostgreSQL 17 可重定位二进制
├── build/build.sh              # 拉取上游 v3.0.1 并构建全部原生产物
└── agents-anywhere.fpk         # 开发者证书签名包（x86_64）
```

运行时目录（全部由 `TRIM_*` 环境变量定位，不硬编码卷）：

| 目录 | 内容 |
| --- | --- |
| `TRIM_PKGETC`（etc） | `state.json`（向导字段）、`secrets.json`（0600，DB/控制面/路由/初始化口令）、`env.json`（0600）、`proxy.json`、`runtime.json` |
| `TRIM_PKGVAR`（var） | `pgdata/`、`pgsock/`、`tls/`（自签 CA 与服务器证书）、`logs/`、`run/`、`backup/`（升级前 pg_dump）、`connector/`（Connector 登录态）、`connector-runtime/`（按需安装的 anywhere-cli） |
| `TRIM_PKGHOME` / `TRIM_PKGTMP` | 应用用户 home / 临时文件 |

内部端口（仅绑定 127.0.0.1）：web 23000、control 28787、router 28765、PostgreSQL 25432。

---

## 3. 安装与首次使用

1. 在飞牛应用中心安装（或 `appcenter-cli install-fpk agents-anywhere.fpk`），按向导填写端口（默认 18443）、TLS 模式等；飞牛会自动准备 `python312` / `nodejs_v22` / `redis` 依赖。
2. 打开飞牛桌面「Agents Anywhere」图标（统一网关 `/app/agents-anywhere`，仅管理员可见）。管理台显示：
   - 工作台 / 服务器地址（`public_url`）
   - 首次初始化口令（`setup_token`）
   - 各组件状态、日志、重启 / 停止按钮
   - 自签根证书下载
3. 打开工作台地址 → 使用初始化口令创建首位管理员账号（`POST /auth/register`，`setup_token` 字段）。
4. 桌面端 / 手机端登录页选择「自定义服务器」，填入工作台地址；`anywhere-cli login --server <工作台地址>` 接入工作节点。
5. 自签模式：把管理台下载的 `agents-anywhere-ca.crt` 安装到访问端信任列表（iOS/Android 需在系统设置中启用完全信任），否则 HTTPS/WSS 会证书告警；也可以在应用设置改用自有证书（`custom`），或前置 Traefik/Lucky 反代后选择 `http` 模式。

### 向导字段

| 字段 | 默认 | 说明 |
| --- | --- | --- |
| `wizard_port` | `18443` | 对外服务端口（内置 Node 反向代理监听；manifest `service_port=${wizard_port}`） |
| `wizard_public_url` | 空 | **唯一权威地址（canonical origin）**；留空自动用本机局域网 IP + 主端口，前置反代时填最终对外的 https 地址。客户端 / Connector 的设备配对身份以此为准 |
| `wizard_extra_origins` | 空 | 额外同步的对端入口（逗号分隔），用于主动推送；动态域名+动态端口首次访问会自动从权威地址拉取，无需枚举 |
| `wizard_allowed_origins` | 空 | 允许跨域的来源模式（逗号分隔，如 `https://*.example.com:*`）；留空表示信任到达服务端口的任意域名+动态端口 |
| `wizard_tls_mode` | `selfsigned` | `selfsigned`（openssl 生成 CA+服务器证书）/ `custom` / `http` |
| `wizard_cert_file` / `wizard_key_file` | 空 | custom 模式的证书与私钥路径（包用户需可读，否则回退自签并告警） |
| `wizard_setup_token` | 空 | 首次初始化口令；留空自动生成（可在管理台查看） |
| `wizard_connector_enable` | `false` | 启用本机 Connector 工作节点（首次启动按需 npm 安装 anywhere-cli） |
| `wizard_redis_url` | `redis://127.0.0.1:6379/3` | Redis 连接串（复用飞牛 Redis 应用，按库隔离） |

### 多入口访问与状态统一

本应用**只监听一个动态端口**（`wizard_port`，manifest `service_port=${wizard_port}`）。前置反向代理（飞牛 Traefik、Lucky 或 Nginx）把**任意域名 + 任意动态端口**转发到这一个端口即可，代理通过 `Host` / `X-Forwarded-Host` / `X-Forwarded-Proto` / `Origin` 识别真实入口，无需在应用里枚举端口或域名。核心状态统一由三件事保证：

1. **跨 origin 会话与客户端身份同步（不跳转）**：浏览器 IndexedDB（`aa-v3-vault`）按 origin 隔离，`proxy.mjs` 在页面注入轻量同步脚本：在任一入口登录后签发 30 秒一次性 ticket（经控制面 `/auth/me` 校验 token、一次性消费），其它允许入口把同一 `accessToken` / `refreshToken` / `loginEpoch` 写入 `account_sessions`，并复制 `meta.client_identity`（clientId 与 X25519 密钥对）。**地址栏保持原域名/端口**，各入口共享登录态与浏览器客户端身份，配对统一；服务端登出后其它入口下次加载检测 401 并清除本地会话。
2. **客户端设备身份**：`wizard_public_url` 是唯一权威地址。桌面端 / 手机端 / `anywhere-cli` 请始终填它 —— 上游 Connector 的 `device_id` 是按 `(server_url, user_id)` 生成的，换 server URL 会被识别为新设备。
3. **动态跨域放行**：`proxy.mjs` 统一处理 CORS 预检与响应头；`wizard_allowed_origins` 留空时信任所有到达服务端口的来源（信任边界是 NAS 端口与前置反代），填写 `https://*.example.com:*` 这类模式时仅放行匹配来源；内部接口（`/api/control/internal/*`、`/internal/*`）始终 404。

第 1 条的同步同时覆盖**动态域名+动态端口首次访问**：新入口加载时通过隐藏 iframe 从权威地址拉取会话，地址栏保持不变、无需重新登录。前置反代需透传 `Host` / `X-Forwarded-Host` / `X-Forwarded-Proto` / `Origin`，WebSocket（`/mesh`）与 SSE 关闭缓冲；TLS 终止在反代层时应用设置选 `http` 模式。

- **动态 WS 地址**：`/api/control/auth/router-token` 返回的 `router_url` 由代理按当前请求的真实 origin 重写为 `wss(s)://<当前域名>:<动态端口>/mesh`，因此浏览器从任意域名+动态端口打开工作台都能连上 MeshCall，不会出现 `Could not load devices / Connection was lost`。
- **自签模式动态证书**：代理按 SNI 用本地 CA 为任意动态域名即时签发 SAN 叶子证书（缓存于 `var/tls/sni/`）。客户端只需安装一次管理台下载的 `agents-anywhere-ca.crt`；若前置反代已用可信 CA 终止 TLS，本应用请选 `http` 模式以避免自签证书链问题。
- **Node.js 证书信任**：`env.json` 已为随应用的 Node 进程设置 `NODE_EXTRA_CA_CERTS=<var/tls/ca.crt>` 与 `NODE_USE_SYSTEM_CA=1`，避免 `unable to verify the first certificate`。在 NAS 或另一台机器上自行运行 `anywhere-cli` 连接自签实例时，同样需要安装 CA 并加 `NODE_USE_SYSTEM_CA=1 anywhere-cli login --server <地址>`（或 `NODE_EXTRA_CA_CERTS=<ca.crt>`）。

### 本机 Connector（可选）

开启后，监督器首次启动会用 `/var/apps/nodejs_v22/target/bin/npm` 把 `anywhere-cli@3.0.1` 安装到 `$TRIM_PKGVAR/connector-runtime`（默认使用 npmmirror，可用 `AA_NPM_REGISTRY` 覆盖），然后运行 `anywhere-cli serve`；安装不阻塞核心服务启动。登录需在 NAS 上执行：

```bash
NODE=/var/apps/nodejs_v22/target/bin/node
CLI="$TRIM_PKGVAR/connector-runtime/node_modules/anywhere-cli/bin/anywhere-cli.mjs"
AA_CONNECTOR_DATA_DIR="$TRIM_PKGVAR/connector" $NODE "$CLI" login --server <工作台地址>
```

本机还需安装并登录具体编码 Agent（如 DeepSeek Harness、Claude Code、Codex 等）。Connector 日志在管理台「connector」。

---

## 4. 构建与打包

环境：Debian 12（fnOS 同源）、`node >= 22.5`（含 corepack，可用飞牛 `nodejs_v22`）、`python3.12`（含 pip，可用飞牛 `python312`）、curl/tar/sha256sum。构建只依赖上游源码与官方 release 资产，不构建 Docker 镜像。

```bash
# 1) 构建原生产物到 app/（首次约 10 分钟，缓存位于 build/.cache、build/.work）
bash agents-anywhere/build/build.sh amd64      # 或 arm64

# 2) 打包并签名（使用本机 fnpack 开发者证书）
fnpack build --directory agents-anywhere       # 产物 agents-anywhere.fpk（当前目录），移入 agents-anywhere/
```

构建脚本固定版本（可用环境变量覆盖）：`AA_VERSION=3.0.1`、`MESHCALL_VERSION=0.5.3`、`PG_VERSION=17.12.0`；pip 默认走清华镜像（`PIP_INDEX_URL` 可覆盖）。`app/` 下的构建产物与 `*.fpk` 均不入库。

**CI 自动打包发布**：推送 `agents-anywhere/**` 到 `main`，或在 Actions 手动触发 [`build-agents-anywhere.yml`](../../.github/workflows/build-agents-anywhere.yml)。工作流在 Ubuntu 22.04（glibc 2.35，兼容飞牛 Debian 12）上安装 Node.js 22 / Python 3.12 / fnpack 1.3.4，执行 `build/build.sh` 与 `fnpack build`，把 `agents-anywhere.fpk` 上传到固定 tag `vagents-anywhere-<version>` 的 Release，并回填 `fnpack.json` 的 `size` / `download_url`。若仓库 Secrets 配置了 `FNPACK_KEY` 与 `FNPACK_CRT`，则产出正式签名包；否则回退 `--nosign` 调试包。

升级上游：修改 `AA_VERSION`（或对应版本变量）→ 重跑构建脚本 → `fnpack build` → 更新 `manifest` / `fnpack.json` 的版本、大小与下载地址。

---

## 5. 已验证内容（本机 fnOS 环境实测）

在飞牛主机（Debian 12、`python312` 3.12.4、`nodejs_v22` 22.24）上以 `TRIM_*` 临时目录跑通：

- `install_callback` 生成配置/密钥；`cmd/main start` 约 15 秒内就绪：PostgreSQL 17 初始化 → Alembic 迁移到 `v3_15` → openssl 生成自签 CA+证书 → gateway/router/control/web/proxy 全部运行。
- `https://127.0.0.1:18443/healthz` 200、`/api/control/readyz` 200（postgres/redis/meshcall_routers 均为 true）、工作台首页 200（`<title>Agents Anywhere</title>`），用管理台下载的 CA 做 `curl --cacert` 校验通过。
- 路由：`/api/control/internal/*` 与 `/internal/*` 返回 404；`/mesh` 返回 426（到达 MeshCall 路由的 WebSocket 校验）；`/mesh/v1/call` 返回 router 的 `method_not_found`；`/mesh` WebSocket Upgrade 返回 101。
- TLS 模式：`selfsigned`（CA 校验 200）→ `custom`（自有证书 200）→ `http`（200）→ 恢复 `selfsigned`（200），均由 `config_callback` 自动重启生效。
- 统一网关管理台（Unix Socket）：状态 JSON 显示 7 个组件 running、日志读取（proxy 日志）、CA 下载且与 `var/tls/ca.crt` 一致；无 `X-Trim-Userid` 返回 403，非管理员 POST 返回 403。
- 首次管理员初始化：错误 `setup_token` 返回 401，正确口令返回 200 且 `needs_bootstrap` 变为 false。
- 管理台「重启应用」、`upgrade_init` 的 pg_dump 备份、`config_callback` 改端口、`cmd/main stop` 后 `status` 返回 3、`uninstall_callback` keep/delete 均验证。
- 本机 Connector 按需安装：启用后监督器在后台用 `nodejs_v22` 的 npm 安装 `anywhere-cli@3.0.1`，日志出现 `connector ready`，管理台 8 个组件全部 running。
- `fnpack build` 签名成功（`META-INF/signature.json` RSA-SHA256）。

未在本机实测：真实飞牛应用中心安装流程（`appcenter-cli` 需登录）、Connector 完整设备登录流程（需 AA 账号）、ARM64 构建产物。

---

## 6. 已知限制

- **平台**：当前签名包为 `x86`（x86_64）。`build/build.sh arm64` 支持交叉构建（Python 依赖按 manylinux2014_aarch64 下载、其余二进制取 arm64 资产），但尚未在 ARM 设备验证。
- **不包含云盘对象存储（S3/MinIO）**：上游云盘上传、短链下载与设备间文件转存不可用（控制面 `drive=False`）；文件浏览/终端/审批/会话不受影响。
- **不包含端口预览（FRP 泛域名）**：`AA_CONTROL_PREVIEW_ENABLED=false`，无 frps、无泛域名证书逻辑。
- **不包含离线推送配置**：Web Push VAPID / JPush / APNs 环境变量留空，行为与上游未配置时一致（仅在线实时连接）。
- **反向代理为自实现**：`proxy.mjs` 覆盖上游 Caddyfile 的全部路径规则（含 SSE 不压缩直通、WebSocket Upgrade、`.well-known` 重写、内部接口 404），但不含 Caddy 的自动 ACME 与 HTTP/3；公网 HTTPS 请用自有证书或前置飞牛 Traefik/Lucky 反代。
- **自有证书**：custom 模式的证书/私钥必须位于包用户可读的路径；不可读时自动回退自签并在管理台告警。
- **Connector 按需安装需要 NAS 可访问 npm 镜像**；未启用时不会发起任何外部安装请求。安装后的 `anywhere-cli` 及其依赖约 508MB，位于应用数据目录。
- **内部端口固定**：23000 / 28787 / 28765 / 25432 绑定 127.0.0.1；若被其他进程占用会启动失败（日志可见）。对外端口可通过向导修改。
- **浏览器多入口共享依赖本应用的 ticket 同步脚本**：升级上游 web-v3 时需留意其 IndexedDB 结构（`aa-v3-vault` / `account_sessions` / `meta.client_identity`）是否变化；桌面端与 Connector 仍需固定 `wizard_public_url` 作为唯一 server_url。
- **管理台与工作台是两个入口**：飞牛图标打开的是统一网关管理台（仅管理员）；工作台/客户端使用 `public_url` 端口。工作台本身按上游自带账号体系登录，不复用 NAS 会话。

## 7. 安全边界

- 全应用以 `run-as: package` 运行，不使用 root、不挂 Docker Socket、不声明任何开放 API Scope。
- 内部服务只监听 127.0.0.1；对外仅 `proxy.mjs` 的 `service_port`，以及统一网关的 Unix Socket（仅包用户可写）。
- 统一网关管理台所有 API 要求 `X-Trim-Userid`；重启/停止要求 `X-Trim-Isadmin=true`。身份只信任飞牛网关注入的 Header。
- `secrets.json` / `env.json` / `state.json` / `proxy.json` 权限 0600；数据库、Redis、路由凭据随机生成且不入库。
- 控制面 CORS 只允许 `public_url` 单源，不启用通配符；`AA_CONTROL_REGISTRATION_OPEN=false`，首位管理员必须凭初始化口令注册。
- 内部接口（`/api/control/internal/*`、`/internal/*`）由反向代理直接 404，不对外暴露。