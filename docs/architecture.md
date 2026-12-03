# 架构

应用入口为 `src/app.py`，`create_app()` 创建 Flask 应用并注册 Flask-Smorest Api 和业务 Blueprint。源码运行时以 `src/` 为导入根目录，本项目是 HTTP 应用，不发布 Python wheel。

请求依次进入 `api.py` Controller、`service.py` 业务层以及有持久化需求时的 `model.py` 实体层。每个模块通过 `schemas.py` 声明接口模型。健康检查无请求体、数据库和业务异常，因此没有无意义的参数 Schema、数据库实体或异常类；后续服务产生业务异常时，在该模块 Controller 捕获并映射响应。

共享响应正文仅包含业务码、消息、对象或空值数据。追踪标识使用 `X-Trace-ID` 请求/响应头：复用格式有效的上游值，缺失或无效时生成 UUID，并在请求自身的 environ 中缓存；复用应用上下文也不会串用请求 ID。格式为 1 至 128 个 ASCII 字符，首字符为字母或数字，其余允许字母、数字、点、下划线和连字符。追踪头不能用于身份、权限或幂等判断。

所有经过 Flask 响应处理的请求，包括成功和 HTTP 错误响应，都返回 `X-Trace-ID`。业务日志保留同一 ID，统一响应工具不再生成或返回该字段。未来下游客户端通过请求头显式传递 `get_trace_id()`；当前尚无出站客户端或后台任务的自动传播机制，约定见 [logging.md](logging.md)。

`ok`/`fail` 返回 Flask Response，Flask-Smorest 的响应 Schema 此时只提供文档，不再次序列化运行时数据。测试应校验响应符合 Schema。日期和时间转换为 ISO 8601 字符串；没有 MongoDB 依赖，不支持 ObjectId 转换。

Flask-Smorest 默认 HTTP 错误处理器由应用统一处理器覆盖，保持 404、405、422 等错误的响应结构，并保留 `Allow` 等协议头。未处理异常交由 Flask 记录日志并转换为 500，响应不暴露异常详情。请求校验详情放在 `data.errors`。

`GET /api/v1/openapi.json` 返回原生 OpenAPI 文档，不套用业务响应结构；`GET /api/v1/docs` 使用 Flask-Smorest 内置 Swagger UI 展示该文档，按 Blueprint 分组，支持查看参数、响应模型和在线调用，无需新增 Python 依赖或自建前端。`app.docs.enabled` 默认开启，关闭时应用工厂不注册整个文档 Blueprint，两个文档地址均返回 404，业务 Blueprint 仍正常注册。所有接口统一使用 `/api/v1`；`GET /api/v1/health` 报告进程存活，`GET /api/v1/gtnh/players` 查询在线玩家。旧的无版本地址不再保留。当前 HTTP 接口按用户要求公开，后续统一实现鉴权。

GTNH Controller 调用 `gtnh_admin/service/rcon_service.py`，后者接收应用启动时加载的 `gtnh` 配置，使用 mctools 1.4.1 为每次请求创建独立 RCON 连接，登录后仅执行固定 `list` 命令，结束时关闭连接。服务层定义业务异常，Controller 分别映射业务码与 HTTP 状态；不自动重试，也不接受调用者传入地址、密码或命令。当前不使用数据库。

Service 将原版英文旧格式和新版格式解析为在线人数、人数上限、玩家名列表，兼容颜色码和换行；空列表必须有明确的零人数回复。未知文本、名单数量不符或非法用户名视为上游错误，不返回伪造的空列表。模组改变格式或语言时需根据实际回复新增解析与测试。RCON 协议没有 HTTP 请求头，因此不发送 X-Trace-ID 给 RCON 服务端。

日志入口为 `utils/log.py` 的原生 `log` 实例。应用工厂启动时配置控制台及可选文件 handler，并让 Flask `app.logger` 共享此实例。`utils/logger.py` 的格式化器注入请求 trace ID，因此未处理异常的日志和 API 错误响应头可以关联。无请求上下文的日志使用 `-`，不生成虚假的请求标识。

日志配置不覆盖 root 或第三方 logger，也不在导入时创建文件。文件日志由 concurrent-log-handler 处理多进程轮转，配置与限制见 [logging.md](logging.md)。

应用配置由 `utils/config.py` 先用 safe_load 读取项目根目录 `config.yaml`，再覆盖已设置的 `APP_*`、`GTNH_*`，最后使用 Marshmallow 校验；无效环境值不会回退到文件。路径与工作目录无关，不在导入时读取，也不缓存或热更新。仓库只维护 `config.example.yaml`，真实配置不跟踪，容器从示例生成默认配置。

`app.name` 设置 Flask 应用名称和 OpenAPI 标题；`app.host`、`app.port` 由本地入口、`docker/gunicorn.conf.py` 和 `health_check/probe.py` 共用。镜像预设 `APP_HOST=0.0.0.0`；探针将通配监听地址转换为对应回环地址，端口跟随配置，使用 HTTPConnection 避免代理环境变量干扰。
