# gtnh-admin

gtnh-admin 通过 HTTP 管理 GTNH 服务器、RCON、快照和存档恢复。Compose 部署将 HTTP 网关与游戏管理内核分开，客户端统一使用 `/api/v1/*`。

项目采用 Python 3.13、uv、Flask、Flask-Smorest 和 Marshmallow，通过 gevent 的 greenlet 协作处理 RCON 网络等待。MCP 协议适配和 AstrBot 插件属于独立客户端项目，不放入本后端。

## 功能模块

| 模块 | 用途 | 当前能力 | 开关 |
| --- | --- | --- | --- |
| `core` | 管理 GTNH 服务端 | Docker 生命周期控制、快照恢复、RCON 连接检测、玩家与白名单管理 | `gtnh.enabled`，默认开启 |
| `health_check` | HTTP 健康检查 | `GET /api/v1/health` | `health_check.enabled`，默认开启 |
| `utils` | 全项目共用工具 | 配置、请求 trace ID 与日志器 | 基础设施，无开关 |
| `common` | 全项目共用类及基础能力 | 统一 HTTP 响应和事件记录 | 基础设施，无开关 |

健康检查只说明 HTTP 服务能够响应，不检测 GTNH、数据库或 Redis。RCON 是 GTNH 模块内按请求连接游戏服的接口，可用于连接检测、玩家查询、白名单管理及触发 ServerUtilities 快照；GTNH 模块还负责服务启停、查询和删除快照、恢复存档。

control 根据进程实况和标准输出判断服务阶段，snapshot 使用 control 确认停止条件并通过 RCON 触发服务端快照。

设置 `GTNH_ENABLED=false` 或 `HEALTH_CHECK_ENABLED=false` 可关闭对应业务模块。GTNH 启用时会注册 RCON、控制和快照接口，RCON 仅在调用时建立一次连接。环境变量优先于文件；关闭模块后应用不导入、初始化或注册相关接口，接口返回 404，也不出现在 OpenAPI 中，业务配置不参与校验。GTNH 与健康检查都关闭时应用仍可启动，文档由独立的 `app.docs.enabled` 控制。开关格式与校验边界见 [配置说明](docs/configuration.md)。

## 目录结构

```text
gtnh-admin/
├── README.md
├── AGENTS.md
├── pyproject.toml
├── uv.lock
├── .python-version
├── config.example.yaml           # 带注释的配置示例
├── config.yaml                   # 本地配置，由示例复制，Git 忽略
├── src/
│   ├── app.py                    # Flask 应用工厂与启动入口
│   ├── health_check/
│   │   ├── api.py                # Controller：Blueprint 与接口
│   │   ├── schemas.py            # Marshmallow 请求/响应模型
│   │   ├── service.py            # Service：业务逻辑与业务异常
│   │   └── model.py              # Model：数据库实体；当前无实体
│   ├── api/                     # HTTP 参数、响应和网关
│   ├── core/                    # Kernel、Signal、日志监听和状态转换
│   ├── service/                 # Docker、RCON、文件校验及恢复
│   ├── model.py                 # SQLite 事务与迁移
│   ├── schemas.py               # HTTP 契约
│   ├── worker.py                # 独立内核入口
│   ├── common/
│   │   ├── http/
│   │   │   ├── schemas.py        # ApiResponseSchema
│   │   │   └── api_response.py   # ok / fail / error / page 等
│   │   └── events.py             # 业务事件记录
│   └── utils/
│   │   ├── config.py             # 加载根目录 config.yaml
│   │   ├── runtime.py            # 共用运行目录
│   │   ├── trace_context.py
│   │   ├── log.py                # 日志实例与初始化
│   │   └── logger.py             # 带 trace ID 的日志格式
├── scripts/                     # Python / JS / sh / PowerShell 脚本
├── deploy/                      # 部署配置与启动入口
│   ├── gunicorn.conf.py          # Gunicorn/gevent 配置
│   ├── run_worker.sh             # gevent 内核入口
│   ├── run_gunicorn.sh           # Gunicorn 启动脚本
│   └── run_werkzeug.py           # Werkzeug 开发服务入口
├── Dockerfile                   # 后端镜像
├── compose.example.yml          # Compose 部署模板，默认挂载宿主机 Docker 套接字
├── runtime/                     # 启动创建，Git 忽略；GTNH 使用 gtnh/ 子目录
├── docs/                        # 项目文档
└── tests/
```

## 本地开发

以下命令在项目根目录执行，使用 Windows PowerShell、uv 和 Python 3.13：

```powershell
uv sync --locked --group dev
if (-not (Test-Path -LiteralPath config.yaml)) {
    Copy-Item -LiteralPath config.example.yaml -Destination config.yaml
}
uv run python src/app.py
```

本地入口在导入 Flask 前执行 gevent monkey patch，再启动 `gevent.pywsgi.WSGIServer`；业务函数保持同步写法，RCON socket 等待期间可以处理其他请求。

需要使用 Werkzeug 开发服务器时，在项目根目录运行：

```powershell
uv run python deploy/run_werkzeug.py
```

该入口同样先执行 gevent patch，以支持现有 RCON 超时和后台任务；使用 `threaded=True`，默认关闭调试器与自动重载。Werkzeug 仅用于本地开发，生产仍使用 Gunicorn。

应用名称和监听地址按环境变量 > 根目录 `config.yaml` 的优先级读取，字段 `app.name`、`app.host`、`app.port` 分别对应 `APP_NAME`、`APP_HOST`、`APP_PORT`，修改后重启生效。本地开发服务初始监听 `127.0.0.1:8000`。访问 `GET http://127.0.0.1:8000/api/v1/health`：

```json
{
  "code": 0,
  "message": "ok",
  "data": {"status": "ok"}
}
```

接口文档默认开启，浏览器访问 `http://127.0.0.1:8000/docs` 查看 Swagger UI，可按模块浏览接口、查看参数和响应模型，并通过 **Try it out → Execute** 在线调用。页面读取 `/api/v1/openapi.json`，新接口通过 Flask-Smorest 的 `Blueprint`、`bp.arguments`、`bp.response` 和 Marshmallow Schema 声明后自动展示，无需单独维护接口列表。

如需单独监听文档，可在 `app` 下配置以下内容。省略 host 或 port 时分别继承主服务对应值。

```yaml
app:
  host: 0.0.0.0
  port: 8000
  docs:
    enabled: true
    host: 127.0.0.1
    port: 8001
```

上述配置将文档移到 `http://127.0.0.1:8001/docs`。独立地址仅提供 Swagger UI 和 OpenAPI JSON，关闭 Try it out。业务接口和健康检查仍使用主地址。两者地址相同时沿用原有在线调用功能。

通过 `app.docs.enabled: false` 或环境变量 `APP_DOCS_ENABLED=false` 关闭文档，重启后 `/docs` 和 `/api/v1/openapi.json` 均返回 404，业务接口和已启用的健康检查不受影响；环境变量优先。

Swagger UI 的 JavaScript/CSS 固定使用 jsDelivr 上的 5.36.0，浏览器需能访问该 CDN；OpenAPI JSON 和 API 请求由当前后端提供，已关闭外部在线校验器。离线环境可后续改为本地托管静态资源。

```powershell
uv run pytest
uv run ruff check .
uv run ruff format --check .
```

## 使用 Gunicorn 启动（macOS / Linux）

以下命令均在项目根目录执行。Gunicorn 已声明为项目依赖，由 uv 安装到虚拟环境，无需通过 Homebrew 或全局 pip 安装：

```sh
uv sync --locked
if [ ! -e config.yaml ]; then
  cp config.example.yaml config.yaml
fi

sh deploy/run_gunicorn.sh
```

脚本会定位项目根目录、设置 `PYTHONPATH`，使用 `deploy/gunicorn.conf.py` 并通过 `uv run --locked --no-sync gunicorn` 启动；因此先执行 `uv sync --locked` 安装依赖。`app:create_app()` 表示导入 `src/app.py` 并调用应用工厂；gevent worker 在加载应用前完成 monkey patch。

配置文件指定 网关 2 个 gevent worker，内嵌内核时 1 个、每个最多 64 个连接，并关闭预加载。不要添加 `--preload` 或覆盖为 sync worker。监听地址和端口仍按环境变量 > `config.yaml` 读取，默认 `127.0.0.1:8000`；需要监听所有 IPv4 接口时，可在上述启动命令前设置：

```sh
export APP_HOST=0.0.0.0
export APP_PORT=8000
```

启动后访问 `/api/v1/health` 和 `/docs` 验证服务，对应模块或文档开关须开启。前台运行时按 Ctrl+C 停止。Windows 本地使用上面的 `uv run python src/app.py`；生产容器按下节启动，镜像复用 `deploy/run_gunicorn.sh`，无需手动进入容器运行。

## 统一响应与模块约定

- 业务 API 的 JSON 响应使用 `code`、`message`、`data`；`data` 是对象或 `null`，成功业务码为 `0`。
- 客户端应先检查 HTTP 是否为 2xx，再判断 `code`。已处理的业务错误统一返回 HTTP 200 和非零业务码（100x、110x、120x）。请求格式或参数校验失败、路由错误、网关连接失败与未处理异常仍使用 4xx 或 5xx。旧客户端若只看 HTTP 状态，升级前须改为检查业务码。
- `common/http/schemas.py` 提供 `ApiResponseSchema`。模块可继承该模型，为 `data` 声明更具体的响应结构。
- `common/http/api_response.py` 提供 `ok`、`fail`、`error`、`unauthenticated`、`page`，集中定义通用业务码常量：`CODE_SUCCESS = 0`、`CODE_BAD_REQUEST = 400`、`CODE_UNAUTHENTICATED = 401`。HTTP 状态码使用标准库 `HTTPStatus`，与业务码分别传递；已处理的业务结果使用 HTTP 200 或 202。
- 追踪标识仅通过 `X-Trace-ID` 请求头和响应头传递，不放入响应正文。有效入站 ID 原样复用，缺失或无效时生成 UUID；日志使用同一 ID。未来调用下游服务时显式传入此请求头，详见 [日志与追踪约定](docs/logging.md)。
- 每个业务模块按 `api → service → model` 分层。Controller 负责参数、业务异常到 HTTP 响应的映射；Service 负责业务逻辑并定义和抛出业务异常；Model 负责数据库实体。
- 当前所有 HTTP 接口均公开，后续统一引入接口鉴权；RCON 密码仅用于后端连接服务端。新增破坏性操作时补齐确认、失败恢复与集成验证。

## 容器部署

`backend` 在 8000 端口提供 API、文档和本地健康检查。它通过 `APP_WORKER_HOST=worker` 转交固定的 GTNH 路由并传递 X-Trace-ID。只有 `worker` 持有 Docker 套接字、RCON 密码、游戏目录和 SQLite 工作区。网关转发失败不会重试，写请求需先核对实际状态。

运行单个内核实例。单进程开发可直接运行 `uv run python src/app.py`，不设置 APP_WORKER_HOST。请勿将已部署的旧项目和新项目同时连接到同一存档。升级前停止旧服务并备份整个 runtime，沿用游戏目录和既有容器名称。

首次部署时在项目根目录执行 `cp compose.example.yml compose.yml`，再编辑 `compose.yml`。Git 忽略本地配置。旧版升级前请先备份已有的 `compose.yml`。

> **部署前请限制访问。** Compose 默认发布 `0.0.0.0:8000` 并挂载宿主机 Docker 套接字，HTTP 接口尚未鉴权。仅本机使用时将端口映射改为 `127.0.0.1:8000:8000`。仅测试 HTTP 时请移除套接字挂载，关闭 GTNH 不会取消挂载。

将 Compose 中两处生效的 `/path/to/gtnh` 替换为同一个宿主机游戏根目录。worker 通过 `/gtnh` 访问快照。**需要恢复存档时**，先按[快照部署说明](docs/deployment.md#快照部署与故障处理)改用同一挂载。

在 Linux/NAS 项目根目录的 `.env` 或宿主机环境中设置 `GTNH_RCON_PASSWORD`。仅试运行 HTTP 服务时参见[部署说明](docs/deployment.md#compose-部署)。

```sh
# 首次部署时创建运行目录。已有目录请检查 容器运行用户的写权限。
test -d ./runtime || mkdir -m 0750 ./runtime
docker compose up -d --build
curl -fsS http://127.0.0.1:8000/api/v1/health
```

[Compose 模板](compose.example.yml)默认使用镜像内置配置文件，运行数据保存在 `./runtime`。升级和挂载权限见[部署说明](docs/deployment.md#compose-部署)。

需要代理构建时，使用 `docker compose build --build-arg HTTP_PROXY --build-arg HTTPS_PROXY` 传入当前环境中的代理，再执行 `docker compose up -d --no-build`。

镜像使用 Python 3.13、锁定的生产依赖及 Gunicorn/gevent，默认以 root（UID 0）运行，默认监听容器的 `0.0.0.0:8000`。生产配置为 网关 2 个 gevent worker，内嵌内核时 1 个、每个 worker 连接上限 64，关闭应用预加载；保留镜像的 Gunicorn 启动方式。通过 `APP_NAME`、`APP_HOST`、`APP_PORT` 覆盖应用配置，Gunicorn 和健康探针读取同一配置；更改端口时同步调整 `-p` 映射。部署说明见 `docs/deployment.md`。本地初始化不执行 Docker 或 WSL；镜像构建及容器启动需在 Linux/NAS 验证。关闭健康检查模块时，Docker 启动必须加 `--no-healthcheck`；独立探针会明确报错，不会把停用状态当作健康。


## 日志

业务代码使用 `from utils.log import log`，支持 `log.info("状态: %s", status)`、字典消息及 `log.exception("操作失败")`。日志自动带上当前请求的 trace ID，Flask 未处理异常使用同一日志器。

默认输出到控制台；通过 `LOG_LEVEL` 设置最低级别，配置 `LOG_DIR` 后增加按天轮转的文件日志。`.env.example` 提供变量示例，应用不会自动读取 `.env`。详情见 [日志说明](docs/logging.md) 和 [配置说明](docs/configuration.md)。

## GTNH 生命周期

gtnh.enabled 控制模块初始化和全部控制接口；gtnh.server.driver 声明 Docker Engine 与容器启动配置。只使用 Engine 已有镜像，参数采用受限 Compose 风格，参见 [配置说明](docs/configuration.md#生命周期驱动)。

容器名使用 gtnh.server.driver.config.container.container_name（环境变量优先）。省略、null 或空字符串时读取 runtime/gtnh/container_name；首次生成 gtnh-admin-<UUID> 并持久化，重启后复用。以后配置名称时优先使用配置，已有备用名称文件保留。同名容器即为控制目标，无需 owner 标签。

| 方法与路径 | 行为 |
| --- | --- |
| GET /api/v1/server/status | 查询服务状态 |
| GET /api/v1/server/logs | 查询最近的服务日志，默认 lines=10、skip=0 |
| GET /api/v1/server/info | 控制器健康状态与响应耗时 |
| POST /api/v1/server/validate | 检查并按需准备服务资源 |
| POST /api/v1/server/start | 启动已有实例，缺失时先创建 |
| POST /api/v1/server/stop | 停止服务，保留已有资源 |
| POST /api/v1/server/restart | 重启服务，缺失时先创建 |
| POST /api/v1/server/cleanup | 清理已停止服务的资源 |

POST validate 同步检查资源是否存在，缺失时创建，不启动服务。创建成功或已有资源时均返回 HTTP 200，data 为 null。该操作不检查游戏是否就绪。

POST cleanup 同步清理已停止服务的资源，HTTP 200 的 data.removed 表示本次是否实际删除。Docker 驱动只删除名称匹配且处于 created 或 exited 的容器。容器不存在时返回 removed=false，不执行创建。服务未停止、维护锁冲突或启动结果未确认时返回 HTTP 200 和业务码 1103。清理会丢弃容器可写层和本地容器日志，保留镜像、卷与挂载目录。请先核对容器名称和数据挂载。清理后可继续轮询 status。

logs 从末尾跳过 skip 行后取 lines 行，data.lines 按原顺序返回标准输出和错误。lines 为 1 到 100，skip 非负，两者之和至多 10000。日志文本超过 8 KiB 时保留末尾并以省略号标记。服务停止后仍可查询，容器缺失时返回空列表。日志可能包含玩家 IP 和聊天记录，HTTP 无鉴权，务必限制访问。

所有接口拒绝正文，除 logs 外不接受查询参数。start/stop/restart 先同步检查 Docker 状态，进程运行时读取最近的生命周期事件。返回的 data.state 是提交前阶段，不是任务结果。accepted 表示本次是否创建任务；in_progress 表示服务仍处于启动、停止或重启阶段。

| 场景 | HTTP | 提示与行为 |
| --- | --- | --- |
| start 时进程运行且 ready=true | 200 | 服务已经启动，state=started，不创建任务 |
| start 时服务处于 starting | 202 | 服务正在启动，state=starting，accepted=false、in_progress=true |
| start 时服务已停止 | 202 | 正在启动服务，state=stopped，并创建任务 |
| stop 时进程运行且 ready=true | 202 | 正在停止服务，state=started，并创建任务 |
| stop 时服务处于 starting | 202 | 服务正在停止，state=stopping，并创建任务 |
| stop 时服务已停止 | 200 | 服务已经停止，state=stopped，不创建任务 |
| start、stop 或 restart 遇到 stopping | 202 | 服务正在停止，accepted=false、in_progress=true；启动或重启需等待停止完成 |

需要执行时 accepted=true、in_progress=true。各启停请求独立提交，启动、停止和重启受存档维护保护。单独停止遇到 404 按已停止处理。重启过程中目标消失、停止失败或超时均中止，不换用其他实例。创建遇到 409 时只重新查询一次准确名称，确认同名实例已出现才复用。其他 409 按冲突处理。

升级前请按[配置说明](docs/configuration.md)删除已移除的容器选项，保留旧键会导致 GTNH 配置校验失败。

DockerGTNHControl 创建容器时覆盖镜像入口和命令，直接运行 GTNH 的 Java 命令，无需修改整合包启动脚本。默认 jvm.xms 和 jvm.xmx 均为 12G。设置 `proxychains: true` 使用 proxychains4。镜像中程序名为 proxychains 时填写 `proxychains: proxychains`，也可指定容器内绝对路径。启用代理时需能读取 /etc/proxychains.conf。详见[部署示例](docs/deployment.md#docker-生命周期)。

validate 按准确名称检查容器，缺失时使用本地镜像创建，创建受共享维护锁和 engine.timeout 限制。start 和 restart 自动调用 validate。status 和 stop 在容器缺失时返回 stopped，不创建资源。已有容器沿用原配置，普通重启不会应用新的镜像、环境变量、端口或挂载。

status 的 data 包含 state、running、ready、checked_at。state 使用 starting、started、stopping、stopped、restarting、restoring、unavailable，对外文案分别为“服务正在启动”“服务已经启动”“服务正在停止”“服务已经停止”“服务正在重启”“服务正在恢复”“服务状态异常”。running 只表示进程存在，ready 表示当前进程已输出启动完成标志且尚未开始停服，不保证服务持续响应。要单独检查 RCON 连接与认证，可调用 rcon/info。写接口的 data 仅含 accepted、in_progress、state；info 的 data 仅含 healthy、elapsed_ms。

GTNH 启用后，gevent 后台监听器持续跟随带时间戳的标准输出，无需配置快照目录。请保留 Server thread 和 Server Shutdown Thread 的 INFO 日志。当前进程输出 Done (...)! For help 后进入 started，输出 Stopping server 后进入 stopping，进程退出后才进入 stopped。此期间重复启停不会再提交任务。详情见[监听架构](docs/architecture.md#标准输出与事件)。

runtime/gtnh/ 使用 container_name 保存自动生成的名称，container_name.lock 仅保护首次名称生成和持久化，由内核维护。启动、停止和重启共享 maintenance.lock，恢复独占。旧 operation.lock、operation.json、owner、owner.lock 均不再使用，残留不影响运行。升级后重启所有 worker；Docker 部署须持久挂载可写 /app/runtime。

stop 使用容器或 Docker Engine 的默认停止宽限期，到期仍未退出则由 Engine 终止进程，stop 成功后保留容器、挂载目录和卷。后端任务超时不会取消 Engine 已收到的请求，也不自动重试。世界与配置仍须通过 volumes 持久化，镜像入口应能处理停止信号并及时保存，详见 [部署说明](docs/deployment.md)。

## GTNH RCON

RCON 代码位于 `service/rcon_service.py`，配置位于 `gtnh.rcon.host/port/password/timeout`，对应 `GTNH_RCON_HOST/PORT/PASSWORD/TIMEOUT`。接口随 `gtnh.enabled` 注册，每次调用独立建立并关闭连接。手动创建快照仍需要 RCON，密码必填且不能为空白。

| 方法与路径 | 用途 |
| --- | --- |
| GET /api/v1/rcon/info | 返回 healthy、elapsed_ms（连接与认证耗时） |
| GET /api/v1/rcon/list | 查询 online_count、max_players、players |
| GET /api/v1/rcon/whitelist | 查询 count、players |
| GET /api/v1/rcon/whitelist/list | 同上 |
| POST /api/v1/rcon/whitelist/add?player_name=Steve | 添加白名单玩家 |
| POST /api/v1/rcon/whitelist/remove?player_name=Steve | 移除白名单玩家 |

白名单增删在同一连接先执行 whitelist list，忽略玩家名大小写。成功返回 HTTP 200、业务码 0，data.whitelisted 表示最终成员状态，data.changed 表示本次是否确认修改。已满足目标时不发写命令，changed=false、response 为空字符串。实际发送写命令时保留原始回复。message 区分本次添加、移除和无需修改。预查失败不写入，写入结果未知时不自动重试。

白名单写操作仍通过 player_name 查询参数传名，改用 POST；GET/HEAD 返回 405，不执行命令。名字支持 1–16 位英文字母、数字、下划线。所有响应 no-store，不接受任意目标、凭据或命令。

玩家名格式错误时，接口返回 HTTP 422 和中文提示，不连接游戏服务。例如添加“滚木”会提示“无法将 滚木 加入白名单”。合法名字被服务明确拒绝添加时，返回 HTTP 200、业务码 1006，提示“无法将 Steve 加入白名单”。

密码缺失或空白时应用配置校验失败，不会启动 HTTP 服务。info 的 elapsed_ms 是连接、认证及关闭总耗时，不是游戏性能指标。白名单列表不代表白名单限制是否开启。

| 业务码 | HTTP | 含义 |
| --- | --- | --- |
| 1001 | 200 | 密码未配置，仅作为 Service 防御性错误 |
| 1002 | 200 | 认证失败 |
| 1003 | 200 | 无法建立 RCON 连接 |
| 1004 | 200 | 整次读取/连接操作超时 |
| 1005 | 200 | 查询回复格式无效 |
| 1006 | 200 | 明确拒绝写命令 |
| 1007 | 200 | 写入结果未知，先查白名单或快照列表，不自动重试 |
| 1008 | 200 | Service 玩家名无效 |

HTTP 参数校验使用标准 422 响应。JSON 仍为 code/message/data，trace ID 仅在 X-Trace-ID 头中。HTTP 当前公开，后续统一鉴权。

生命周期、RCON 和快照接口分别使用 `/api/v1/server/*`、`/api/v1/rcon/*` 和 `/api/v1/snapshot/*`。请同步升级 AstrBot 插件，使用 `/ga server` 等命令。将 YAML 配置节 gtnh.control 改为 gtnh.server，环境变量前缀 GTNH_CONTROL_ 改为 GTNH_SERVER_。

旧 /api/v1/gtnh/* 返回 404；RCON status、/api/v1/{start,stop,status,restart} 已移除。顶层 rcon 配置、RCON_* 环境变量与扁平 control 配置须按 [迁移说明](docs/configuration.md#旧配置迁移) 更新。存档 /save 和性能监控暂未实现。


## GTNH 快照与恢复

配置 `gtnh.snapshot.server_dir` 或 `GTNH_SNAPSHOT_SERVER_DIR`，指向后端可见的游戏根目录。部署方须将快照接口限制在可信管理网络内。

| 接口 | 用法 |
| --- | --- |
| POST /api/v1/snapshot/create | 可选 JSON `{"display_name":"my_backup","tags":["tag1","tag2"]}`，可省略请求体，所有手动快照均使用随机 ID 作为 ZIP 文件名。HTTP 202 表示已提交，忙碌时返回 HTTP 200 和业务码 1103 |
| GET /api/v1/snapshot/list | 按 created_at 倒序返回 snapshots。未完成的手动任务取提交时间，其余取文件或目录修改时间。kind 为 zip 或 directory，count 包括 creating、failed、pending、ready 和 invalid |
| POST /api/v1/snapshot/metadata | JSON 传入 snapshot_id，并指定 display_name、description、tags 中的至少一项。只更新传入的字段 |
| POST /api/v1/snapshot/delete?snapshot_id=UUID | 永久删除一个或多个快照，批量时重复传入 snapshot_id |
| POST /api/v1/snapshot/restore?snapshot_id=UUID | 恢复指定快照，202 返回 operation_id |
| GET /api/v1/snapshot/status | 查询最近一次恢复状态，可用 operation_id 指定单个任务 |

创建时的 `display_name` 去除首尾空白后须为 1 至 80 个字符。允许同名和空格。后端只发送 `backup start <随机 ID>`，ZIP 校验通过后按 UUID 绑定显示名称。未指定名称时默认显示文件名中的随机 ID。同名快照可按创建时间和快照 ID 区分，恢复或删除使用快照 ID。默认展示名去掉 ZIP 文件名末尾的 `.zip`，不修改实际文件、目录快照名或手动指定的名称。清空展示名称后恢复默认显示。

创建和更新都接受 `tags` 字符串数组和最多 500 个字符的 `description`。标签去除首尾空白并按首次出现顺序去重，不接受空标签。传入 `[]` 清空标签，传入 `""` 或 `null` 清空描述。更新不会改动原文件。

列表和元数据响应中的 `source` 为只读。目录还原点为 `checkpoint`。按 Server Utilities 的命名规则，形如 `2026-12-23-02-56-25.zip` 的文件标为 `auto`，其他 ZIP（包括本接口创建的 UUID 文件）标为 `manual`。旧备份和外部导入的文件没有可靠的触发记录，实际来源可能与文件名推断不同。

批量删除示例为 `POST /api/v1/snapshot/delete?snapshot_id=UUID1&snapshot_id=UUID2`。传入不同的完整 UUID。整批预检失败时不删除任何快照。执行阶段按参数顺序逐个删除，出错即停止，已删除的快照无法撤销。遇到报错或超时请重新查询列表。

1. “开始创建快照”（202，`accepted=true`）表示新任务已提交，文件完成后才会在列表中显示 ready。提交请求重叠或达到并发上限时返回“当前正在创建其他快照”（HTTP 200，业务码 1103）。游戏服务报告已有备份时也返回同一业务码，并保留 `accepted=false`。默认同时允许 1 个创建任务，可用 gtnh.snapshot.max_concurrent 调整，仅统计手动任务。成功提交时 data.id 返回完整 UUID。列表包含 creating 和 failed，未就绪任务大小以 0 表示。内核每 5 秒检查创建中的任务，超过 gtnh.snapshot.create_timeout（默认 600 秒）且仍无有效文件则失败并释放手动名额，迟到的有效 ZIP 可恢复为 ready。缺少完成日志时，从开始日志时间起保护停服、恢复和删除，最长一个 create_timeout 窗口。仍检测到写入中的 ZIP 时继续保护。
2. 恢复时传入列表中的完整 id。服务须为 started 或 stopped。在线恢复会自动停服、切换并重启。恢复期间 server status 返回 restoring。需要改变服务状态的操作、资源清理、快照创建、删除、修改元数据、再次恢复及白名单增删均返回 HTTP 200 和业务码 1103 或 1203。快照列表和任务状态仍可查询。
3. 轮询 snapshot/status?operation_id=UUID。成功为 succeeded。启动失败时 succeeded_start_failed 表示存档已切换。failed 时查看 error，recovery_required 须先[人工核对目录](docs/deployment.md#快照部署与故障处理)。

每次成功切换会将原存档保存为目录快照，ID 等于本次 operation_id。可用同一个 restore 接口再次恢复。gtnh.snapshot.max_pre_restore 默认保留最近 5 份目录快照，ZIP 的保留由模组管理。文件身份变化后会分配新 ID，原有展示名称和描述不会继承。

SQLite 位于 runtime/gtnh/data.db。World/、visualprospecting/ 与 runtime/gtnh/snapshot/ 必须支持同一挂载内重命名。升级前停止旧 worker 并保留完整副本。旧接口已移除，不提供操作历史或独立回滚。

业务码 1201/200 表示未配置目录，1202/200 表示快照或任务不存在，1203/200 表示状态冲突，1204/200 表示存储不可用。服务业务码中，1101 表示引擎不可用，1102 表示目标不存在，1103 表示操作冲突，1104 表示超时，1105 表示结果未确认。

## 事件通知

使用 GET /api/v1/events 取得当前 stream_id 和 next_cursor，首次不返回历史消息。后续使用 GET /api/v1/events?after=123&limit=50，按事件 ID 递增读取，limit 允许 1–100，默认 50。返回 events、latest、next_cursor、has_more 和 reset。游标超过最新序号或早于保留范围时 reset 为 true。数据库重建或游标失效时从最新位置继续。事件保留 7 天，时间为 UTC。启停和重启被接受时返回 operation_id，可与阶段事件的 payload.operation_ids 匹配。事件包含快照名称等业务数据，接口没有鉴权，只允许可信内网访问。
