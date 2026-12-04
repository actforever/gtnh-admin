# 架构

应用入口为 `src/app.py`，`create_app()` 创建 Flask 应用并根据业务模块开关注册 Flask-Smorest Api 和业务 Blueprint。源码运行时以 `src/` 为导入根目录，本项目是 HTTP 应用，不发布 Python wheel。

配置加载完成后，应用工厂分别检查 `gtnh.enabled` 和 `health_check.enabled`，只有启用时才导入模块、执行初始化并注册路由、hooks 与 OpenAPI。停用模块没有 HTTP 端点或文档条目，也不会因其业务连接字段或业务环境变量无效而阻止启动。两个业务模块均停用仍可创建应用；共享响应、配置、日志等 `common`、`utils`、`clients` 基础设施不设置开关，文档开关 `app.docs.enabled` 独立生效。新增业务模块按 `<对应配置节>.enabled` 延续此加载顺序。

运行时保留同步 Flask 和 mctools，使用 gevent monkey patch 将 socket 等网络等待变为协作式 I/O；等待 RCON 时当前 greenlet 让出执行机会，同一 worker 可继续响应其他请求。这里使用 greenlet，不使用 asyncio 或 async 视图；CPU 密集工作仍会占用当前 worker。

本地 `uv run python src/app.py` 在导入 Flask 和网络依赖前 patch，再启动 `gevent.pywsgi.WSGIServer`。Linux/NAS 继续通过镜像内 Gunicorn 启动，由 gevent worker 先 patch 再加载应用；配置固定为 `worker_class="gevent"`、`workers=2`、`worker_connections=64`、`preload_app=False`。不能开启 `--preload` 或覆盖成 sync worker，以免改变初始化顺序或失去协作能力。

请求依次进入 `api` 控制层、`service` 业务层以及有持久化需求时的 `model.py` 实体层。每个模块通过 `schemas.py` 声明接口模型。健康检查无请求体、数据库和业务异常，因此没有无意义的参数 Schema、数据库实体或异常类；后续服务产生业务异常时，在该模块 Controller 捕获并映射响应。

共享响应正文仅包含业务码、消息、对象或空值数据。追踪标识使用 `X-Trace-ID` 请求/响应头：复用格式有效的上游值，缺失或无效时生成 UUID，并在请求自身的 environ 中缓存；复用应用上下文也不会串用请求 ID。格式为 1 至 128 个 ASCII 字符，首字符为字母或数字，其余允许字母、数字、点、下划线和连字符。追踪头不能用于身份、权限或幂等判断。

所有经过 Flask 响应处理的请求，包括成功和 HTTP 错误响应，都返回 `X-Trace-ID`。业务日志保留同一 ID，统一响应工具不再生成或返回该字段。未来下游客户端通过请求头显式传递 `get_trace_id()`；当前尚无出站客户端或后台任务的自动传播机制，约定见 [logging.md](logging.md)。

`ok`/`fail` 返回 Flask Response，Flask-Smorest 的响应 Schema 此时只提供文档，不再次序列化运行时数据。测试应校验响应符合 Schema。日期和时间转换为 ISO 8601 字符串；没有 MongoDB 依赖，不支持 ObjectId 转换。

Flask-Smorest 默认 HTTP 错误处理器由应用统一处理器覆盖，保持 404、405、422 等错误的响应结构，并保留 `Allow` 等协议头。未处理异常交由 Flask 记录日志并转换为 500，响应不暴露异常详情。请求校验详情放在 `data.errors`。

`GET /api/v1/openapi.json` 返回原生 OpenAPI 文档，不套用业务响应结构；`GET /docs` 使用 Flask-Smorest 内置 Swagger UI 展示该文档，按 Blueprint 分组，支持查看参数、响应模型和在线调用，无需新增 Python 依赖或自建前端。`app.docs.enabled` 默认开启，关闭时应用工厂不注册 Swagger UI 和 OpenAPI 路由，两个文档地址均返回 404，已启用的业务 Blueprint 仍正常注册。业务接口统一使用 `/api/v1`，Swagger UI 页面独立使用根路径 `/docs`；`GET /api/v1/health` 报告进程存活，GTNH RCON 接口位于 `/api/v1/gtnh/rcon`。旧的无版本地址及 `/api/v1/gtnh/players` 不再保留。当前 HTTP 接口按用户要求公开，后续统一实现鉴权。

RCON 控制器 `gtnh_admin/api/cron_api.py` 调用 `gtnh_admin/service/rcon_service.py`，后者接收应用启动时加载的 `gtnh` 配置，复用连接与登录代码，使用 mctools 1.4.1 为每次请求创建独立连接并在结束时关闭，不共享长连接。`/status` 仅检测连接与登录，成功返回 `connected`、`authenticated` 和非负的 `elapsed_ms`，不发送游戏命令；`/list` 执行固定 `list`；`/whitelist` 与 `/whitelist/list` 执行相同的 `whitelist list`。当前不使用数据库。

`gtnh.rcon_timeout` 对一次 RCON 连接、认证和命令操作设置共同的总时限，socket 仍使用同值作为自身超时；收到部分数据不会重新获得完整的操作预算。超时会关闭本次连接，读取或登录阶段返回业务码 1004 / HTTP 504，写命令发送后返回结果未知的 1007 / HTTP 502。计时范围是 RCON 操作，不保证 HTTP 排队、应用处理及网络传输的总耗时；总时限依赖 gevent 的协作调度。

Service 解析原版英文旧格式和新版格式，兼容颜色码、换行、逗号及 `and` 分隔的名单。在线列表返回 `online_count`、`max_players`、`players`；白名单返回 `count`、`players`，旧回复中的 `seen` 是历史见过的玩家数，不是容量，也不能据此判断白名单是否开启。空列表必须有明确的零人数回复；未知文本、名单数量不符或重复/非法用户名返回上游错误。模组改变格式或语言时需根据实际回复新增解析与测试。RCON 协议没有 HTTP 请求头，因此不发送 X-Trace-ID 给 RCON 服务端。

`/whitelist/add` 和 `/whitelist/remove` 按用户指定使用 GET，以 `player_name` 查询参数选择玩家，执行固定的白名单增删命令。Schema 和 Service 均限制用户名为 1 至 16 个英文字母、数字或下划线；Controller 拒绝未知查询参数，调用方不能传入目标、凭据或任意命令。成功数据为 `player_name`、`whitelisted` 和服务端成功回复 `response`；这不代表白名单开关状态。所有 RCON 响应带 `Cache-Control: no-store`，写端点明确拒绝 HEAD，避免其触发修改。

服务层定义业务异常，由 Controller 分别映射业务码和 HTTP 状态。已知命令拒绝返回业务码 1006 / HTTP 502；写命令发出后超时、断线、协议异常或无法识别回复时，返回结果未知的业务码 1007 / HTTP 502。此时先通过白名单查询确认实际状态，再决定是否再次操作；所有命令均不自动重试。Service 的非法用户名异常映射业务码 1008 / HTTP 422，HTTP 参数校验仍使用标准 422 响应。1001 至 1005 的业务码与 HTTP 状态映射保持不变，1004 的 RCON 超时范围扩展为整次操作总时限。

GTNH 性能接口未来放在 `/api/v1/gtnh` 下，不属于 RCON 连接状态检查。存档和文件备份尚未实现。

生命周期使用独立的 `gtnh_control` Blueprint，随 `gtnh.control.enabled` 按需加载。`gtnh_admin/api/control_api.py` 映射 HTTP 方法、响应和业务异常。`service/control_service.py` 根据配置选择驱动。抽象类 `GTNHControl` 定义 `start`、`stop`、`status`，并以 `restart` 模板组合前两步。驱动确认目标状态后才返回，失败抛出异常。新增驱动须同步扩展配置校验和驱动映射。

`DockerGTNHControl` 每次请求建立 SDK 会话，按准确容器名查询，按 ID 修改和复查。gevent 总时限覆盖一次完整操作，包括重启的两步。启停使用临时目录中的非阻塞文件锁，将同一后端实例内的 Gunicorn worker 串行化。状态查询不拿锁。锁在请求结束时释放，不协调外部 Docker 客户端、其他部署实例或超时后仍在执行的 Engine 操作。

日志入口为 `utils/log.py` 的原生 `log` 实例。应用工厂启动时配置控制台及可选文件 handler，并让 Flask `app.logger` 共享此实例。`utils/logger.py` 的格式化器注入请求 trace ID，因此未处理异常的日志和 API 错误响应头可以关联。无请求上下文的日志使用 `-`，不生成虚假的请求标识。

日志配置不覆盖 root 或第三方 logger，也不在导入时创建文件。文件日志由 concurrent-log-handler 处理多进程轮转，配置与限制见 [logging.md](logging.md)。

应用配置由 `utils/config.py` 先用 safe_load 读取项目根目录 `config.yaml`，再覆盖已设置的 `APP_*`、`GTNH_ENABLED`、`HEALTH_CHECK_ENABLED` 并校验开关；只对启用模块继续合并和校验业务字段，例如 `GTNH_RCON_*`。停用模块的结果只包含 `enabled: false`，无效或未知业务字段被忽略。开关自身、全局 app、根未知字段及 YAML/模块映射结构始终校验；启用时无效环境值不会回退到文件。路径与工作目录无关，不在导入时读取，也不缓存或热更新。仓库只维护 `config.example.yaml`，真实配置不跟踪，容器从示例生成默认配置。

`app.name` 设置 Flask 应用名称和 OpenAPI 标题；`app.host`、`app.port` 由本地入口、`docker/gunicorn.conf.py` 和 `health_check/probe.py` 共用。镜像预设 `APP_HOST=0.0.0.0`；探针将通配监听地址转换为对应回环地址，端口跟随配置，使用 HTTPConnection 避免代理环境变量干扰。健康检查关闭时 `/api/v1/health` 返回 404；独立探针在发送 HTTP 前明确报错，部署方须同时关闭 Docker 的镜像健康探针。
