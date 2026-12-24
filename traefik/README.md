# Traefik（fnOS 2.1）

飞牛 fnOS 通用版 Traefik 应用：自带统一网关管理界面，自动读取飞牛主入口与证书中心，支持 Docker 服务发现、App Center 自定义 URL 映射、TCP 透传与 ACME。

> 设计参考成熟部署 `ref/traefik-proxy`，已把个性化域名/证书/公网 IP 抽象为通用模板与可导入转换器，适配任意飞牛用户。

## v2.1 核心特性

- **统一路由账本**：App Center 映射、Docker 自动发现、自定义外部 URL、TCP 透传统一落在 `state.json` 的 `routes`，总览页汇总全部代理与生效状态。
- **App Center 应用列表**：只读扫描所有已挂载卷的 `@appcenter/*/ui/config`、`/var/apps`、应用运行配置/日志与容器信息，自动解析应用实际访问端口（如 Gitea/Lucky/OpenList/Vaultwarden/Syncthing/1Panel/Emby/MoviePilot 等），支持按名称/端口筛选，一键开关 Traefik 子域名代理并复制建议自定义 URL。
- **Docker 交互**：自动发现全部容器（含通过 `traefik.enable` 标签启用的容器并展示其标签规则），逐容器开关反代、选择端口、设置子域名与中间件，统一走 `trim-default` 网络（同网络容器名直连，其余 `host.docker.internal`）。
- **自定义外部反代**：任意 http/https 外部 URL + 子域名，支持编辑/删除、自签后端 `insecure-skip` 与 `strip-xff`（后端误判私网 `X-Forwarded-For` 报 `invalid_remote_addr` 时勾选）。
- **逐路由中间件**：全局中间件链（响应头 + CORS + xff-fix + Coraza WAF）默认应用到所有路由，可逐路由取消全局组或追加 BasicAuth / 命名预设（headers / stripPrefix / fixHost / redirectRegex）。
- **单域名 + 泛域名 + 别名域名**：基础域名 + 飞牛主页 + 可选泛域名兜底；别名域名作为等价域名，路由/飞牛主页/泛域名/TCP `HostSNI` 自动同时生效。
- **宿主桥保护**：独立浏览器打开时「飞牛应用设置」不再抛错，给出可读提示。

## 原有特性

- **统一网关管理 SPA**：飞牛桌面/App 打开 `/app/traefik` 进入管理界面，管理员以 `X-Trim-Isadmin` 鉴权；普通用户可通过 `traefik.directory`（`/app/traefik/dir`）查看只读服务目录。
- **飞牛主入口集成**：只读解析 `/usr/trim/etc/network_gateway_setting.conf`、`network_gateway_cert.conf`、`network_cert_all.conf`、`fw.conf`，自动取飞牛 HTTP/HTTPS 主入口端口作为反代上游并做端口冲突预检。
- **飞牛证书中心直挂**：把证书权威目录（默认 `/usr/trim/var/trim_connect/ssls`）以 `:ro` 挂进 Traefik 容器 `/cert`，生成 `tls.stores.default.defaultCertificate`；私钥不复制到数据目录，续期换 epoch 目录后重生成 YAML 即可热加载。也支持自有证书上传（openssl 配对校验）与 Let's Encrypt ACME。
- **Docker 服务发现**：Traefik 加入 `trim-default` 外部网络并读取 `docker.sock:ro`，仅代理显式打 `traefik.enable=true` 标签的容器；SPA 展示容器与标签并生成 label 片段。
- **App Center 映射**：飞牛 App Center「访问端口 / 访问路径 / 自定义 URL」与 Traefik 路由双向映射，一键复制建议自定义 URL。注意：自定义 URL 只是入口跳转，不会自建反代，必须由 Traefik 监听对应端口。
- **参考 compose 导入**：粘贴旧 `external-service.yml` / `aa-v2-switch.yml` / `tcp-service.yml` / `middlewares.yml`，自动把 `http://:PORT` 转为 `http://host.docker.internal:PORT`、合并双域名、恢复中间件链与 TCP 透传，并剥离个性化密码哈希。
- **TLS 1.3 + 后量子曲线**：默认沿用参考配置的 `curvePreferences`（`X25519MLKEM768` 等），并保留 `insecureSkipVerify` 后端传输模板。
- **安全**：原生 Dashboard 不发布 8080，改经 `websecure` 的 `traefik.<域名>/dashboard` + BasicAuth；`secure-headers` 允许飞牛桌面 iframe 内嵌；配置写前备份、原子替换、失败回滚。

## 端口与容器

| 容器 | 端口 | 说明 |
|---|---|---|
| `traefik` | `${http_port:-80}:80`、`${https_port:-443}:443` | 数据面入口，向导可改；`8080` 仅容器内用于 `ping` 与 `/api/rawdata`，不发布 |
| `traefik-ui` | 仅 `${TRIM_APPDEST}/app.sock` | 统一网关控制面，提供 SPA 与 REST API |

网络：`traefik`（bridge）+ `trim-default`（external）+ `host.docker.internal:host-gateway`（反代飞牛本机服务）。

## 安装向导

| 字段 | 默认值 | 说明 |
|---|---|---|
| HTTP / HTTPS 入口端口 | 80 / 443 | 飞牛主入口通常 5666/5667（或 16666/56667），80/443 一般空闲；冲突会在 SPA 预检提示 |
| 基础域名（必填） | - | 如 `nas.example.com`，用于飞牛主页、Dashboard 与路由 Host 匹配 |
| 别名域名 | 空 | 逗号分隔；与基础域名同级的别名作为替代域名，自动展开到所有路由/飞牛主页/泛域名/TCP SNI |
| TLS 最低版本 | VersionTLS11 | 可选 TLS 1.0 / 1.1 / 1.2 / 1.3 |
| 飞牛系统 HTTP / HTTPS 主入口端口 | 5666 / 5667 | 安装时优先从系统配置读取实际值，用于反代飞牛主页 |
| TLS 模式 | 飞牛证书中心直挂 | fnos / custom / acme / selfsigned 四种 |
| 飞牛证书挂载根目录 | `/usr/trim/var/trim_connect/ssls` | 只读挂载到容器 `/cert`；使用用户副本目录时改为实际路径并重启容器 |
| HTTPS Only / 远程 Dashboard | 开 / 关 | 远程 Dashboard 需在向导或 SPA 设置账号密码 |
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

生成文件：`zz-generated-fnos.yml`、`zz-generated-redirect.yml`、`zz-generated-middlewares.yml`、`zz-generated-tls.yml`、`zz-generated-dashboard.yml`、`zz-generated-routes.yml`、`zz-generated-tcp.yml`。
升级保留 `state.json`、`external-service.yml`、`middlewares.yml` 与 `certificates/`；`config_callback` 不再覆盖用户手写 `middlewares.yml`。

## 从参考 compose 迁移

1. 在 SPA「路由与服务 → 导入参考 compose 配置」粘贴 `external-service.yml` 等文件内容，先点「预览」查看转换条数，再点「应用」。
2. 转换器会把 `http://:PORT` 转为 `http://host.docker.internal:PORT`（bridge 模式），并保留双域名、`serversTransport`、`priority`、`passHostHeader`。
3. 个性化域名、bcrypt 哈希与 SecRule 需按自己环境替换；`basic-auth` 用户名导入后哈希为占位符，请在「安全与插件」重新设置密码。
4. 如需完全沿用 host 网络模式的 `http://:PORT` 写法，可在安装前手动把 `app/docker/docker-compose.yaml` 的 traefik 服务改为 `network_mode: host` 并去掉 `ports`（注意与飞牛主入口端口冲突）。

## 安全与权限边界

- `config/privilege` 保持 `run-as=package`；`config/resource` 仅声明 `trim.file.userAccess`、`trim.file.userAcl`、`trim.file.path`、`trim.system.getPlatformConfig`。
- 控制服务只读挂载 4 份 `/usr/trim/etc/*.conf`（644）；飞牛证书目录仅挂给 traefik 容器（`:ro`），`traefik-ui` 与 SPA 不接触私钥。
- `docker.sock:ro` 仅用于 GET 容器列表；证书上传走文件名白名单、realpath 边界与 openssl 配对校验；`TRIM_API_TOKEN` 不落盘不下发前端。
- 静态配置已按参考部署声明 `coraza-http-wasm-traefik`（v0.3.0）与 `xff-fix`（v0.1.2）插件，Traefik 启动时自动从 GitHub 拉取加载；全局中间件中的 WAF / xff-fix 开关默认可用。

## 构建与验收

```bash
python3 /vol3/@appshare/fn-deepseek-harness/.agents/skills/fnos-developer/scripts/validate_fnos_project.py .
fnpack build --nosign          # 本地调试包
appcenter-cli install-fpk traefik.fpk
appcenter-cli start traefik
```

上架前使用有效开发者证书签名：`fnpack cert status && fnpack build`（`--nosign` 包不可提交上架）。

正向验收：安装向导 → 桌面打开 `/app/traefik` → 选飞牛证书中心证书 / 上传自有证书 → 新增路由与 App Center 映射 → `https://<域名>` 打开飞牛主页 → `https://traefik.<域名>/dashboard` BasicAuth 进入原生 Dashboard → `HostSNI` TCP 透传打通 FN Connect → 导入参考 compose 配置。
权限与异常：普通用户管理接口 403、伪造 `X-Trim-Isadmin` 无效、直连容器 8080 不通、`../evil.key` / 非法证书 / 路径逃逸被拒、80/443 与飞牛主入口冲突被拦截、卸载保留/删除数据、从 v1.1.1 覆盖升级保留外部服务模板与证书。

## 版本与反馈

- 当前版本：2.0.0
- 问题反馈：https://github.com/narrator-z/FnDepot/issues