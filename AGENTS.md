# Agent 项目指引

## 范围与技术栈

- redstinger 是独立 HTTP 后端，采用 Python 3.13、uv、Flask、Flask-Smorest、Marshmallow，使用 Gunicorn/gevent 的 greenlet 协作处理阻塞网络 I/O，不引入 asyncio。
- 新功能按需增加到 `src/` 下的独立模块。MCP 和 AstrBot 协议适配属于其他项目。
- 已实现健康检查、共享响应工具及独立 `rcon` 模块的 RCON 连接检测、在线玩家查询、白名单查询和增删；通用 `clients`、Redis 缓存仍为占位，GTNH 已支持可选的 Docker 生命周期控制。存档、备份和性能监控尚未实现。
- 不引入未使用的数据库、Redis 依赖或业务抽象。架构、命令、配置改变时同步更新 README、本文及相关文档。

## 模块与 MVC

- 每个业务模块有独立目录，包含 `api.py`、`service.py`、`model.py`、`schemas.py`。规模增大时可将各层拆成同名包。
- 每个业务模块使用 `<对应配置节>.enabled`，缺省为 `true`；当前为 `rcon.enabled`、`gtnh.enabled`、`health_check.enabled`，环境变量分别为 `RCON_ENABLED`、`GTNH_ENABLED`、`HEALTH_CHECK_ENABLED`。必须先判断开关，再导入和初始化模块、注册路由/hooks/OpenAPI，不在应用顶层预先导入停用模块。
- 停用模块只保留 `{"enabled": false}` 配置，跳过业务字段与业务环境变量校验，包括无效值和未知业务字段；仍校验 YAML 语法、全局 app、根未知字段、模块映射结构及 enabled 本身。先覆盖环境变量再校验 enabled，合法环境值可替换文件中的错误开关值。
- YAML 开关须为布尔值；对应环境变量只接受大小写不敏感的 `true`/`false`，拒绝空值、额外空白和 `1`/`0`。三个业务模块均关闭也能启动；`common`、`utils`、`clients` 不设开关，`app.docs.enabled` 保持独立。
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
- 应用配置由 `utils/config.py` 按环境变量 > 根目录 `config.yaml` 合并后校验，变量名使用大写下划线（`APP_*`、`GTNH_*`、`RCON_*`、`HEALTH_CHECK_*`）。文件路径不能依赖当前工作目录。真实 `config.yaml` 由 Git 忽略；仓库维护带注释的 `config.example.yaml`，Docker 只复制示例为容器默认配置。Flask、本地启动、Gunicorn 和健康探针共用配置。新增字段同步覆盖规则、校验、文档和测试，测试不得依赖开发机真实配置。
- 缓存代码归 `common/cache.py`，未来使用 Redis；通用工具归 `utils`，第三方 API 封装归 `clients`。
- 脚本、部署资源、文档分别归根目录 `scripts/`、`deploy/`、`docs/`；Dockerfile 与构建脚本位于 `docker/`，Gunicorn 配置和两种启动脚本位于 `deploy/`。

## 开发与验证

- 使用 Windows 本地 uv，不使用 WSL。
- 安装：`uv sync --locked --group dev`。
- 本地启动：`uv run python src/app.py`，在导入 Flask 与网络依赖前执行 gevent monkey patch，然后运行 `gevent.pywsgi.WSGIServer`。另提供 `uv run python deploy/run_werkzeug.py` 用于 Werkzeug 开发服务，同样先 patch 再导入，关闭调试器与自动重载。
- macOS/Linux 先 `uv sync --locked`，再 `sh deploy/run_gunicorn.sh`；镜像复用该入口及 `deploy/gunicorn.conf.py`，`worker_class="gevent"`、`workers=2`、`worker_connections=64`、`preload_app=False`；由 worker 在加载应用前 patch，不使用 `--preload` 或覆盖为 sync worker。
- 验证：`uv run pytest`、`uv run ruff check .`、`uv run ruff format --check .`。
- 针对行为变化添加必要验证；破坏性操作必须有失败和集成测试。
- gevent 并发测试在 Windows 本地隔离子进程中执行，使用回环假 RCON 与真实 gevent HTTP 请求，避免 monkey patch 污染 pytest 主进程；Linux Gunicorn、Docker 和真实 GTNH 仍由用户验收。
- 容器使用 Docker Hub 官方 Python 基础镜像，通过 pip 安装固定版本 uv，不引用 GHCR 镜像。
- Linux/NAS 代理构建入口为 `sh docker/build.sh`，先填写脚本内的 `PROXY_HOST`。代理通过预定义 build args 传入，不写入 Dockerfile 的 ENV。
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


## RCON 模块

- RCON 为独立 src/rcon 模块，使用 api.py、service.py、model.py、schemas.py；配置位于 rcon.*，变量为 RCON_*，开关独立于 gtnh.enabled。
- GET /api/v1/rcon/info 只连接、认证并关闭，返回目标 host/port、healthy、connected、authenticated、elapsed_ms；耗时不是游戏性能或 ping。GET list 查询在线玩家，GET whitelist 与 whitelist/list 查询同一名单。
- POST whitelist/add、whitelist/remove 使用 player_name 查询参数；GET/HEAD 必须返回 405 且不执行写命令。所有 RCON 响应 no-store。名字为 1–16 位英文字母、数字或下划线，HTTP 与 Service 双重校验，拒绝未知写查询参数。
- 每请求独立 mctools 连接，由 gevent patch 后的 socket 让出等待；只执行固定命令，不接受目标、密码或任意命令参数，不自动重试。rcon.timeout 限制整次连接、认证和命令操作，部分数据不重置计时。
- RCON 密码为空时返回 1001/503，不阻止 HTTP 启动；停用 rcon 才移除路由及依赖导入。认证失败为上游错误，不是 HTTP 调用者鉴权。
- 名单解析保留旧/新英文格式，拒绝未知文本、人数不符及重复/非法名字；旧 whitelist 标题 seen 不作上限，不推断白名单限制是否开启。
- whitelist/remove 将目标玩家的旧版 Could not remove ... from the whitelist 和新版 Player is not whitelisted 视为幂等成功，返回 200/0、whitelisted=false 与明确提示；只匹配已知完整回复及目标名，不吞掉权限、网络或未知结果错误。
- 查询超时 1004/504；明确拒绝命令 1006/502；发送写命令后的超时、断线、协议错误或未知回复为 1007/502，先查询名单再决定，不自动重试。Service 名字错误 1008/422。
- 原 /api/v1/gtnh/rcon/* 和 RCON status 已移除。RCON 无 HTTP 头，不能向 RCON 服务端透传 X-Trace-ID。

## 文档与 GTNH 生命周期

- app.docs.enabled / APP_DOCS_ENABLED 同时控制 /docs 和 /api/v1/openapi.json；业务 Blueprint 统一 /api/v1，健康检查 /api/v1/health。
- gtnh_admin 使用扁平 api.py、service.py。控制器初始化和路由仅跟随 gtnh.enabled，不设 control.enabled 子开关。启动仅创建本地工作区，不连接 Engine。
- runtime/ 启动时创建并被 Git 忽略；GTNH 直接使用 runtime/gtnh/。Docker 中 /app/runtime 为 UID 10001 可写目录，部署须持久挂载，所有 worker 共用。
- 路径 /api/v1/gtnh/control/*：GET status/info，POST start/stop/restart；不接受外部参数。GTNHControl 提供对应方法，不引入通用 shell 或任意目标接口。
- driver 为对象，type=docker，config.engine/container 分别声明引擎与受限 Compose 风格参数。只从 Engine 已有镜像创建，不拉取；未知配置项拒绝，启动参数仅来自管理员配置。
- container 常用参数须同时覆盖 YAML/环境变量校验与 SDK 映射：working_dir、user、hostname、init、tty、stdin_open、read_only、mem_limit、mem_reservation、shm_size、cpus、pids_limit、dns、extra_hosts、labels、restart。可选 null 不传给 Engine；cpus 转 nano_cpus，restart 转 restart_policy，标签不可覆盖 io.redstinger. 归属信息。配置加载器不得导入 Docker，保持停用模块的依赖隔离。
- start 创建并启动；stop 确认停止后删除容器；restart 停止、删除后重建。保持 world 等持久化挂载，不删除卷，不强杀。准确名称加持久 owner 标签验证归属，后续写操作固定 ID，拒绝同名外部容器。
- start/stop 先取得跨 worker 锁再同步调用 status；已运行的 start、不存在的 stop 返回 200、accepted=false、in_progress=false、operation=null 与明确提示，不派发任务。仍存在的已退出容器需由 stop 清理；未确认停止不能被“已启动”绕过。
- 需要写入时先持久化任务再派发 gevent greenlet，返回 202、accepted=true、in_progress=true；锁覆盖预检查到执行结束。重复请求返回 202、accepted=false、in_progress=true 与等待提示，已派发则返回同一任务，预检查阶段 operation 可为 null。后台执行须再次核对实况与归属，不能只信任预检查。
- status 是同步有界只读快照，不创建查询任务、不等待启停锁；仍可能等待网络。只返回 state/running/container_id/checked_at，不访问任务记录。running 不代表游戏就绪，absent 表示未创建/已删除。
- info 报告控制器健康与精简 Engine 版本、系统、架构、CPU 数、内存，不泄露完整 info、环境、凭据或证书。URL 只允许 Unix socket 或 HTTPS 双向 TLS。
- 支持停止 restarting 容器；Docker restart 策略不代表后台任务会重试。停止 timeout=-1，客户端超时不取消 Engine 操作。异常信号、状态、OOM 或异常退出码不删除/重启。写入后不确定结果不自动重试；未确认停止标记须跨请求保留，确认退出前不得重复停止/启动。
- operation.json 原子持久化，不是任务队列；worker 中断不恢复执行，下次获得锁的写请求将残留 running 标记 interrupted。不要假装任务成功或自动修复损坏记录。文件锁不协调外部 Docker/MCP 恢复。
- 本地测试模拟 Docker SDK HTTP 传输；必须覆盖删除、异常停止、后台并发与跨进程锁。真实 Linux/Gunicorn/Engine/GTNH 验收由用户完成，步骤和限制见 docs/deployment.md。
