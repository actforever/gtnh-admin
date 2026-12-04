# redstinger

redstinger 是一个基于 Flask 的独立 HTTP 后端项目，用于承载按需增加的业务功能。项目不限定单一用途；每当需要新能力时，在 `src/` 中新增独立功能模块，并通过 HTTP 接口对外提供服务。

项目采用 Python 3.13、uv、Flask、Flask-Smorest 和 Marshmallow，通过 gevent 的 greenlet 协作处理 RCON 网络等待。MCP 协议适配和 AstrBot 插件属于独立客户端项目，不放入本后端。

## 功能模块

| 模块 | 用途 | 当前能力 | 开关 |
| --- | --- | --- | --- |
| `gtnh_admin` | 管理 GTNH 服务端 | RCON 查询与白名单增删、按需启用 Docker 生命周期控制 | `gtnh.enabled`，默认开启 |
| `health_check` | HTTP 健康检查 | `GET /api/v1/health` | `health_check.enabled`，默认开启 |
| `utils` | 全项目共用工具 | 配置、请求 trace ID 与日志器 | 基础设施，无开关 |
| `common` | 全项目共用类及基础能力 | 统一 HTTP 响应和缓存模块占位 | 基础设施，无开关 |
| `clients` | 第三方 API 客户端封装 | 预留模块 | 基础设施，无开关 |

健康检查只说明 HTTP 服务能够响应，不检测 GTNH、数据库或 Redis。GTNH RCON 接口按请求连接配置的服务端；容器启停由独立开关控制。存档、备份和性能监控尚未实现。

设置 `GTNH_ENABLED=false` 或 `HEALTH_CHECK_ENABLED=false` 可关闭对应业务模块，环境变量优先于文件。关闭后应用不导入、初始化或注册该模块，接口返回 404，也不出现在 OpenAPI 中；该模块的业务配置和业务环境变量不参与校验。两个模块都关闭时应用仍可启动，文档由独立的 `app.docs.enabled` 控制。开关格式与校验边界见 [配置说明](docs/configuration.md)。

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
│   │   │   ├── cron_api.py       # RCON 查询与白名单接口
│   │   │   └── control_api.py    # 生命周期接口
│   │   ├── schemas.py            # GTNH 参数与响应模型
│   │   ├── model.py              # 暂无数据库实体
│   │   └── service/
│   │       ├── control_service.py # 生命周期策略与 Docker 驱动
│   │       └── rcon_service.py   # RCON 连接、固定命令与结果解析
│   ├── common/
│   │   ├── http/
│   │   │   ├── schemas.py        # ApiResponseSchema
│   │   │   └── api_response.py   # ok / fail / error / page 等
│   │   └── cache.py              # 缓存模块，未来接入 Redis
│   ├── utils/
│   │   ├── config.py             # 加载根目录 config.yaml
│   │   ├── trace_context.py
│   │   ├── log.py                # 日志实例与初始化
│   │   └── logger.py             # 带 trace ID 的日志格式
│   └── clients/
├── scripts/                     # Python / JS / sh / PowerShell 脚本
│   └── build.sh                 # 通过 PROXY_HOST 配置构建代理
├── deploy/                      # 部署资源
├── docker/
│   └── Dockerfile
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

PYTHONPATH=src uv run gunicorn \
  --config docker/gunicorn.conf.py \
  --access-logfile - \
  --error-logfile - \
  'app:create_app()'
```

`PYTHONPATH=src` 让配置文件与应用能导入源码模块；`app:create_app()` 表示导入 `src/app.py` 并调用应用工厂。Gunicorn 不执行该文件的 `__main__` 分支，而是由 gevent worker 完成 monkey patch 后加载应用。

配置文件指定 2 个 gevent worker、每个最多 64 个连接，并关闭预加载。不要添加 `--preload` 或覆盖为 sync worker。监听地址和端口仍按环境变量 > `config.yaml` 读取，默认 `127.0.0.1:8000`；需要监听所有 IPv4 接口时，可在上述启动命令前设置：

```sh
export APP_HOST=0.0.0.0
export APP_PORT=8000
```

启动后访问 `/api/v1/health` 和 `/docs` 验证服务，对应模块或文档开关须开启。前台运行时按 Ctrl+C 停止。Windows 本地使用上面的 `uv run python src/app.py`；生产容器按下节启动，镜像已配置 Gunicorn 命令，无需手动进入容器运行。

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

需要代理构建时，先填写 `scripts/build.sh` 中的 `PROXY_HOST`，再执行 `sh scripts/build.sh`。

镜像使用 Python 3.13、锁定的生产依赖及 Gunicorn/gevent，由非 root 用户运行，默认监听容器的 `0.0.0.0:8000`。生产配置为 2 个 gevent worker、每个 worker 连接上限 64，关闭应用预加载；保留镜像的 Gunicorn 启动方式。通过 `APP_NAME`、`APP_HOST`、`APP_PORT` 覆盖应用配置，Gunicorn 和健康探针读取同一配置；更改端口时同步调整 `-p` 映射。部署说明见 `docs/deployment.md`。本地初始化不执行 Docker 或 WSL；镜像构建及容器启动需在 Linux/NAS 验证。关闭健康检查模块时，Docker 启动必须加 `--no-healthcheck`；独立探针会明确报错，不会把停用状态当作健康。


## 日志

业务代码使用 `from utils.log import log`，支持 `log.info("状态：%s", status)`、字典消息及 `log.exception("操作失败")`。日志自动带上当前请求的 trace ID，Flask 未处理异常使用同一日志器。

默认输出到控制台；通过 `LOG_LEVEL` 设置最低级别，配置 `LOG_DIR` 后增加按天轮转的文件日志。`.env.example` 提供变量示例，应用不会自动读取 `.env`。详情见 [日志说明](docs/logging.md) 和 [配置说明](docs/configuration.md)。

## GTNH 生命周期

启用 `gtnh.control.enabled` 并填写 `gtnh.control.container_name` 后，可控制指定 Docker Engine 上已有的容器。该功能默认关闭，关闭时不导入 Docker SDK，也不注册相应路由或 Swagger 条目。父开关 `gtnh.enabled` 对整个模块生效。

| 方法与路径 | 行为 |
| --- | --- |
| `GET /api/v1/gtnh/status` | 查询容器状态 |
| `POST /api/v1/gtnh/start` | 启动，已运行时直接返回 |
| `POST /api/v1/gtnh/stop` | 请求停止，已停止时直接返回 |
| `POST /api/v1/gtnh/restart` | 确认停止后启动，原本已停止时直接启动 |

请求无需参数或正文。成功时 `data` 形如 `{"driver":"docker","state":"running","running":true}`。容器运行时 GTNH 可能仍在加载，可另查 `/api/v1/gtnh/rcon/status` 确认 RCON 登录。启停不依赖 RCON 密码。

HTTP 当前无鉴权。启用前请限制访问来源，并验证容器能正常保存世界、响应停止信号。具体配置、错误处理和验收见 [配置说明](docs/configuration.md#生命周期驱动) 和 [部署说明](docs/deployment.md#docker-生命周期控制)。

## GTNH RCON 接口

在 `config.yaml` 配置 `gtnh.rcon_host`、`rcon_port`、`rcon_password`、`rcon_timeout`，对应 `GTNH_RCON_*` 环境变量优先；字段和默认值见 [配置说明](docs/configuration.md)。`gtnh.enabled=false` 会移除整个模块的接口；模块启用但 RCON 密码留空时，接口仍注册，调用返回业务码 1001 / HTTP 503，不影响 HTTP 启动和已启用的健康检查。`rcon_timeout` 是整次连接、认证和命令操作共用的总秒数，默认 5 秒，同时作为客户端 socket 超时值。

接口统一位于 `/api/v1/gtnh/rcon`，当前公开访问，不接受连接参数或自定义命令；旧的 `/api/v1/gtnh/players` 已移除。

| 方法与相对路径 | 用途 | 成功响应的 data |
| --- | --- | --- |
| `GET /status` | 仅连接并登录，检测 RCON 是否可用 | `connected: true`、`authenticated: true`、非负的 `elapsed_ms` |
| `GET /list` | 执行 `list`，查询在线玩家 | `online_count`、`max_players`、`players` |
| `GET /whitelist` | 查询白名单 | `count`、`players` |
| `GET /whitelist/list` | 与 `/whitelist` 相同 | `count`、`players` |
| `GET /whitelist/add?player_name=Steve` | 添加白名单玩家 | `player_name`、`whitelisted: true`、`response` |
| `GET /whitelist/remove?player_name=Steve` | 移除白名单玩家 | `player_name`、`whitelisted: false`、`response` |

`response` 是服务端的成功回复文本。白名单查询只返回名单，不表示白名单功能是否开启；旧版回复中的 `seen` 也不是人数上限。`/status` 检测连接和认证，不代表游戏性能。

白名单增删按当前接口约定使用 GET，请求即执行修改；客户端不要预取或自动重试这些地址。所有 RCON 响应均带 `Cache-Control: no-store`，写端点拒绝 HEAD 并返回 405。用户名只能包含 1 至 16 个英文字母、数字或下划线，兼容早期单字符、双字符名称；缺少必填参数、非法值或未知查询参数返回 422。

`GET /api/v1/gtnh/rcon/list` 成功示例：

```json
{
  "code": 0,
  "message": "ok",
  "data": {
    "online_count": 2,
    "max_players": 20,
    "players": ["Steve", "Alex"]
  }
}
```

| 业务码 | HTTP 状态 | 含义 |
| --- | --- | --- |
| 1001 | 503 | 未配置 RCON 密码 |
| 1002 | 502 | RCON 登录失败 |
| 1003 | 502 | 连接失败或中断 |
| 1004 | 504 | 连接、登录或读取操作超过 RCON 时限 |
| 1005 | 502 | 查询回复或名单格式无效 |
| 1006 | 502 | 服务端明确拒绝命令 |
| 1007 | 502 | 写命令发出后结果未知，需先查询白名单确认 |
| 1008 | 422 | Service 拒绝非法玩家名 |
| 422 | 422 | HTTP 查询参数校验失败 |

业务码与 HTTP 状态分别表示业务结果和 HTTP 结果。写入后超时、断线、协议异常或无法识别回复不会被当作明确失败，也不会自动重试；应先查询白名单，再决定下一次操作。

错误正文仍为 `code`、`message`、`data`，追踪标识位于 `X-Trace-ID` 响应头。名单解析支持原版英文旧/新格式、颜色码和逗号或 `and` 分隔，模组或语言修改的格式需按实际输出适配。性能接口未来放在 `/api/v1/gtnh` 下；存档 `/save` 和文件备份尚未实现。实际 GTNH/NAS 验收见 [部署说明](docs/deployment.md)。
