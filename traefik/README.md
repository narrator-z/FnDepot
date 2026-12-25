# Traefik（fnOS 统一网关）

飞牛 fnOS 通用版 Traefik 应用：自带统一网关管理界面，自动读取飞牛主入口与证书中心，支持 App Center 全卷应用发现、Docker 标签/文件双模式反代、别名域名、全局中间件链、TCP 透传与 ACME。

> 设计参考成熟部署 `/vol1/1000/docker/traefik-proxy`，已把个性化域名/证书/公网 IP 抽象为通用模板与可导入转换器，适配任意飞牛用户。

## v2.3 核心特性

- **统一路由总览**：App Center、Docker 文件路由、Docker 标签路由、自定义外部 URL、TCP 透传、飞牛主页与泛域名全部汇总在总览页，按「已代理 / 未加载」显示真实生效状态，支持名称/域名/目标筛选。
- **App Center 全卷应用**：只读扫描所有已挂载卷（`/vol1`、`/vol2`、`/vol3`、`/usr/local/apps`）的 `@appcenter/*/ui/config` 与 `/var/apps`，通过 `<app>/var` 符号链接解析真实数据卷，按「字面量端口 → 应用运行配置 → 运行日志 → wizard 实际值 → compose/容器端口」顺序解析真实访问端口；支持搜索筛选、一键开关子域名代理与复制建议/别名 URL。
- **Docker 双模式发现**：
  - 容器打 `traefik.enable=true` + `traefik.http.routers.*.rule` 标签的，由 Traefik Docker provider 直接接管；总览页显示「Docker 标签 / 已代理」徽章与标签规则，同名文件路由自动隐藏避免重复。
  - 未打标签容器可通过 SPA 生成文件路由；统一走 `trim-default` 网络（同网络容器名 + 内部端口直连，其余 `host.docker.internal` + 发布端口）。
- **URL 总是带端口与别名**：总览、服务目录、App Center 建议 URL、自定义反代列表中的链接均带 Traefik HTTPS 入口端口（如 `:50443`），并按基础域名展开别名域名（如 `git.example.com → git.example.org`），提供主/别名一键复制。
- **全局中间件链**：生成器输出 `global-security`（避免与用户 `middlewares.yml` 的 `secure-headers` 重名冲突），默认应用到所有 HTTP 路由，包含响应头/CORS、`xff2realip`（xff-fix 插件）、`my-waf`（Coraza WAF 插件）、`strip-xff`（全局清除 `X-Forwarded-For`，后端报 `invalid_remote_addr` 时启用）。逐路由只需在中间件勾选中取消 `global-security` 即可退出全局组，或追加 BasicAuth / 命名预设；`strip-xff` 仅在全局设置，不再逐路由重复。
- **更新不丢配置**：基础域名允许暂时留空，生成器仍产出可启动的最小配置；安装/升级回调会修复被 fnOS 改写的 `/data` 挂载并重建容器，控制服务启动时再次自检挂载，避免更新后"配置显示为空、管理 API 不可用"。
- **别名域名全覆盖**：与基础域名同级的别名作为等价替代域名，自动展开到所有路由、飞牛主页、泛域名、Dashboard 与 TCP `HostSNI`，路径前缀规则用括号保证优先级正确。
- **TLS 最低版本可选**：入口页下拉选择 TLS 1.0 / 1.1 / 1.2 / 1.3，默认 `VersionTLS11`；曲线沿用后量子优先列表。
- **远程 Dashboard**：访问地址带实际 HTTPS 入口端口（如 `https://traefik.example.com:50443/dashboard`）；路由覆盖 `/dashboard` 与 `/api`，根路径 `/` 自动 301 跳转 `/dashboard/`，别名域名同样生效；密码哈希由 Python `crypt` 生成 bcrypt（不依赖容器内 `openssl`）。

## 交互与界面

- **首页复制按钮**：`navigator.clipboard` 不可用时回退 `execCommand("copy")`，并始终给出可见反馈。
- **自定义反代**：新增/编辑/删除/启停；编辑回填名称、子域名、URL、路径前缀、中间件与自签后端选项；后端入口防护误判私网 IP 时勾选全局 `strip-xff`。
- **顶部操作**：刷新按钮带「刷新中…」反馈并防重复点击；新增「重启 Traefik」按钮（确认后热重启 Traefik 容器，用于插件重新加载）。
- **筛选与布局**：总览、App Center、Docker 列表均有实时筛选框；Docker 标签路由、已停止容器、只读目录页状态清晰标注。
- **App Center 单入口**：只保留 traefik.Application 一个入口，移除多余「服务目录」入口。
- **编辑防重复**：App Center、Docker、自定义反代保存时携带 replace_id，编辑是替换原路由而非新增，避免新旧两条并存；Docker 容器映射按 com.docker.compose.project 选择。
- **布局与跳转**：修复复选框/选项布局；所有 URL 显示为可点击链接（目标新窗口），并保留复制按钮；App Center、自定义反代提供「打开」按钮。
- **应用标识**：更新应用 Logo（包内 ICON.PNG / ICON_256.PNG 与界面 logo.png）；应用元数据补充作者 Traefik Labs 与官方文档 https://doc.traefik.io/traefik/，侧栏展示作者与文档链接。
- **宿主桥保护**：独立浏览器打开时「飞牛应用设置」不再抛错，给出可读提示。

## 端口与容器

| 容器 | 端口 | 说明 |
|---|---|---|
| `traefik` | `${http_port:-80}:80`、`${https_port:-443}:443` | 数据面入口，向导可改；`8080` 仅容器内用于 `ping` 与 `/api/rawdata`，不发布 |
| `traefik-ui` | 仅 `${TRIM_APPDEST}/app.sock` | 统一网关控制面，提供 SPA 与 REST API；只读挂载各卷 `@appcenter`、`@appdata`、`/var/apps` 与 4 份 `/usr/trim/etc/*.conf` |

网络：`traefik`（bridge）+ `trim-default`（external）+ `host.docker.internal:host-gateway`（反代飞牛本机服务）。

## 安装向导

| 字段 | 默认值 | 说明 |
|---|---|---|
| HTTP / HTTPS 入口端口 | 80 / 443 | 飞牛主入口通常 5666/5667（或 16666/56667），80/443 一般空闲；冲突会在 SPA 预检提示 |
| 基础域名（必填） | - | 如 `example.com`，用于飞牛主页、Dashboard、通配与路由 Host 匹配 |
| 别名域名 | 空 | 逗号分隔；与基础域名同级的别名作为替代域名，自动展开到所有路由/主页/泛域名/Dashboard/TCP SNI |
| TLS 最低版本 | VersionTLS11 | 可选 TLS 1.0 / 1.1 / 1.2 / 1.3 |
| 飞牛系统 HTTP / HTTPS 主入口端口 | 5666 / 5667 | 安装时优先从系统配置读取实际值，用于反代飞牛主页 |
| TLS 模式 | 飞牛证书中心直挂 | fnos / custom / acme / selfsigned 四种 |
| 飞牛证书挂载根目录 | `/usr/trim/var/trim_connect/ssls` | 只读挂载到容器 `/cert`；私钥不复制到数据目录 |
| HTTPS Only / 远程 Dashboard | 开 / 关 | 远程 Dashboard 需在「中间件」页设置账号密码 |
| 卸载数据选项 | 保留 | keep / delete |

## 配置生成与数据

```text
安装向导 / SPA 表单 / 参考导入
  -> 环境变量 / 数据目录 state.json（唯一真相）
  -> cmd/generate_config.py（校验 + 备份 + 原子写）
  -> 数据目录 dynamic/zz-generated-*.yml
  -> Traefik file provider watch=true 热加载
  -> Traefik /api/rawdata 回读验证
```

生成文件：`zz-generated-fnos.yml`、`zz-generated-redirect.yml`、`zz-generated-middlewares.yml`、`zz-generated-tls.yml`、`zz-generated-dashboard.yml`、`zz-generated-routes.yml`、`zz-generated-tcp.yml`、`zz-generated-wildcard.yml`。
升级保留 `state.json`、`external-service.yml`、`middlewares.yml` 与 `certificates/`；生成器会跳过外部动态文件中已定义的 `basic-auth` / `insecure-skip` / `secure-headers`，避免 Traefik 刷 `already configured, skipping` 告警。控制服务按文件 stat 缓存日志端口扫描并吞掉客户端断连的 `BrokenPipeError`，日志不再反复刷异常栈。

## 从参考 compose 迁移

1. 在 SPA「中间件 → 导入参考 compose 配置」粘贴 `external-service.yml` 等文件内容，先点「预览」查看转换条数，再点「应用」。
2. 转换器会把 `http://:PORT` 转为 `http://host.docker.internal:PORT`（bridge 模式），并保留双域名、`serversTransport`、`priority`、`passHostHeader`。
3. 个性化域名、bcrypt 哈希与 SecRule 需按自己环境替换；`basic-auth` 用户名导入后哈希为占位符，请在「中间件」页重新设置密码。
4. 如需完全沿用 host 网络模式的 `http://:PORT` 写法，可在安装前手动把 `app/docker/docker-compose.yaml` 的 traefik 服务改为 `network_mode: host` 并去掉 `ports`（注意与飞牛主入口端口冲突）。

## 安全与权限边界

- `config/privilege` 保持 `run-as=package`；`config/resource` 仅声明必要权限位。
- 控制服务只读挂载各卷 `@appcenter` / `@appdata` 与 4 份 `/usr/trim/etc/*.conf`；飞牛证书目录仅挂给 traefik 容器（`:ro`），`traefik-ui` 与 SPA 不接触私钥。
- `docker.sock:ro` 仅用于 GET 容器列表；证书上传走文件名白名单、realpath 边界与 openssl 配对校验；`TRIM_API_TOKEN` 不落盘不下发前端。
- 静态配置已按参考部署声明 `coraza-http-wasm-traefik`（v0.3.0）与 `xff-fix`（v0.1.2）插件，Traefik 启动时自动从 GitHub 拉取加载；WAF / xff-fix / strip-xff 均在全局链中统一开关。

## 构建与验收

```bash
python3 /vol3/@appshare/fn-deepseek-harness/.agents/skills/fnos-developer/scripts/validate_fnos_project.py .
python3 scripts/test_config.py          # YAML 结构回归（别名/全局链/TLS/哈希/Dashboard）
node scripts/test_ui.mjs                # SPA 渲染与主要交互回归
fnpack build --nosign                   # 本地调试包
appcenter-cli install-fpk traefik.fpk
appcenter-cli start traefik
```

上架前使用有效开发者证书签名：`fnpack cert status && fnpack build`（`--nosign` 包不可提交上架）。

正向验收：安装向导 → 桌面打开 `/app/traefik` → 选飞牛证书中心证书 / 上传自有证书 → 新增路由与 App Center 映射 → `https://fn.<域名>:<https_port>` 打开飞牛主页 → `https://traefik.<域名>:<https_port>/dashboard` BasicAuth 进入原生 Dashboard → `HostSNI` TCP 透传打通 FN Connect → 导入参考 compose 配置。
权限与异常：普通用户管理接口 403、伪造 `X-Trim-Isadmin` 无效、直连容器 8080 不通、`../evil.key` / 非法证书 / 路径逃逸被拒、80/443 与飞牛主入口冲突被拦截、卸载保留/删除数据、从旧版覆盖升级保留外部服务模板与证书。

## 版本与反馈

- 当前版本：2.3.5
- 问题反馈：https://github.com/narrator-z/FnDepot/issues
