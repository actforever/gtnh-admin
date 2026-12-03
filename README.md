# redstinger

redstinger 是一个基于 Flask 的独立 HTTP 后端项目，用于承载按需增加的业务功能。项目不限定单一用途；每当需要新能力时，在 `src/` 中新增独立功能模块，并通过 HTTP 接口对外提供服务。

项目采用 Python 3.13、uv、Flask、Flask-Smorest 和 Marshmallow。MCP 协议适配和 AstrBot 插件属于独立客户端项目，不放入本后端。

## 功能模块

| 模块 | 用途 | 初始化范围 |
| --- | --- | --- |
| `gtnh_management` | 管理 GTNH 服务端：启动、停止、备份、查询状态、添加白名单等 | 预留模块，后续逐项实现 |
| `health_check` | 提供 HTTP 健康检查 | 实现 `GET /health` |
| `utils` | 全项目共用工具 | 请求 trace ID 与日志器 |
| `common` | 全项目共用类及基础能力 | 统一 HTTP 响应和缓存模块占位 |
| `clients` | 第三方 API 客户端封装 | 预留模块 |

健康检查只说明 HTTP 服务能够响应，不检测 GTNH、数据库或 Redis。初始化阶段不连接这些外部服务，也不提供服务器管理操作。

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
│   ├── gtnh_management/          # GTNH 功能模块，待实现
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

应用名称和监听地址按环境变量 > 根目录 `config.yaml` 的优先级读取，字段 `app.name`、`app.host`、`app.port` 分别对应 `APP_NAME`、`APP_HOST`、`APP_PORT`，修改后重启生效。本地开发服务初始监听 `127.0.0.1:8000`。访问 `GET http://127.0.0.1:8000/health`：

```json
{
  "code": 0,
  "message": "ok",
  "data": {"status": "ok"}
}
```

OpenAPI 文档位于 `GET /openapi.json`。使用 Flask-Smorest 的 `Blueprint`，配合 `bp.arguments`、`bp.response` 和模块内的 `schemas.py` 声明接口契约。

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
- GTNH 管理接口后续实施时必须补齐鉴权及破坏性操作的确认、失败恢复与集成验证。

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
