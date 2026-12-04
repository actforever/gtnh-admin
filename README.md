# redstinger

redstinger 是一个基于 Flask 的独立 HTTP 后端项目，用于承载按需增加的业务功能。项目不限定单一用途；每当需要新能力时，在 `src/` 中新增独立功能模块，并通过 HTTP 接口对外提供服务。

项目采用 Python 3.13、uv、Flask、Flask-Smorest 和 Marshmallow，通过 gevent 的 greenlet 协作处理 RCON 网络等待。MCP 协议适配和 AstrBot 插件属于独立客户端项目，不放入本后端。

## 功能模块

| 模块 | 用途 | 当前能力 | 开关 |
| --- | --- | --- | --- |
| `gtnh_admin` | 管理 GTNH 服务端 | 按需启用 Docker 生命周期控制 | `gtnh.enabled`，默认开启 |
| `rcon` | Minecraft RCON | 连接检测、玩家查询、白名单增删 | `rcon.enabled`，默认开启 |
| `health_check` | HTTP 健康检查 | `GET /api/v1/health` | `health_check.enabled`，默认开启 |
| `utils` | 全项目共用工具 | 配置、请求 trace ID 与日志器 | 基础设施，无开关 |
| `common` | 全项目共用类及基础能力 | 统一 HTTP 响应和缓存模块占位 | 基础设施，无开关 |
| `clients` | 第三方 API 客户端封装 | 预留模块 | 基础设施，无开关 |

健康检查只说明 HTTP 服务能够响应，不检测 GTNH、数据库或 Redis。独立 RCON 模块按请求连接配置的服务端；容器启停跟随 GTNH 模块开关。存档、备份和性能监控尚未实现。

设置 `GTNH_ENABLED=false`、`RCON_ENABLED=false` 或 `HEALTH_CHECK_ENABLED=false` 可关闭对应业务模块，环境变量优先于文件。关闭后应用不导入、初始化或注册该模块，接口返回 404，也不出现在 OpenAPI 中；该模块的业务配置和业务环境变量不参与校验。三个模块都关闭时应用仍可启动，文档由独立的 `app.docs.enabled` 控制。开关格式与校验边界见 [配置说明](docs/configuration.md)。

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
│   │   ├── api.py                # 生命周期动作接口
│   │   ├── service.py            # GTNHControl 与 Docker 驱动
│   │   ├── schemas.py
│   │   └── model.py
│   ├── rcon/
│   │   ├── api.py                # 独立 RCON 接口
│   │   ├── service.py            # 固定命令与结果解析
│   │   ├── schemas.py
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

业务代码使用 `from utils.log import log`，支持 `log.info("状态：%s", status)`、字典消息及 `log.exception("操作失败")`。日志自动带上当前请求的 trace ID，Flask 未处理异常使用同一日志器。

默认输出到控制台；通过 `LOG_LEVEL` 设置最低级别，配置 `LOG_DIR` 后增加按天轮转的文件日志。`.env.example` 提供变量示例，应用不会自动读取 `.env`。详情见 [日志说明](docs/logging.md) 和 [配置说明](docs/configuration.md)。

## GTNH 生命周期

gtnh.enabled 统一控制模块初始化和全部控制接口；启用后使用 gtnh.control.driver 对象选择驱动和启动配置。Docker 使用 Engine 已有镜像，参数采用受限 Compose 风格，参见 [配置示例](config.example.yaml)。

container 支持 working_dir、user、hostname、init、tty、stdin_open、read_only、内存/CPU/PID 限制、dns、extra_hosts、labels 和 restart；对应字段与环境变量见 [容器配置说明](docs/configuration.md#生命周期驱动)。例如在 gtnh.control.driver.config.container 下设置 working_dir: /server。修改启动参数后需要重建容器才生效。

| 方法与路径 | 行为 |
| --- | --- |
| GET /api/v1/gtnh/control/status | 同步查询当前服务状态 |
| GET /api/v1/gtnh/control/info | 控制器健康、Engine URL 和精简引擎信息 |
| POST /api/v1/gtnh/control/start | 先查状态；已运行直接提示，否则后台创建并运行 |
| POST /api/v1/gtnh/control/stop | 先查状态；不存在直接提示，否则后台停止并删除，保留挂载数据与卷 |
| POST /api/v1/gtnh/control/restart | 后台停止、删除，再创建运行 |

控制接口不接受查询参数或正文。start/stop 在跨 worker 互斥锁内同步调用 status：已运行的 start 返回“服务已经启动”，容器不存在的 stop 返回“服务已经停止”；两者均为 HTTP 200、业务码 0、accepted=false、in_progress=false、operation=null，不创建任务。容器已退出但仍存在时，stop 继续异步清理；start 提示状态冲突，需先 stop 清理。

需要执行时返回 HTTP 202、accepted=true、in_progress=true；已有预检查或启停操作时返回 202、accepted=false、in_progress=true 与等待提示。operation 返回已派发的当前任务，预检查尚未创建任务时为 null。查询失败直接返回错误，不派发任务。后台启停仍异步，业务码 0 不代表启停已完成。

status 只返回 state、running、container_id、checked_at，不再返回 operation，也不读写任务记录。通过 state 查询服务是否运行或已删除；后台失败详情保存在 runtime/gtnh/operation.json。status 同步执行只读 Engine 查询，不派发任务、不等待启停锁，网络等待受 engine.timeout 限制。state=absent 表示容器不存在；running 不表示游戏已经就绪。info 返回控制器健康，RCON info 可另查游戏连接。

启动时创建根 runtime/，GTNH 使用 runtime/gtnh/，内含归属标识、跨 worker 操作锁及最近任务记录，已被 Git 忽略。Docker 提供可写 /app/runtime，部署须持久挂载。worker 中断的任务不自动恢复或重试。

仅操作配置目标，拒绝接管同名外部容器，不强杀，不删除卷。stop 会删除容器可写层，世界和配置必须通过 volumes 持久化。配置与故障处理见 [配置说明](docs/configuration.md)、[部署说明](docs/deployment.md)。

## 独立 Minecraft RCON

模块位于 src/rcon，配置为 rcon.enabled、host、port、password、timeout，对应 RCON_ENABLED/HOST/PORT/PASSWORD/TIMEOUT。它独立于 GTNH，可用于兼容当前命令及英文回复格式的其他 Minecraft 服务端。

| 方法与路径 | 用途 |
| --- | --- |
| GET /api/v1/rcon/info | 返回 host、port、healthy、connected、authenticated、elapsed_ms |
| GET /api/v1/rcon/list | 查询 online_count、max_players、players |
| GET /api/v1/rcon/whitelist | 查询 count、players |
| GET /api/v1/rcon/whitelist/list | 同上 |
| POST /api/v1/rcon/whitelist/add?player_name=Steve | 添加白名单玩家 |
| POST /api/v1/rcon/whitelist/remove?player_name=Steve | 移除白名单玩家 |

移除白名单采用幂等语义：玩家已不在名单或已被移除均返回 HTTP 200、业务码 0、whitelisted=false，message 为“玩家不在白名单中或已被移除”。data.response 保留服务端原始回复；权限不足、网络失败与未知回复仍返回错误，不自动重试。

写操作仍通过 player_name 查询参数传名，改用 POST；GET/HEAD 返回 405，不执行命令。名字支持 1–16 位英文字母、数字、下划线。所有响应 no-store，不接受任意目标、凭据或命令。

密码为空时接口仍注册，调用返回 1001/503；rcon.enabled=false 才移除接口。info 的 elapsed_ms 是连接、认证及关闭总耗时，不是游戏性能指标。白名单列表不代表白名单限制是否开启。

| 业务码 | HTTP | 含义 |
| --- | --- | --- |
| 1001 | 503 | 密码未配置 |
| 1002 | 502 | 认证失败 |
| 1003 | 502 | 连接失败或中断 |
| 1004 | 504 | 整次读取/连接操作超时 |
| 1005 | 502 | 查询回复格式无效 |
| 1006 | 502 | 明确拒绝白名单修改 |
| 1007 | 502 | 写入结果未知，先查名单，不自动重试 |
| 1008 | 422 | Service 玩家名无效 |

HTTP 参数校验使用标准 422 响应。JSON 仍为 code/message/data，trace ID 仅在 X-Trace-ID 头中。HTTP 当前公开，后续统一鉴权。

旧 /api/v1/gtnh/rcon/*、RCON status、/api/v1/gtnh/{start,stop,status,restart} 已移除。旧 gtnh.rcon_*、GTNH_RCON_* 与扁平 control 配置须按 [迁移说明](docs/configuration.md#旧配置迁移) 更新。存档 /save、备份和性能监控暂未实现。
