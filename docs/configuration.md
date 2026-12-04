# 配置

项目使用根目录的 config.yaml，优先级为 **环境变量 > 配置文件 > 字段默认值**。文件定位不受工作目录影响，必须存在且为合法 YAML 映射；仓库只跟踪 config.example.yaml。修改后重启应用，应用不自动读取 .env 或热更新配置。

首次使用时复制示例，不覆盖已有配置：

~~~powershell
if (-not (Test-Path -LiteralPath config.yaml)) {
    Copy-Item -LiteralPath config.example.yaml -Destination config.yaml
}
~~~

## 应用与模块

| 配置 | 环境变量 | 默认值 / 说明 |
| --- | --- | --- |
| app.name | APP_NAME | 必填，非空应用名称 |
| app.host | APP_HOST | 必填，HTTP 监听地址，不含空白 |
| app.port | APP_PORT | 必填，1–65535 的整数 |
| app.docs.enabled | APP_DOCS_ENABLED | true；Swagger UI 在 /docs，OpenAPI 在 /api/v1/openapi.json |
| rcon.enabled | RCON_ENABLED | true；独立 RCON 模块 |
| gtnh.enabled | GTNH_ENABLED | true；GTNH 管理模块，不影响 RCON |
| health_check.enabled | HEALTH_CHECK_ENABLED | true；健康检查模块 |

模块关闭时不导入、初始化、注册路由、hooks 或 OpenAPI，结果只保留 enabled: false，跳过业务字段与业务环境变量校验。三个模块都关闭仍能启动。YAML 语法、根未知字段、app、模块映射结构和开关本身始终校验；启用模块拒绝未知字段。

YAML 开关只接受布尔值；开关环境变量只接受大小写不敏感的 true/false，不接受空值、空白或 1/0。先覆盖环境变量再校验，合法环境值可以替换文件中的错误值。整数环境变量按十进制读取；整数 YAML 字段不接受字符串、布尔值或小数。

镜像设置 APP_HOST=0.0.0.0；本地入口、Gunicorn 和健康探针使用相同配置。健康模块关闭时部署须加 --no-healthcheck，独立探针会明确失败。

## 独立 RCON 模块

| 配置 | 环境变量 | 默认值 / 说明 |
| --- | --- | --- |
| rcon.host | RCON_HOST | 127.0.0.1，IPv4 地址或能解析为 IPv4 的主机名 |
| rcon.port | RCON_PORT | 25575，1–65535 |
| rcon.password | RCON_PASSWORD | 空字符串；留空时接口返回 1001 / HTTP 503 |
| rcon.timeout | RCON_TIMEOUT | 5，连接、认证和命令共用的总秒数，正整数 |

超时也用于 socket。接收部分回复不重置总时限；写命令发送后的超时或断线返回结果未知，不能自动重试。

## 生命周期驱动

`gtnh.control` 为可选子节，环境变量优先。父模块关闭时忽略整节。子开关关闭时仅校验该节为映射和开关值，跳过驱动参数。修改配置后重启服务。

| gtnh.control 字段 | 环境变量 | 默认值与要求 |
| --- | --- | --- |
| `enabled` | `GTNH_CONTROL_ENABLED` | `false`，布尔规则同模块开关 |
| `driver` | `GTNH_CONTROL_DRIVER` | `docker`，目前唯一驱动 |
| `engine_url` | `GTNH_CONTROL_ENGINE_URL` | `unix:///var/run/docker.sock` 或 `https://主机:端口` |
| `container_name` | `GTNH_CONTROL_CONTAINER_NAME` | 开启时必填，已有容器的准确名称 |
| `cert_dir` | `GTNH_CONTROL_CERT_DIR` | 本地 socket 留空，HTTPS 使用绝对目录，内含 ca.pem、cert.pem、key.pem |
| `timeout` | `GTNH_CONTROL_TIMEOUT` | `120` 秒，正整数，重启两步共用一个时限 |

不使用 Docker CLI 的当前上下文选择目标。容器的镜像、启动命令、挂载和重启策略由部署者预先配置。Engine 不可达时应用仍可启动，调用生命周期接口时才报告错误。

## 日志环境变量

日志配置由进程环境变量提供，保持现有规则：

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `LOG_LEVEL` | `INFO` | 日志最低级别：DEBUG、INFO、WARNING、ERROR、CRITICAL，大小写不敏感。无效值使启动失败。 |
| `LOG_DIR` | 空 | 空值仅输出控制台；非空时同时写 default.log 和 error.log。相对路径按进程工作目录解析，支持用户目录 ~，目录必须可创建且可写。 |

`.env.example` 列出所有应用、GTNH、健康模块和日志环境变量，但应用不会自动读取 `.env`。可在启动前设置进程环境变量，或给 Docker 使用 `--env-file`。

不需要文件日志时，将 `LOG_DIR` 留空或移除该变量。Docker 工作目录为 `/app`，由非 root 用户运行，文件日志应使用可写的绝对路径和持久挂载，见 [logging.md](logging.md)。当前没有数据库或 Redis 配置。

RCON 已独立：旧 gtnh.rcon_* 配置移至 rcon.*，GTNH_RCON_* 改为 RCON_*，使用 RCON_ENABLED 控制模块。
