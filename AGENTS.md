# Agent 项目指引

## 范围与技术栈

- redstinger 是独立 HTTP 后端，采用 Python 3.13、uv、Flask、Flask-Smorest、Marshmallow，使用 Gunicorn/gevent 的 greenlet 协作处理阻塞网络 I/O，不引入 asyncio。
- 新功能按需增加到 `src/` 下的独立模块。MCP 和 AstrBot 协议适配属于其他项目。
- 已实现健康检查、共享响应工具及 `gtnh_admin` 的 RCON 连接检测、在线玩家查询、白名单查询和增删；通用 `clients`、Redis 缓存仍为占位，GTNH 已支持可选的 Docker 生命周期控制。存档、备份和性能监控尚未实现。
- 不引入未使用的数据库、Redis 依赖或业务抽象。架构、命令、配置改变时同步更新 README、本文及相关文档。

## 模块与 MVC

- 每个业务模块有独立目录，包含 `api.py`、`service.py`、`model.py`、`schemas.py`。规模增大时可将各层拆成同名包。
- 每个业务模块使用 `<对应配置节>.enabled`，缺省为 `true`；当前为 `gtnh.enabled`、`health_check.enabled`，环境变量分别为 `GTNH_ENABLED`、`HEALTH_CHECK_ENABLED`。必须先判断开关，再导入和初始化模块、注册路由/hooks/OpenAPI，不在应用顶层预先导入停用模块。
- 停用模块只保留 `{"enabled": false}` 配置，跳过业务字段与业务环境变量校验，包括无效值和未知业务字段；仍校验 YAML 语法、全局 app、根未知字段、模块映射结构及 enabled 本身。先覆盖环境变量再校验 enabled，合法环境值可替换文件中的错误开关值。
- YAML 开关须为布尔值；对应环境变量只接受大小写不敏感的 `true`/`false`，拒绝空值、额外空白和 `1`/`0`。两个业务模块均关闭也能启动；`common`、`utils`、`clients` 不设开关，`app.docs.enabled` 保持独立。
- `api` 是 Controller 层：使用 Flask-Smorest 的 Blueprint 声明端点，调用 Service，集中捕获该次调用实际可能抛出的业务异常，并按异常类型映射到统一响应和合适的 HTTP 状态码。不要吞掉未知异常或返回内部堆栈。
- `service` 是 Service 层：实现业务逻辑，定义及抛出业务异常；不要依赖 Flask 请求、响应对象。
- `model` 是 Model 层：声明数据库实体类。没有持久化需求时保持为空，不为分层而添加数据库依赖。
- `schemas.py` 使用 Marshmallow 的 `Schema`、`fields`、`validate` 等声明输入和输出，按接口契约选择 `INCLUDE` 等未知字段策略；不要对所有请求默认放行未知字段。
- 用 `bp.arguments` 校验请求，用 `bp.response` 声明返回格式和 OpenAPI 文档。例如：

```python
@bp.route("/tool/result", methods=["POST"])
@bp.arguments(ToolResultSchema)
@bp.response(200, ChatReplyResponseSchema, description="提交工具执行结果")
def submit_tool_result(arguments): ...
```

- 公共响应位于 `common/http/schemas.py` 和 `common/http/api_response.py`，正文统一包含 `code`、`message`、`data`，不包含 `trace_id`。具体响应可继承 `ApiResponseSchema` 细化 `data`。
- 通用业务响应码集中定义为 `api_response.py` 中的 `CODE_*` 常量，调用时复用常量；新增模块业务码也应使用具名常量。HTTP 状态使用标准库 `HTTPStatus`，与业务码分别传递，不要求两者数值一致。
- 追踪标识统一使用 `X-Trace-ID` 请求/响应头：合法上游值原样复用，缺失或无效时生成 UUID。仅接受 1 至 128 个 ASCII 字符，首字符为字母或数字，其余可含字母、数字、点、下划线、连字符；每请求单独缓存，不可用于鉴权或幂等。新增下游客户端须显式传递 `get_trace_id()`，OpenAPI 同步说明请求头和响应头。
- 返回 Flask Response 时，Flask-Smorest 不再执行 Schema 序列化；确保运行时输出与声明相符。
- 业务日志统一使用 `from utils.log import log`，默认控制台输出，`LOG_DIR` 非空才启用文件；应用工厂初始化日志，Flask 异常日志共享 trace ID。不重复捕获并记录同一未处理异常，不记录密钥或敏感请求体。日志配置改变时同步更新 `docs/configuration.md`、`docs/logging.md` 和 `.env.example`。
- 应用配置由 `utils/config.py` 按环境变量 > 根目录 `config.yaml` 合并后校验，变量名使用大写下划线（`APP_*`、`GTNH_*`、`HEALTH_CHECK_*`）。文件路径不能依赖当前工作目录。真实 `config.yaml` 由 Git 忽略；仓库维护带注释的 `config.example.yaml`，Docker 只复制示例为容器默认配置。Flask、本地启动、Gunicorn 和健康探针共用配置。新增字段同步覆盖规则、校验、文档和测试，测试不得依赖开发机真实配置。
- 缓存代码归 `common/cache.py`，未来使用 Redis；通用工具归 `utils`，第三方 API 封装归 `clients`。
- 脚本、部署资源、文档分别归根目录 `scripts/`、`deploy/`、`docs/`；Dockerfile 位于 `docker/`。

## 开发与验证

- 使用 Windows 本地 uv，不使用 WSL。
- 安装：`uv sync --locked --group dev`。
- 本地启动：`uv run python src/app.py`，在导入 Flask 与网络依赖前执行 gevent monkey patch，然后运行 `gevent.pywsgi.WSGIServer`；不要改回 Flask 内置开发服务器。
- 生产使用镜像现有 Gunicorn 入口，`worker_class="gevent"`、`workers=2`、`worker_connections=64`、`preload_app=False`；由 worker 在加载应用前 patch，不使用 `--preload` 或覆盖为 sync worker。
- 验证：`uv run pytest`、`uv run ruff check .`、`uv run ruff format --check .`。
- 针对行为变化添加必要验证；破坏性操作必须有失败和集成测试。
- gevent 并发测试在 Windows 本地隔离子进程中执行，使用回环假 RCON 与真实 gevent HTTP 请求，避免 monkey patch 污染 pytest 主进程；Linux Gunicorn、Docker 和真实 GTNH 仍由用户验收。
- 容器使用 Docker Hub 官方 Python 基础镜像，通过 pip 安装固定版本 uv，不引用 GHCR 镜像。
- Linux/NAS 代理构建入口为 `sh scripts/build.sh`，先填写脚本内的 `PROXY_HOST`。代理通过预定义 build args 传入，不写入 Dockerfile 的 ENV。
- 本地不调用 Docker（包括 config）。镜像构建和 Linux/NAS/GTNH 验收由用户在部署环境完成；准确记录未验证内容。
- `health_check.enabled=false` 时健康接口为 404，Docker 部署必须禁用镜像探针（`--no-healthcheck`）；独立探针检测到模块关闭后明确失败且不发送 HTTP，不伪装健康。
- 不提交虚拟环境、密钥、环境文件、缓存、日志或 IDE 状态。按当前用户要求，HTTP 接口暂不鉴权，未来统一实现；不设置独立 GTNH API token，不提供通用 shell、任意 RCON 命令或任意路径接口。

## Git 提交规范

- 保留存储库所有者配置的 Git 身份作为提交作者和提交者，不改写全局或本地身份，不用 Codex 身份替代所有者。
- 在 Codex 协助下创建的每个提交中添加以下 trailer：

```text
Co-authored-by: Codex <codex@openai.com>
```

- 提交标题使用 `提交目的: 提交说明` 格式，说明简洁准确。目的包括：
  - `ftr`：功能提交。
  - `fix`：修复提交。
  - `chore`：杂务提交，例如追加日志、添加注释。
  - `refactor`：重构提交。
  - `init`：项目或模块初始化提交。
- 默认不自动创建 Git 提交。只有用户明确要求创建提交时才执行，功能开发或修改请求本身不代表提交授权，历史授权也不自动延续到后续任务。
- 工作区存在多项变更时，按修改目的拆分提交。不同目的的修改必须分别创建提交，每个提交保持内容内聚。同一文件包含不同目的的修改时，按变更块分别暂存。
- 只暂存本次工作相关文件，不覆盖或提交用户已有修改。


## GTNH RCON 接口

- 文档开关为嵌套配置 `app.docs.enabled`，环境变量为 `APP_DOCS_ENABLED`，默认开启；关闭时同时停用 Swagger UI 和 OpenAPI JSON，业务接口和健康探针不受影响，修改后需重启。
- 业务 Blueprint 在应用工厂统一添加 `/api/v1` 前缀，健康检查为 `/api/v1/health`，OpenAPI 为 `/api/v1/openapi.json`，Swagger UI 独立使用根路径 `/docs`；界面由现有 Schema 与 Blueprint 自动生成，端点 docstring 提供摘要；变更路径时同步健康探针、文档和测试。
- `gtnh_admin/api/cron_api.py` 定义 RCON 接口，路径集中在 `/api/v1/gtnh/rcon`：`GET /status` 只连接登录，`GET /list` 查询在线玩家，`GET /whitelist` 与 `GET /whitelist/list` 查询同一白名单，`GET /whitelist/add`、`GET /whitelist/remove` 以 `player_name` 参数增删。旧 `/api/v1/gtnh/players` 不保留。
- Service 位于 `gtnh_admin/service/rcon_service.py`，复用同步 mctools 和连接逻辑，由 gevent patch 后的 socket 在等待时让出 greenlet；每个请求独立连接并关闭，只执行固定命令，不接受调用者指定目标、凭据或命令，所有操作都不自动重试。
- `gtnh.rcon_timeout` 为整次连接、认证、命令操作共用的总秒数，同值也传给 socket 超时；不能退化为每次读取重新计时。连接、登录或读取超时为业务码 1004 / HTTP 504；写命令发送后的超时必须按结果未知返回 1007 / HTTP 502。
- 按用户要求，白名单写操作使用 GET；明确拒绝写端点 HEAD，返回 405 且不发送命令。全部 RCON 响应必须带 `Cache-Control: no-store`。HTTP 参数和 Service 都校验玩家名为 1 至 16 个英文字母、数字或下划线，拒绝未知查询参数。
- `gtnh.enabled=false` 时不导入或注册 GTNH 模块，接口为 404 且 OpenAPI 不含其条目；仅 RCON 密码为空时模块仍注册，调用返回业务码 1001 / HTTP 503，不阻止已启用的 HTTP 健康检查。服务端登录失败是上游错误，与未来的 HTTP 调用者鉴权无关。
- 在线玩家返回 `online_count`、`max_players`、`players`；白名单返回 `count`、`players`，旧标题的 `seen` 不作人数上限，不推断白名单开关状态。解析失败、人数不一致、重复或非法名字返回错误，不静默当作空列表；新增回复格式须有样本依据和测试。
- 已知命令拒绝为业务码 1006 / HTTP 502；写命令发出后超时、断线、协议错误或未知回复为业务码 1007 / HTTP 502，不能宣称写入失败，需提示先查名单再决定。Service 用户名错误为业务码 1008 / HTTP 422。不得记录密码或原始敏感异常。
- `/status` 成功只表示连接和登录完成，返回非负 `elapsed_ms`；不是性能监控。未来性能接口放在 `/api/v1/gtnh` 下，当前不实现存档 `/save` 或文件备份。

## GTNH 生命周期

- `gtnh.control.enabled` 是默认关闭的子开关。仅当父子开关都开启时加载 `gtnh_admin/api/control_api.py` 和驱动，不在应用启动时连接 Engine。
- `GET /api/v1/gtnh/status` 和同级 POST `start`、`stop`、`restart` 不接受外部参数。目标只能来自配置，不允许任意命令、容器创建、删除或强杀。
- 新驱动实现 `GTNHControl` 的三个抽象方法，沿用重启模板、写入互斥和操作总时限。写后未确认返回 1105，不自动重试，未确认停止不得启动。
- Docker 使用显式 Unix socket 或双向 TLS、准确容器名和同一次操作内固定的 ID。停止传 `timeout=-1`，客户端超时不取消 Engine 操作。容器运行不等于游戏就绪。
- 本地只模拟 Engine 传输，不连接真实 Docker。部署权限、停止信号和故障处理见 `docs/deployment.md`。
