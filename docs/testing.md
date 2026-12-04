# 本地验证

在项目根目录使用 Windows 本地 uv：

```powershell
uv sync --locked --group dev
uv run pytest
uv run ruff check .
uv run ruff format --check .
```

测试使用 Flask test client，覆盖健康检查、缺省追踪 ID、上游头透传、无效值回退、日志与响应头一致性及正文无追踪字段、OpenAPI 响应定义、404/405、请求校验 422、500 隐藏异常详情，以及共享响应的日期转换与分页结构。不依赖 GTNH、AstrBot、数据库、Redis 或 Docker。

启动验证：`uv run python src/app.py`，入口先执行 gevent monkey patch，再启动 WSGIServer；访问 `http://127.0.0.1:8000/api/v1/health`。

本地测试不代表 Linux 镜像已构建，也不代表真实 GTNH 管理验收完成。容器构建、启动和停止在 Linux/NAS 完成。后续引入破坏性操作时，必须在隔离服务端和真实备份上补充失败恢复与集成测试。

追踪上下文测试还覆盖应用上下文复用时的请求隔离，以及 ID 字符和长度边界。跨服务约定通过两个 Flask test client 顺序传递请求头验证，不启动外部服务。

日志测试覆盖默认控制台、配置目录后的文件分级、字典与惰性格式化、异常堆栈、trace ID 一致性、重复初始化及无效配置。文件操作仅使用 Windows 本地临时目录，不代表 Linux/NAS 上多进程轮转已验收。

配置测试从 `config.example.yaml` 生成临时文件并隔离 APP_*、GTNH_*、HEALTH_CHECK_* 环境变量，不依赖本机真实 `config.yaml`。覆盖文件定位、安全加载、字段校验、环境变量优先级和局部回退、Flask 名称/OpenAPI 标题、本地入口、Gunicorn 绑定及健康探针端口。入口参数与探针单元测试替换 WSGIServer、HTTPConnection；Gunicorn 配置测试检查 gevent worker、2 个进程、每进程 64 个连接及关闭预加载。单元测试不执行 Docker；下面的并发测试会在回环地址监听临时端口。

RCON 配置测试覆盖连接字段与模块开关的默认值、环境变量覆盖、端口与超时校验、空密码禁用连接，以及兼容旧配置。RCON 测试替换客户端，覆盖配置传参、认证、连接关闭，以及 `/info` 只连接登录而不发送命令；不连接真实 GTNH。

名单测试覆盖固定 `list`、`whitelist list` 命令，旧/新英文格式、颜色码、换行、逗号与 `and` 分隔、零人数、人数不符及重复/非法名字。白名单旧标题的 `seen` 不映射为人数上限或开关状态；未知回复返回错误。

白名单写操作测试覆盖固定命令拼接、Service 用户名校验、成功回复、已知拒绝、写入后超时/断线/协议异常及未知回复，不自动重试。结果未知使用业务码 1007，调用方须查询白名单后再决定是否操作；本地模拟测试不证明真实服务端已修改白名单。

接口测试覆盖 `/api/v1/rcon` 下的 `/info`、`/list`、`/whitelist`、`/whitelist/list`、`/whitelist/add`、`/whitelist/remove`；验证两个白名单查询地址等价、公开访问、业务码与 HTTP 状态分别映射、OpenAPI、trace 头和 `Cache-Control: no-store`。参数缺失、非法用户名或未知参数应在执行命令前被拒绝；写端点 GET/HEAD 返回 405 且没有副作用。

路由迁移测试验证健康检查、OpenAPI 和 GTNH 接口使用 `/api/v1`，旧的 `/health`、`/openapi.json`、`/api/v1/gtnh/players` 返回 404，容器探针请求新路径。

文档开关测试覆盖 `app.docs.enabled` 缺省兼容、嵌套结构与布尔类型校验、`APP_DOCS_ENABLED` 双向覆盖及无效值拒绝；验证 Swagger UI 位于根路径 `/docs`、旧 `/api/v1/docs` 返回 404；关闭文档后 `/docs` 和 `/api/v1/openapi.json` 均返回 404，而已启用的健康检查和 GTNH 路由仍可用。

玩家名正则须兼容 Python 和 JavaScript；本地安装 Node.js 时，测试会用 JavaScript 引擎检查实际 OpenAPI 中的玩家名规则，覆盖合法名称、长度边界及末尾换行。未安装 Node.js 时仅跳过该项跨语言测试，HTTP 参数校验测试仍会运行。

gevent 并发测试使用 Windows 本地的隔离 Python 子进程，在导入 Flask 和网络模块前 patch，然后启动 gevent WSGIServer 和回环假 RCON 服务。测试走真实 HTTP 与 RCON socket，验证慢 RCON 等待期间健康检查继续响应、并发请求 trace ID 不串用、连接/认证/读取共用总时限，以及写命令发送后超时归类为结果未知且不重试。子进程隔离避免全局 monkey patch 影响 pytest 主进程；所有端口与配置均为测试临时资源。

这类测试没有连接真实 GTNH，也没有启动 Linux Gunicorn 或 Docker。生产验收还须验证 gevent worker 的加载顺序、慢请求期间的健康响应、超时和 trace 隔离，具体步骤见 [部署说明](deployment.md#gunicorngevent-并发验收)。

业务模块开关测试覆盖 `rcon.enabled`、`health_check.enabled` 的缺省开启、YAML 严格布尔类型、环境变量优先和严格 `true`/`false` 解析；合法环境值可覆盖文件中的错误开关值。停用 RCON 时，无效连接字段、未知模块业务字段及无效 `RCON_*` 不参与校验，加载结果只保留 `enabled: false`；全局 app、根未知字段、YAML 语法、模块映射结构和开关本身仍须校验。

应用测试验证关闭模块不注册路由、hooks 或 OpenAPI，两个模块均关闭仍能启动，文档开关独立生效；使用隔离子进程验证条件判断发生在业务模块导入与初始化之前。RCON 停用时路由返回 404，模块启用且密码为空时仍注册并返回 1001 / HTTP 503。健康模块关闭时独立探针明确报错，且不会调用 HTTPConnection。

开关相关验证只使用 Windows 本地模拟和子进程；未启动 Docker 或连接真实 GTNH。容器中使用 `--no-healthcheck` 的实际部署效果由用户验收。

生命周期集成测试使用 Flask 和真实 Docker SDK，在 HTTP 传输层模拟 Engine。覆盖同 ID 重启、停止超时与异常退出、中止后续操作、幂等启停、双向 TLS 参数及跨进程写锁。未连接真实 Engine，未验证证书握手或 GTNH 存档。

RCON 独立于 GTNH，配置使用 rcon.* / RCON_*，白名单写接口使用 POST，查询参数 player_name 保持不变；测试覆盖旧路径移除和 info 的目标信息及响应 Schema。
