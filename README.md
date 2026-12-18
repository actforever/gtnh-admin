# redstinger

redstinger 是一个基于 Flask 的独立 HTTP 后端项目，用于承载按需增加的业务功能。项目不限定单一用途；每当需要新能力时，在 `src/` 中新增独立功能模块，并通过 HTTP 接口对外提供服务。

项目采用 Python 3.13、uv、Flask、Flask-Smorest 和 Marshmallow，通过 gevent 的 greenlet 协作处理 RCON 网络等待。MCP 协议适配和 AstrBot 插件属于独立客户端项目，不放入本后端。

## 功能模块

| 模块 | 用途 | 当前能力 | 开关 |
| --- | --- | --- | --- |
| `gtnh_admin` | 管理 GTNH 服务端 | Docker 生命周期控制、备份恢复、RCON 连接检测、玩家与白名单管理 | `gtnh.enabled`，默认开启 |
| `health_check` | HTTP 健康检查 | `GET /api/v1/health` | `health_check.enabled`，默认开启 |
| `utils` | 全项目共用工具 | 配置、请求 trace ID 与日志器 | 基础设施，无开关 |
| `common` | 全项目共用类及基础能力 | 统一 HTTP 响应和缓存模块占位 | 基础设施，无开关 |
| `clients` | 第三方 API 客户端封装 | 预留模块 | 基础设施，无开关 |

健康检查只说明 HTTP 服务能够响应，不检测 GTNH、数据库或 Redis。RCON 是 GTNH 模块内按请求连接游戏服的接口，可用于连接检测、玩家查询、白名单管理及触发 ServerUtilities 备份；GTNH 模块还负责服务启停、查询和删除备份、恢复及撤销。

模块依赖为 `control -> rcon` 与 `backup -> control + rcon`。control 使用 RCON list 判断应用是否就绪，backup 使用 control 确认停止条件并通过 RCON 触发服务端备份。

设置 `GTNH_ENABLED=false` 或 `HEALTH_CHECK_ENABLED=false` 可关闭对应业务模块。GTNH 启用时会注册 RCON、控制和备份接口，RCON 仅在调用时建立一次连接。环境变量优先于文件；关闭模块后应用不导入、初始化或注册相关接口，接口返回 404，也不出现在 OpenAPI 中，业务配置不参与校验。GTNH 与健康检查都关闭时应用仍可启动，文档由独立的 `app.docs.enabled` 控制。开关格式与校验边界见 [配置说明](docs/configuration.md)。

## 目录结构

```text
redstinger/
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
│   ├── gtnh_admin/
│   │   ├── api/
│   │   │   ├── control_api.py    # 生命周期动作接口
│   │   │   ├── backup_api.py     # 备份管理接口
│   │   │   └── rcon_api.py       # GTNH RCON 接口
│   │   ├── service/
│   │   │   ├── control_service.py # GTNHControl 与 Docker 驱动
│   │   │   ├── backup_service.py  # 备份索引、恢复与撤销
│   │   │   ├── backup_files.py    # ZIP 检查和解压
│   │   │   ├── rcon_service.py    # 固定 RCON 命令与结果解析
│   │   │   └── maintenance.py     # 跨进程维护锁
│   │   ├── schemas.py             # 控制、备份与 RCON Schema
│   │   └── model.py
│   ├── common/
│   │   ├── http/
│   │   │   ├── schemas.py        # ApiResponseSchema
│   │   │   └── api_response.py   # ok / fail / error / page 等
│   │   └── cache.py              # 缓存模块，未来接入 Redis
│   ├── utils/
│   │   ├── config.py             # 加载根目录 config.yaml
│   │   ├── runtime.py            # 共用运行目录
│   │   ├── trace_context.py
│   │   ├── log.py                # 日志实例与初始化
│   │   └── logger.py             # 带 trace ID 的日志格式
│   └── clients/
├── scripts/                     # Python / JS / sh / PowerShell 脚本
├── deploy/                      # 部署配置与启动入口
│   ├── gunicorn.conf.py          # Gunicorn/gevent 配置
│   ├── run_gunicorn.sh           # Gunicorn 启动脚本
│   └── run_werkzeug.py           # Werkzeug 开发服务入口
├── docker/
│   ├── Dockerfile
│   └── build.sh                 # 通过 PROXY_HOST 配置构建代理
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

配置文件指定 2 个 gevent worker、每个最多 64 个连接，并关闭预加载。不要添加 `--preload` 或覆盖为 sync worker。监听地址和端口仍按环境变量 > `config.yaml` 读取，默认 `127.0.0.1:8000`；需要监听所有 IPv4 接口时，可在上述启动命令前设置：

```sh
export APP_HOST=0.0.0.0
export APP_PORT=8000
```

启动后访问 `/api/v1/health` 和 `/docs` 验证服务，对应模块或文档开关须开启。前台运行时按 Ctrl+C 停止。Windows 本地使用上面的 `uv run python src/app.py`；生产容器按下节启动，镜像复用 `deploy/run_gunicorn.sh`，无需手动进入容器运行。

## 统一响应与模块约定

- 业务 API 的 JSON 响应使用 `code`、`message`、`data`；`data` 是对象或 `null`，成功业务码为 `0`。
- `common/http/schemas.py` 提供 `ApiResponseSchema`。模块可继承该模型，为 `data` 声明更具体的响应结构。
- `common/http/api_response.py` 提供 `ok`、`fail`、`error`、`unauthenticated`、`page`，集中定义通用业务码常量：`CODE_SUCCESS = 0`、`CODE_BAD_REQUEST = 400`、`CODE_UNAUTHENTICATED = 401`。HTTP 状态码使用标准库 `HTTPStatus`，与业务码分别传递；成功仍返回 HTTP 200、业务码 0，自定义业务码也可传入。
- 追踪标识仅通过 `X-Trace-ID` 请求头和响应头传递，不放入响应正文。有效入站 ID 原样复用，缺失或无效时生成 UUID；日志使用同一 ID。未来调用下游服务时显式传入此请求头，详见 [日志与追踪约定](docs/logging.md)。
- 每个业务模块按 `api → service → model` 分层。Controller 负责参数、业务异常到 HTTP 响应的映射；Service 负责业务逻辑并定义和抛出业务异常；Model 负责数据库实体。
- `common/cache.py` 目前仅保留模块位置，未来使用 Redis；初始化阶段无 Redis 依赖或伪缓存实现。
- 当前所有 HTTP 接口均公开，后续统一引入接口鉴权；RCON 密码仅用于后端连接服务端。新增破坏性操作时补齐确认、失败恢复与集成验证。

## 容器部署

在 Linux/NAS 上以项目根目录为构建上下文：

```sh
docker build -f docker/Dockerfile -t redstinger:local .
docker run --rm -p 8000:8000 redstinger:local
```

需要代理构建时，先填写 `docker/build.sh` 中的 `PROXY_HOST`，再执行 `sh docker/build.sh`。

镜像使用 Python 3.13、锁定的生产依赖及 Gunicorn/gevent，由非 root 用户运行，默认监听容器的 `0.0.0.0:8000`。生产配置为 2 个 gevent worker、每个 worker 连接上限 64，关闭应用预加载；保留镜像的 Gunicorn 启动方式。通过 `APP_NAME`、`APP_HOST`、`APP_PORT` 覆盖应用配置，Gunicorn 和健康探针读取同一配置；更改端口时同步调整 `-p` 映射。部署说明见 `docs/deployment.md`。本地初始化不执行 Docker 或 WSL；镜像构建及容器启动需在 Linux/NAS 验证。关闭健康检查模块时，Docker 启动必须加 `--no-healthcheck`；独立探针会明确报错，不会把停用状态当作健康。


## 日志

业务代码使用 `from utils.log import log`，支持 `log.info("状态: %s", status)`、字典消息及 `log.exception("操作失败")`。日志自动带上当前请求的 trace ID，Flask 未处理异常使用同一日志器。

默认输出到控制台；通过 `LOG_LEVEL` 设置最低级别，配置 `LOG_DIR` 后增加按天轮转的文件日志。`.env.example` 提供变量示例，应用不会自动读取 `.env`。详情见 [日志说明](docs/logging.md) 和 [配置说明](docs/configuration.md)。

## GTNH 生命周期

gtnh.enabled 控制模块初始化和全部控制接口；gtnh.control.driver 声明 Docker Engine 与容器启动配置。只使用 Engine 已有镜像，参数采用受限 Compose 风格，参见 [配置说明](docs/configuration.md#生命周期驱动)。

容器名使用 gtnh.control.driver.config.container.container_name（环境变量优先）。省略、null 或空字符串时读取 runtime/gtnh/container_name；首次生成 redstinger-gtnh-<UUID> 并持久化，重启后复用。以后配置名称时优先使用配置，已有备用名称文件保留。同名容器即为控制目标，无需 owner 标签。

| 方法与路径 | 行为 |
| --- | --- |
| GET /api/v1/gtnh/control/status | 查询服务状态 |
| GET /api/v1/gtnh/control/info | 控制器健康状态与响应耗时 |
| POST /api/v1/gtnh/control/validate | 检查并按需准备服务资源 |
| POST /api/v1/gtnh/control/start | 启动已有实例，缺失时先创建 |
| POST /api/v1/gtnh/control/stop | 停止服务，保留已有资源 |
| POST /api/v1/gtnh/control/restart | 重启服务，缺失时先创建 |
| POST /api/v1/gtnh/control/cleanup | 清理已停止服务的资源 |

POST validate 同步检查资源是否存在，缺失时创建，不启动服务。创建成功或已有资源时均返回 HTTP 200，data 为 null。该操作不检查游戏是否就绪。

POST cleanup 同步清理已停止服务的资源，HTTP 200 的 data.removed 表示本次是否实际删除。Docker 驱动只删除名称匹配且处于 created 或 exited 的容器。容器不存在时返回 removed=false，不执行创建。服务未停止、维护锁冲突或启动结果未确认时返回 409。清理会丢弃容器可写层和本地容器日志，保留镜像、卷与挂载目录。请先核对容器名称和数据挂载。清理后可继续轮询 status。

接口不接受参数或正文。start/stop/restart 先同步检查 Docker 状态，并在进程运行时可执行一次 RCON list 探测用于区分阶段。返回的 data.state 是提交前阶段，不是任务结果。accepted 表示本次是否创建任务；in_progress 表示服务仍处于启动、停止或重启阶段。

| 场景 | HTTP | 提示与行为 |
| --- | --- | --- |
| start 时进程运行且 ready=true | 200 | 服务已经启动，state=started，不创建任务 |
| start 时进程运行且 ready=false | 202 | 服务正在启动，state=starting，accepted=false、in_progress=true |
| start 时服务已停止 | 202 | 正在启动服务，state=stopped，并创建任务 |
| stop 时进程运行且 ready=true | 202 | 正在停止服务，state=started，并创建任务 |
| stop 时进程运行且 ready=false | 202 | 服务正在停止，state=stopping，并创建任务 |
| stop 时服务已停止 | 200 | 服务已经停止，state=stopped，不创建任务 |
| start、stop 或 restart 遇到 stopping | 202 | 服务正在停止，accepted=false、in_progress=true；启动或重启需等待停止完成 |

需要执行时 accepted=true、in_progress=true。各启停请求独立提交，启动、停止和重启受存档维护保护。单独停止遇到 404 按已停止处理。重启过程中目标消失、停止失败或超时均中止，不换用其他实例。创建遇到 409 时只重新查询一次准确名称，确认同名实例已出现才复用。其他 409 按冲突处理。

升级前请按[配置说明](docs/configuration.md)删除已移除的容器选项，保留旧键会导致 GTNH 配置校验失败。

DockerGTNHControl 创建容器时覆盖镜像入口和命令，直接运行 GTNH 的 Java 命令，无需修改整合包启动脚本。默认 jvm.xms 和 jvm.xmx 均为 12G。设置 `proxychains: true` 使用 proxychains4。镜像中程序名为 proxychains 时填写 `proxychains: proxychains`，也可指定容器内绝对路径。启用代理时需能读取 /etc/proxychains.conf。详见[部署示例](docs/deployment.md#docker-生命周期)。

validate 按准确名称检查容器，缺失时使用本地镜像创建，创建受共享维护锁和 engine.timeout 限制。start 和 restart 自动调用 validate。status 和 stop 在容器缺失时返回 stopped，不创建资源。已有容器沿用原配置，普通重启不会应用新的镜像、环境变量、端口或挂载。

status 的 data 包含 state、running、ready、checked_at。state 使用 starting、started、stopping、stopped、restarting、restoring、rolling_back、unavailable，对外文案分别为“服务正在启动”“服务已经启动”“服务正在停止”“服务已经停止”“服务正在重启”“服务正在恢复”“服务正在回滚”“服务状态异常”。running 只表示进程存在，ready 表示当前可以处理游戏命令。RCON 探测失败时 status 仍返回生命周期快照，ready=false，不向 control 接口暴露 RCON 错误细节。写接口的 data 仅含 accepted、in_progress、state；info 的 data 仅含 healthy、elapsed_ms。

runtime/gtnh/ 使用 container_name 保存自动生成的名称，container_name.lock 仅保护首次名称生成和持久化，多个 worker 共用。启动、停止和重启共享 maintenance.lock，恢复和撤销独占。旧 operation.lock、operation.json、owner、owner.lock 均不再使用，残留不影响运行。升级后重启所有 worker；Docker 部署须持久挂载可写 /app/runtime。

stop 使用容器或 Docker Engine 的默认停止宽限期，到期仍未退出则由 Engine 终止进程，stop 成功后保留容器、挂载目录和卷。后端任务超时不会取消 Engine 已收到的请求，也不自动重试。世界与配置仍须通过 volumes 持久化，镜像入口应能处理停止信号并及时保存，详见 [部署说明](docs/deployment.md)。

## GTNH RCON

RCON 代码位于 `gtnh_admin`，配置位于 `gtnh.rcon.host/port/password/timeout`，对应 `GTNH_RCON_HOST/PORT/PASSWORD/TIMEOUT`。接口随 `gtnh.enabled` 注册，每次调用独立建立并关闭连接。RCON 是控制与备份模块的基础依赖，密码必填且不能为空白。

| 方法与路径 | 用途 |
| --- | --- |
| GET /api/v1/gtnh/rcon/info | 返回 healthy、elapsed_ms（连接与认证耗时） |
| GET /api/v1/gtnh/rcon/list | 查询 online_count、max_players、players |
| GET /api/v1/gtnh/rcon/whitelist | 查询 count、players |
| GET /api/v1/gtnh/rcon/whitelist/list | 同上 |
| POST /api/v1/gtnh/rcon/whitelist/add?player_name=Steve | 添加白名单玩家 |
| POST /api/v1/gtnh/rcon/whitelist/remove?player_name=Steve | 移除白名单玩家 |
| POST /api/v1/gtnh/rcon/backup/start | 固定执行 `backup start`，无需参数 |

白名单增删在同一连接先执行 whitelist list，忽略玩家名大小写。成功返回 HTTP 200、业务码 0，data.whitelisted 表示最终成员状态，data.changed 表示本次是否确认修改。已满足目标时不发写命令，changed=false、response 为空字符串。实际发送写命令时保留原始回复。message 区分本次添加、移除和无需修改。预查失败不写入，写入结果未知时不自动重试。

白名单写操作仍通过 player_name 查询参数传名，改用 POST；GET/HEAD 返回 405，不执行命令。名字支持 1–16 位英文字母、数字、下划线。所有响应 no-store，不接受任意目标、凭据或命令。

密码缺失或空白时应用配置校验失败，不会启动 HTTP 服务。info 的 elapsed_ms 是连接、认证及关闭总耗时，不是游戏性能指标。白名单列表不代表白名单限制是否开启。

| 业务码 | HTTP | 含义 |
| --- | --- | --- |
| 1001 | 503 | 密码未配置，仅作为 Service 防御性错误 |
| 1002 | 502 | 认证失败 |
| 1003 | 502 | 连接失败或中断 |
| 1004 | 504 | 整次读取/连接操作超时 |
| 1005 | 502 | 查询回复格式无效 |
| 1006 | 502 | 明确拒绝写命令 |
| 1007 | 502 | 写入结果未知，先查白名单或备份列表，不自动重试 |
| 1008 | 422 | Service 玩家名无效 |

HTTP 参数校验使用标准 422 响应。JSON 仍为 code/message/data，trace ID 仅在 X-Trace-ID 头中。HTTP 当前公开，后续统一鉴权。

旧 /api/v1/rcon/* 已迁至 /api/v1/gtnh/rcon/* 并返回 404；RCON status、/api/v1/gtnh/{start,stop,status,restart} 已移除。顶层 rcon 配置、RCON_* 环境变量与扁平 control 配置须按 [迁移说明](docs/configuration.md#旧配置迁移) 更新。存档 /save 和性能监控暂未实现。


## GTNH 备份与恢复

GTNH 2.8.4 通过 ServerUtilities 创建备份。先设置 `gtnh.backup.server_dir` 或 `GTNH_BACKUP_SERVER_DIR`，指向后端可见的游戏根目录。留空时文件接口返回 1201/503，RCON 与控制接口照常工作。所有接口暂未鉴权，请只开放给可信管理员。

| 方法与路径 | 用法 |
| --- | --- |
| POST /api/v1/gtnh/rcon/backup/start | 独占维护窗口内确认服务 ready 后返回 202。新提交为 accepted=true，已有任务为 false，完成情况查列表 |
| GET /api/v1/gtnh/backup/list | 同步 backups/，返回 count、backups。按文件修改时间倒序，每项有 id、filename、display_name、description、created_at、size、status |
| POST /api/v1/gtnh/backup/metadata | JSON 传入 backup_id，以及可选的 display_name、description。仅更新展示元数据，不修改 ZIP 文件名 |
| POST /api/v1/gtnh/backup/delete?backup_id=UUID | 永久删除指定的 ready ZIP，成功返回 200 |
| POST /api/v1/gtnh/backup/restore?backup_id=UUID | 服务 stopped 或 started 时恢复 ready 备份，返回 202 和 operation_id |
| POST /api/v1/gtnh/backup/rollback?operation_id=UUID | 服务 stopped 或 started 时回到指定操作前的存档，同时保存当前进度，返回 202 和新 operation_id |
| GET /api/v1/gtnh/backup/history | data.operations 按提交顺序倒序列出恢复和回滚，含 created_at、action、state、source_operation_id、restart_after 和 can_rollback |
| GET /api/v1/gtnh/backup/status | 返回最新任务。用 operation_id 查询指定任务及其 restart_after、can_rollback |

filename 始终来自 ServerUtilities，只读且不可修改。display_name 默认为 filename，可用 metadata 接口改名；description 用于说明用途。两者绑定 backup_id，ZIP 内容或身份变化并获得新 UUID 后不会继承旧元数据。删除和恢复只接受列表中的 UUID。等待 pending 变为 ready 后重新取最新 ID。invalid 表示 ZIP 无效或不符合恢复要求。模组自动轮换后，消失的文件会从列表移除。创建备份时请等 ZIP 就绪后再停服。

1. 等待备份列表中的目标 ZIP 变为 ready。触发新备份要求 `status.ready=true`。调用 `POST /api/v1/gtnh/control/stop`，轮询控制接口 `status` 直到 `state=stopped`。
2. 恢复时传入列表中的 backup_id。回滚时从 history 中选取 can_rollback=true 的记录，传入它的 operation_id，可回到那次恢复或回滚**之前**的进度。
3. 轮询备份 `status?operation_id=...`。成功状态分别为 `succeeded` 和 `rolled_back`。请求前服务停止时，核对后手动启动；请求前服务运行时，任务会重新启动到 started。遇到 `failed` 查看 error，`recovery_required` 须先[人工核对目录](docs/deployment.md#备份部署与故障处理)。

restore 和 rollback 也接受 `state=started`。服务启动中、停止中、重启中或正在执行另一个存档操作时返回 409。运行中的服务会先完成备份校验和解压，再停止到 stopped、切换存档，最后重新启动到 started。请求前的终态记录在 `restart_after`。整个过程持有独占维护锁，control 写接口返回 409，control status 返回 restoring 或 rolling_back。

如果存档切换成功但重新启动失败，任务状态为 succeeded_start_failed 或 rolled_back_start_failed。此时世界已经切换，服务保持停止，切换前的世界仍作为可回滚点保留。

每个游戏目录默认保留最近 5 个成功操作的回滚点，由 `gtnh.backup.max_rollback_points` 配置。点在保留期内可重复选择。超出上限时清理最旧点的存档目录，历史记录仍可查询。失败任务不占名额。

SQLite 使用 `runtime/gtnh/data.db`，表 `backup` 保存 ZIP 索引，`backup_history` 保存恢复和回滚任务。升级前停止所有旧 worker 并备份运行目录，启动时自动迁移旧表名，详见[部署说明](docs/deployment.md#备份部署与故障处理)。切换范围为 `World/` 和 `visualprospecting/`，两者与 `runtime/gtnh/backup/` 须支持同一挂载内重命名。

业务码 1202/404 表示备份或任务不存在，1203/409 表示状态冲突，1204/503 表示存储不可用。控制器异常沿用 110x 业务码。
