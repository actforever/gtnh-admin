# redstinger

redstinger 是一个基于 Flask 的独立 HTTP 后端项目，用于承载按需增加的业务功能。项目不限定单一用途；每当需要新能力时，在 `src/` 中新增独立功能模块，并通过 HTTP 接口对外提供服务。

项目采用 Python 3.13、uv、Flask、Flask-Smorest 和 Marshmallow。MCP 协议适配和 AstrBot 插件属于独立客户端项目，不放入本后端。

## 功能模块

| 模块 | 用途 | 初始化范围 |
| --- | --- | --- |
| `gtnh_admin` | 管理 GTNH 服务端 | 已实现 RCON 在线玩家查询，其余能力后续增加 |
| `health_check` | 提供 HTTP 健康检查 | 实现 `GET /api/v1/health` |
| `utils` | 全项目共用工具 | 请求 trace ID 与日志器 |
| `common` | 全项目共用类及基础能力 | 统一 HTTP 响应和缓存模块占位 |
| `clients` | 第三方 API 客户端封装 | 预留模块 |

健康检查只说明 HTTP 服务能够响应，不检测 GTNH、数据库或 Redis。GTNH 在线玩家接口按请求连接配置的 RCON 服务；启动、停止、备份、白名单管理尚未实现。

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
│   │   ├── api.py                # 在线玩家查询接口
│   │   ├── schemas.py            # 玩家列表响应模型
│   │   ├── model.py              # 暂无数据库实体
│   │   └── service/
│   │       └── rcon_service.py   # RCON 连接、list 命令与结果解析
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

使用 Windows 本地 uv 和 Python 3.13：

```powershell
uv sync --locked --group dev
if (-not (Test-Path -LiteralPath config.yaml)) {
    Copy-Item -LiteralPath config.example.yaml -Destination config.yaml
}
uv run python src/app.py
```

应用名称和监听地址按环境变量 > 根目录 `config.yaml` 的优先级读取，字段 `app.name`、`app.host`、`app.port` 分别对应 `APP_NAME`、`APP_HOST`、`APP_PORT`，修改后重启生效。本地开发服务初始监听 `127.0.0.1:8000`。访问 `GET http://127.0.0.1:8000/api/v1/health`：

```json
{
  "code": 0,
  "message": "ok",
  "data": {"status": "ok"}
}
```

接口文档默认开启，浏览器访问 `http://127.0.0.1:8000/api/v1/docs` 查看 Swagger UI，可按模块浏览接口、查看参数和响应模型，并通过 **Try it out → Execute** 在线调用。页面读取 `/api/v1/openapi.json`，新接口通过 Flask-Smorest 的 `Blueprint`、`bp.arguments`、`bp.response` 和 Marshmallow Schema 声明后自动展示，无需单独维护接口列表。

通过 `app.docs.enabled: false` 或环境变量 `APP_DOCS_ENABLED=false` 关闭文档，重启后 `/api/v1/docs` 和 `/api/v1/openapi.json` 均返回 404，业务接口和健康检查不受影响；环境变量优先。

Swagger UI 的 JavaScript/CSS 固定使用 jsDelivr 上的 5.36.0，浏览器需能访问该 CDN；OpenAPI JSON 和 API 请求由当前后端提供，已关闭外部在线校验器。离线环境可后续改为本地托管静态资源。

```powershell
uv run pytest
uv run ruff check .
uv run ruff format --check .
```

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

镜像使用 Python 3.13、锁定的生产依赖及 Gunicorn，默认监听容器的 `0.0.0.0:8000`，由非 root 用户运行。通过 `APP_NAME`、`APP_HOST`、`APP_PORT` 覆盖应用配置，Gunicorn 和健康探针读取同一配置；更改端口时同步调整 `-p` 映射。部署说明见 `docs/deployment.md`。本地初始化不执行 Docker 或 WSL；镜像构建及容器启动需在 Linux/NAS 验证。


## 日志

业务代码使用 `from utils.log import log`，支持 `log.info("状态：%s", status)`、字典消息及 `log.exception("操作失败")`。日志自动带上当前请求的 trace ID，Flask 未处理异常使用同一日志器。

默认输出到控制台；通过 `LOG_LEVEL` 设置最低级别，配置 `LOG_DIR` 后增加按天轮转的文件日志。`.env.example` 提供变量示例，应用不会自动读取 `.env`。详情见 [日志说明](docs/logging.md) 和 [配置说明](docs/configuration.md)。

## 查询 GTNH 在线玩家

在 `config.yaml` 配置 `gtnh.rcon_host`、`rcon_port`、`rcon_password`、`rcon_timeout`，对应 `GTNH_RCON_*` 环境变量优先；字段和默认值见 [配置说明](docs/configuration.md)。RCON 密码留空时仅禁用该查询，不影响 HTTP 启动和健康检查。

调用 `GET /api/v1/gtnh/players`，当前不需要接口鉴权，也不接受连接参数或自定义命令。成功示例：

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
| 1004 | 504 | 网络操作超时 |
| 1005 | 502 | 回复或玩家列表格式无效 |

错误正文仍为 `code`、`message`、`data`，追踪标识位于 `X-Trace-ID` 响应头。当前解析原版英文 `list` 回复，模组或语言修改的格式需按实际输出适配；实际 GTNH/NAS 连接验收见 [部署说明](docs/deployment.md)。
