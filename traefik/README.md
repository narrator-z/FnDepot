# Traefik（fnOS 统一网关）

飞牛 fnOS 通用版 Traefik 应用：自带统一网关管理界面，自动读取飞牛主入口与证书中心，支持 App Center 全卷应用发现、Docker 标签/文件双模式反代、别名域名、全局中间件链、TCP 透传与 ACME。

> 作者与开发者：**narrator-z**（上游组件为 [Traefik](https://traefik.io/)，官方文档：https://doc.traefik.io/traefik/）。包内域名、IP 与示例均为 `example.com` / `192.0.2.x` 占位，首次使用请按自己的环境在向导或管理界面中填写。

## 核心特性

- **统一路由总览**：App Center、Docker 文件路由、Docker 标签路由、自定义外部 URL、TCP 透传、飞牛主页与泛域名全部汇总在总览页，按「已代理 / 未加载」显示真实生效状态，支持名称/域名/目标筛选。
- **App Center 全卷应用**：只读扫描所有已挂载卷（`/vol1`、`/vol2`、`/vol3`、`/usr/local/apps`）的 `@appcenter/*/ui/config` 与 `/var/apps`，通过 `<app>/var` 符号链接解析真实数据卷，按「字面量端口 → 应用运行配置 → 运行日志 → wizard 实际值 → compose/容器端口」顺序解析真实访问端口；支持搜索筛选、一键开关子域名代理与复制建议/别名 URL。
- **Docker 双模式发现与 Compose 分组**：
  - 容器打 `traefik.enable=true` + `traefik.http.routers.*.rule` 标签的，由 Traefik Docker provider 直接接管；总览页显示「Docker 标签 / 已代理」徽章与标签规则，同名文件路由自动隐藏避免重复。
  - 未打标签容器可通过 SPA 生成文件路由；统一走 `trim-default` 网络（同网络容器名 + 内部端口直连，其余 `host.docker.internal` + 发布端口）。
  - Docker 列表按 `com.docker.compose.project` 分组，**默认折叠**；折叠状态下组头仍显示组名、容器数、**组内开放端口汇总**（已排序去重，优先宿主发布端口、无发布端口时显示容器端口）与**组级代理标记**（组内任意一个容器已启用反代或已启用标签路由即标记绿色「已代理」，否则为「未代理」）。点击「展开 / 收起」切换明细；输入筛选关键词时命中的分组自动展开。
- **URL 总是带端口与别名**：总览、服务目录、App Center 建议 URL、自定义反代列表中的链接均带 Traefik HTTPS 入口端口（如 `:50443`），并按基础域名展开别名域名（如 `git.example.com → git.example.org`），提供主/别名一键复制。
- **TCP 透传 HostSNI 预设自动生成**：首次获得合法飞牛主页域名（安装向导或配置生成时）自动补建一次预设 TCP 透传路由 `feiniu-grpc`（`websecure` 入口、`HostSNI` 匹配飞牛域名集合、`passthrough: true`、目标 `host.docker.internal:<fnos_https_port>`、优先级 100）。用户在「中间件」页删除该预设后不会重复自动补回（`tcp_preset_added` 标记持久化）；需要其他 TCP 透传仍可在同页手动添加。
- **请求头别名防伪造**：静态入口 `traefik`、`web`、`websecure` 均配置 `http.aliasHeadersStrategy: delete`，消除 Traefik 3.8 启动时的 `aliasHeadersStrategy is not configured` 告警并防后端变量名规范化伪造头。
- **可用插件预先配置在静态配置中**：Coraza WAF（`coraza-http-wasm-traefik` v0.3.0）与 xff-fix（`xff-fix` v0.1.2）均预先声明在静态 `traefik.yaml` 的 `experimental.plugins` 中，并写入运行数据目录的 `data/traefik.yaml`，不随界面开关从静态配置移除。插件中间件 `my-waf` 与 `xff2realip` 也在动态中间件文件中预定义；全局链 `global-security` 是否引用它们由「中间件」页 `waf_enabled` / `xff_fix_enabled` 开关决定（默认关闭），因此开关切换属于动态文件热加载、无需重启 Traefik。即使插件下载失败导致插件被禁用，只要开关关闭、路由链未引用插件中间件，普通路由不受影响。此外控制面内置插件守护自检（启动后延迟判定、每 20 秒检查一次）：若 WAF/xff-fix 开关处于开启但 Traefik 回读的对应插件中间件不可用（如 plugins.traefik.io 下载超时），会自动关闭对应开关、重生成配置并热恢复受影响路由，同时在总览告警中说明原因（网络恢复后手动重开且插件正常加载时提示自动消除）。
- **TLS 模式切换与证书中心联动**：证书与 TLS 页支持四种模式切换（飞牛证书中心直挂 `fnos` / 自有证书 `custom` / ACME `acme` / 自签 `selfsigned`），单选高亮状态实时同步；点证书中心列表的「选用」会同步切到 `fnos` 模式并填入证书与私钥路径。
- **全局中间件链**：生成器输出 `global-security`（避免与用户 `middlewares.yml` 的 `secure-headers` 重名冲突），默认应用到所有 HTTP 路由；全局开关可组合响应头/CORS、`xff2realip`（xff-fix 插件）、`my-waf`（Coraza WAF 插件）与 `strip-xff`（清除 `X-Forwarded-For`，后端报 `invalid_remote_addr` 时启用）。`no_default_headers` 或路由自定义中间件可退出默认全局链。
- **可信 IP 正确保存**：入口页 `trusted_ips` 以数组提交给后端，并写入静态 `traefik.yaml` 的 `forwardedHeaders.trustedIPs`，不会再因类型不匹配（字符串 vs 数组）保存失败。
- **更新不丢配置与运行设置**：
  - `config/resource` 只声明单一顶级共享目录 `traefik`（不在其下重复声明 `traefik/data` 子共享目录），保证 `TRIM_DATA_SHARE_PATHS` 始终是不含冒号的单路径，容器内固定挂载到 `/data`。
  - `state.json`（路由、端口、TLS、别名、中间件等全部设置的唯一真相）、`dynamic/`、`certificates/`、`backups/` 均保存在该共享目录根下。升级时若挂载正确，既有数据原样挂载进新容器直接恢复。
  - `config_callback` 将向导与「运行设置」环境变量合并进 `state.json`（其中 `domain_aliases` 文本框的逗号/换行分隔字符串自动转为数组），并原子写入 `docker/.env` 固定 `http_port`、`https_port`、`wizard_cert_host_dir`、`wizard_tz`、`wizard_acme_email`，防止后续 `docker-project` 启动或重建时端口回落到默认 80/443。
  - 基础域名允许暂时留空，生成器仍产出可启动的最小配置，界面提示补填。
- **别名域名全覆盖**：与基础域名同级的别名作为等价替代域名，自动展开到所有路由、飞牛主页、泛域名、Dashboard 与 TCP `HostSNI`，路径前缀规则用括号保证优先级正确。
- **HTTPS Only 双协议开关**：关闭「HTTPS Only（Traefik）」时，所有 HTTP 反代路由（自定义 / Docker / App Center / 泛域名）同时监听 `web` 与 `websecure` 并直接反代后端，HTTP 不跳转；开启时由 `http-to-https`（优先级 10000）统一 301 跳转到 HTTPS 入口。Dashboard 链接使用不带 `/dashboard` 的根地址，访问后自动 301 跳转进入控制台。
- **飞牛主页反代上游自动选择**：直接读取飞牛网关配置（`network_gateway_setting.conf`）：当「强制 HTTPS」关闭且 HTTP 主入口可用时，`fnos-system-http`（web）与 `fnos-system-https`（websecure，终止于 Traefik TLS）都直接反代到 `http://host.docker.internal:<HTTP主入口端口>`，不再经 HTTPS 后端二次跳转；仅当 HTTP 被禁用（`schema.http` 缺失/无端口）或「强制 HTTPS」开启时，才反代到 `https://host.docker.internal:<HTTPS主入口端口>`（带 `fnos-skip-tls` 传输）。总览页目标地址同步显示实际所选上游。
- **TLS 最低版本与 PQ 告警说明**：入口页下拉选择 TLS 1.0 / 1.1 / 1.2 / 1.3，默认 `VersionTLS11`；曲线默认混合列表（兼顾普通客户端与后量子）。`tls.options.default` 与静态默认 `serversTransport` 均同步所选最低版本和曲线。只要仍兼容 TLS 1.1/1.2 或非纯 MLKEM 曲线，Traefik 3.8 日志就会打印 `post-quantum` WRN 提示（提示信息非 ERR 故障；若强行只保留 MLKEM 曲线，不支持混合后量子握手的普通客户端会直接 TLS 握手失败，因此不建议强切）。
- **远程 Dashboard**：访问地址带实际 HTTPS 入口端口（如 `https://traefik.example.com:50443`）；路由覆盖 `/dashboard` 与 `/api`，根路径 `/` 自动 301 跳转 `/dashboard/`，别名域名同样生效；密码哈希使用 Python `crypt` bcrypt 或 openssl apr1（不依赖容器内 openssl 二进制）。

## 交互与界面

- **首页复制按钮**：`navigator.clipboard` 不可用时回退 `execCommand("copy")`，并给出可见反馈。
- **自定义反代**：新增/编辑/删除/启停；编辑回填名称、子域名、URL、路径前缀、中间件与自签后端选项；保存携带 `replace_id` 替换原路由而非重复新增（App Center、Docker 同样支持）。
- **顶部操作**：刷新按钮带「刷新中…」反馈并防重复点击；「重启 Traefik」按钮先重生成配置，再通过 `docker.sock` HTTP 接口重启 `traefik` 容器（用于插件重新加载，不依赖容器内 docker CLI）。
- **筛选与布局**：总览、App Center、Docker 列表均有实时筛选框；Docker 分组可折叠/展开；Docker 标签路由、已停止容器、只读目录页状态清晰标注。
- **入口与跳转**：只保留 `traefik.Application` 一个桌面入口（移除多余服务目录入口）；所有 URL 为可点击链接（新窗口打开）并配复制按钮；App Center 与自定义反代提供「打开」按钮；未打开宿主桥（独立浏览器）时「飞牛应用设置」给出可读提示而不抛错。
- **应用标识与署名**：包内与侧栏图标使用 Traefik Logo；`manifest` 中开发者（`maintainer`）与分发者（`distributor`）均为 `narrator-z`，侧栏显示作者与开发者均为 `narrator-z`，并保留 Traefik 官方文档链接。

## 运行时依赖

- 宿主生命周期脚本（`cmd/config_callback` 等）调用 `python3`，按官方规范在 `manifest` 声明 `install_dep_apps=python312`，并在脚本中将 `/var/apps/python312/target/bin` 加入 `PATH`；本应用只使用 Python 标准库，无需 pip 包。
- 数据面与控制面由 Docker 镜像 `traefik:latest`、`python:3.12-alpine` 提供，容器内 Python 由镜像自带，不依赖宿主 Python。
- `docker` CLI 与 `/var/run/docker.sock` 由飞牛 fnOS 系统提供（`docker-project` 资源），无需额外依赖应用。

## 端口、容器与网络

| 容器 | 端口 / Socket | 说明 |
|---|---|---|
| `traefik` | 宿主 `${http_port:-80}` → 容器 `80`，宿主 `${https_port:-443}` → 容器 `443`；挂载 `<share>:/data` | 数据面入口，端口由向导 / 运行设置 / `.env` 指定；`8080` 仅容器内用于 `ping` 与 `/api/rawdata`，不发布到宿主机 |
| `traefik-ui` | 仅监听 `${TRIM_APPDEST}/app.sock`（容器内 `/target/app.sock`） | 统一网关控制面，提供 SPA 与 REST API；挂载 `<share>:/data`（读写）、`${TRIM_APPDEST}`（含 `/server`、`/ui` 只读子挂载）与只读应用/系统快照目录 |

- 网络：仅使用外部网络 `trim-default`（与飞牛统一网关及其他容器互通），并配置 `extra_hosts: host.docker.internal:host-gateway` 访问宿主机服务。
- 镜像：`traefik:latest` 与 `python:3.12-alpine`；两者均使用 `restart: unless-stopped`，`security_opt: no-new-privileges:true`。

## 安装向导与运行设置（`wizard/install` / `wizard/config`）

| 字段 | 默认值 | 说明 |
|---|---|---|
| `http_port` / `https_port` | 80 / 443 | 入口监听端口（示例可用 50080 / 50443）；与飞牛主入口或彼此冲突时预检告警、保存校验拒绝 |
| `wizard_base_domain` | 空（安装向导必填提示） | 如 `example.com`，用于泛域名、子域名后缀与 Dashboard；后端允许暂时留空并生成最小配置 |
| `wizard_fnos_host` | 空（默认 `fn.<基础域名>`） | 飞牛主页域名；TCP 透传 `HostSNI` 与其一致 |
| `domain_aliases` | 空 | 运行设置中以英文逗号分隔；回调自动转为数组，展开到所有路由/主页/泛域名/Dashboard/TCP SNI |
| `wizard_wildcard` | false | 泛域名兜底路由；需证书 SAN 覆盖 `*.<基础域名>`，ACME HTTP-01 不支持泛域名 |
| `wizard_tz` | Asia/Shanghai | 容器时区 |
| `fnos_http_port` / `fnos_https_port` | 5666 / 5667 | 安装回调时优先从 `/usr/trim/etc/network_gateway_setting.conf` 读取实际主入口端口覆盖 |
| `wizard_tls_mode` | 代码默认 `selfsigned`，向导默认选项 `fnos` | 四种模式：`fnos`（飞牛证书中心直挂）/ `selfsigned`（自签）/ `custom`（自有证书）/ `acme`（Let's Encrypt） |
| `wizard_cert_file` / `wizard_key_file` | fullchain.pem / privkey.pem | 自有证书模式下 `/data/certificates/` 内的文件名（需在证书页上传） |
| `wizard_acme_email` / `wizard_acme_ca` | 空 / prod | ACME 邮箱与环境（`prod` / `staging`） |
| `wizard_cert_host_dir` | `/usr/trim/var/trim_connect/ssls` | 飞牛证书目录，只读挂载到 `traefik` 容器 `/cert`；修改后需重启容器生效 |
| `wizard_https_only` / `wizard_dashboard_enable` | true / false | HTTPS 强制跳转与远程 Dashboard（账号密码在「中间件」页底部设置，或向导内填写） |
| 卸载 `wizard_data_action` | keep | keep 保留 `/vol*/@appshare/narratorz-traefik` 数据（重装可恢复）；delete 删除该共享目录数据 |

> **DDNS 与泛域名证书建议用 Lucky**：本应用内置 ACME 走 HTTP-01、不支持直接签发泛域名证书，也不负责 DDNS 解析。推荐先用 [Lucky](https://github.com/gdy666/lucky) 完成 **DDNS 动态域名解析** 和 **泛域名证书（`*.基础域名`，DNS-01）申请与自动续期**，再将证书导入「飞牛证书中心」，在本应用选择 **飞牛证书中心直挂（`fnos`）**（或在「证书」页上传后选 **自有证书 `custom`**），配合泛域名兜底即可覆盖所有子域名路由。

## 配置生成与数据

```text
安装向导 / 运行设置（环境变量） / SPA 表单 / 参考导入
  -> 数据共享目录根 state.json（唯一真相）
  -> cmd/generate_config.py（校验 -> 备份 -> 原子写）
  -> /data/dynamic/zz-generated-*.yml 与 /data/traefik.yaml
  -> Traefik file provider（watch=true）热加载
  -> Traefik /api/rawdata 回读状态
```

- 种子文件 `external-service.yml`、`middlewares.yml` **在生成 zz-generated-*.yml 之前**先复制到数据目录，使外部同名中间件/serversTransports（basic-auth、insecure-skip）检测在首次生成就生效，不再出现 already configured 重复定义告警。
- 8 个生成文件：`zz-generated-fnos.yml`、`zz-generated-wildcard.yml`、`zz-generated-redirect.yml`、`zz-generated-tls.yml`、`zz-generated-middlewares.yml`、`zz-generated-dashboard.yml`、`zz-generated-routes.yml`、`zz-generated-tcp.yml`（无内容时写注释占位，仍是合法目录项）。
- 种子文件 `external-service.yml`、`middlewares.yml` 只在首次生成时从包内 `docker/dynamic/` 复制，后续升级与重生成不覆盖；若外部文件已定义 `basic-auth` / `insecure-skip` / `secure-headers`（4 空格缩进），生成器自动跳过同名中间件避免 Traefik `already configured` 冲突。
- 数据目录同时保存自动备份（`backups/`）与手动动态文件编辑前的快照（`backups/dynamic-edit-*`）。
- **从受挂载错位影响的旧版升级**：历史 `state.json`、11 条路由、证书等文件仍保存在宿主共享目录 `/vol*/@appshare/traefik` 根下，升级到本版后 `/data` 正确挂载即自动恢复显示；若之前在错误挂载下录入过临时修改，请在升级后核对并保存一次。

## 从参考 compose 迁移

1. 在 SPA「中间件」页导入参考 compose 配置区域粘贴动态 YAML 内容，先点「预览」查看转换条数，再点「应用」。
2. 转换器解析 `Host(...)` / `PathPrefix(...)` / `HostSNI(...)` 与后端 URL，生成自定义/ TCP 路由与重定向条目；预览不修改状态，`apply` 按名称去重合并（重复导入幂等）。
3. 域名、`basic-auth` 密码哈希（导入后为占位符）与自定义插件规则请按自己的环境替换或重新设置密码。
4. 若参考配置使用 host 网络模式与 `http://:PORT` 写法，可在自己的部署中改为容器名/发布端口目标；不建议与飞牛主入口直接争用 80/443 端口。

## 安全与权限边界

- `config/privilege` 保持 `run-as=package`（宿主专用用户 `traefik`）；`config/resource` 声明文件 API scope、单一顶级 `data-share` 与 `docker-project`。
- 统一网关接口要求 `X-Trim-Userid`，写接口与 `/api/config` 读取要求 `X-Trim-Isadmin=true`；只读目录 `/dir` 与伪造 `Isadmin` 头（无 Userid）一律拒绝。
- 静态文件与动态文件名做白名单与 realpath 边界检查（拒绝 `..`、Tab、CRLF、覆盖 `zz-generated-*`）；证书上传校验文件名、大小、PEM 头，并使用 Python 内置 ssl 模块校验证书与私钥配对（不依赖 alpine 容器内 openssl 命令），私钥权限 0600，不匹配或无效时返回 400 并自动清理残留文件。
- `docker.sock` 以 `:ro` 文件方式挂载（Unix Socket 的 `:ro` 不限制 HTTP 方法）：用于读取容器列表发现端口，以及通过 HTTP `POST /containers/traefik/restart` 重启数据面容器。
- 飞牛证书中心目录 `/usr/trim/var/trim_connect/ssls` 仅以 `:ro` 挂载到 `traefik` 容器 `/cert`；`traefik-ui` 不挂载该目录，仅在自己管理的 `/data/certificates` 中写入用户上传的自有证书。
- `TRIM_API_TOKEN` 等敏感变量不落盘、不返回前端；文档与默认配置不写入任何真实域名或公网信息。

## 构建、打包与验收测试

源码仓库内（FnDepot 根目录或 `traefik/` 目录）：

```bash
# 1. 回归与全量端到端测试（全部本地/沙箱运行，不触碰真实容器）
(cd traefik && python3 -B scripts/test_config.py)   # YAML 生成器结构回归 -> CONFIG_YAML_OK
(cd traefik && node scripts/test_ui.mjs)            # SPA 渲染、TLS 切换、分组折叠与汇总 -> ALL_UI_TESTS_PASSED
python3 traefik/scripts/test_e2e.py                 # 16 大组沙箱 E2E（鉴权/路由/证书/回调/出包解包核验）

# 2. 打包（CI 同款脚本）
bash scripts/build_fpk.sh traefik /tmp/fpk-out all  # 产出 /tmp/fpk-out/traefik_all.fpk

# 3. 本地调试安装（可选官方 fnpack 打包/签名校验）
fnpack build --directory traefik --nosign
appcenter-cli install-fpk traefik_all.fpk
appcenter-cli start traefik
```

- 打包脚本 `scripts/build_fpk.sh` 输出 `{app}_{arch}.fpk`（外层含 `app.tgz`、`cmd/`、`config/`、`wizard/`、`manifest`、`ICON.PNG`），排除 `.DS_Store` 等系统文件。
- 提交上架或正式发布建议使用有效开发者证书执行 `fnpack build`（`--nosign` 包不可提交上架）。

正向验收建议：
1. 安装后在管理界面设置端口与基础域名，保存后在应用中心「运行设置」核对参数，再重启/升级应用，确认端口、基础域名、别名与自定义路由全部保留。
2. 切换四种 TLS 模式并回读确认；在证书中心列表点「选用」确认自动切到 `fnos` 模式。
3. 进入 Docker 页确认分组默认折叠、组头端口汇总正确、有代理的组显示「已代理」，点击展开后可配置容器反代。
4. 新增自定义路由与 App Center 映射 → 访问对应域名 URL → 通过 `/dashboard` 验证远程 Dashboard BasicAuth → 验证 TCP `HostSNI` 透传与参考配置导入幂等。

异常验收：无 Userid / 非管理员写入返回 403；`trusted_ips` 传字符串返回 400；端口与飞牛主入口冲突告警、HTTP 与 HTTPS 端口相同拒绝；`../evil` 文件名、证书私钥不匹配、ACME 搭配泛域名均被拒绝；卸载向导选「保留数据」后重装可恢复 `state.json` 与证书。

## 版本与反馈

- 当前版本：1.0.0
- 作者 / 开发者：narrator-z（https://github.com/narrator-z）
- 问题反馈：https://github.com/narrator-z/FnDepot/issues
