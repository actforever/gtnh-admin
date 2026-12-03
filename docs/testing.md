# 本地验证

在项目根目录使用 Windows 本地 uv：

```powershell
uv sync --locked --group dev
uv run pytest
uv run ruff check .
uv run ruff format --check .
```

测试使用 Flask test client，覆盖健康检查、缺省追踪 ID、上游头透传、无效值回退、日志与响应头一致性及正文无追踪字段、OpenAPI 响应定义、404/405、请求校验 422、500 隐藏异常详情，以及共享响应的日期转换与分页结构。不依赖 GTNH、AstrBot、数据库、Redis 或 Docker。

启动验证：`uv run python src/app.py`，然后访问 `http://127.0.0.1:8000/api/v1/health`。

本地测试不代表 Linux 镜像已构建，也不代表真实 GTNH 管理验收完成。容器构建、启动和停止在 Linux/NAS 完成。后续引入破坏性操作时，必须在隔离服务端和真实备份上补充失败恢复与集成测试。

追踪上下文测试还覆盖应用上下文复用时的请求隔离，以及 ID 字符和长度边界。跨服务约定通过两个 Flask test client 顺序传递请求头验证，不启动外部服务。

日志测试覆盖默认控制台、配置目录后的文件分级、字典与惰性格式化、异常堆栈、trace ID 一致性、重复初始化及无效配置。文件操作仅使用 Windows 本地临时目录，不代表 Linux/NAS 上多进程轮转已验收。

配置测试从 `config.example.yaml` 生成临时文件并隔离 APP_*、GTNH_* 环境变量，不依赖本机真实 `config.yaml`。覆盖文件定位、安全加载、字段校验、环境变量优先级和局部回退、Flask 名称/OpenAPI 标题、本地入口、Gunicorn 绑定及健康探针端口。启动和探针测试替换 Flask.run、HTTPConnection，不实际监听网络或执行 Docker。

GTNH 配置测试覆盖四个字段的默认值、环境变量覆盖、端口与超时校验、空密码禁用连接，以及兼容旧配置。RCON 测试替换客户端，覆盖连接参数、认证、固定 list 命令、连接关闭、旧/新英文回复、颜色码、零人数、人数不符、重复/非法名字和不同网络错误；不连接真实 GTNH。接口测试验证公开访问、业务码与 HTTP 状态分别映射、OpenAPI 和 trace 头。

路由迁移测试验证健康检查、OpenAPI 和 GTNH 接口使用 `/api/v1`，旧的 `/health`、`/openapi.json` 返回 404，容器探针请求新路径。

文档开关测试覆盖 `app.docs.enabled` 缺省兼容、嵌套结构与布尔类型校验、`APP_DOCS_ENABLED` 双向覆盖及无效值拒绝；验证关闭后文档路由返回 404，而健康检查和 GTNH 路由仍可用。
