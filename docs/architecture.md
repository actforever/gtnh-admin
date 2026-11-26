# 架构

应用入口为 `src/app.py`，`create_app()` 创建 Flask 应用并注册 Flask-Smorest Api 和业务 Blueprint。源码运行时以 `src/` 为导入根目录，本项目是 HTTP 应用，不发布 Python wheel。

请求依次进入 `api.py` Controller、`service.py` 业务层以及有持久化需求时的 `model.py` 实体层。每个模块通过 `schemas.py` 声明接口模型。健康检查无请求体、数据库和业务异常，因此没有无意义的参数 Schema、数据库实体或异常类；后续服务产生业务异常时，在该模块 Controller 捕获并映射响应。

共享响应包含业务码、消息、对象或空值数据和 trace ID。服务端按请求生成 trace ID，并在正文与 `X-Trace-ID` 响应头中复用，不信任客户端传入的追踪值。无请求上下文时，字典响应工具独立生成标识。

`ok`/`fail` 返回 Flask Response，Flask-Smorest 的响应 Schema 此时只提供文档，不再次序列化运行时数据。测试应校验响应符合 Schema。日期和时间转换为 ISO 8601 字符串；没有 MongoDB 依赖，不支持 ObjectId 转换。

Flask-Smorest 默认 HTTP 错误处理器由应用统一处理器覆盖，保持 404、405、422 等错误的响应结构，并保留 `Allow` 等协议头。未处理异常交由 Flask 记录日志并转换为 500，响应不暴露异常详情。请求校验详情放在 `data.errors`。

`GET /openapi.json` 返回原生 OpenAPI 文档，不套用业务响应结构。当前仅有 `GET /health`，报告进程存活；GTNH、缓存和客户端集成均未实现。增加管理能力时须同时设计认证、权限与故障恢复。
