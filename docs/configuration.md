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

gtnh.enabled 是 GTNH 模块唯一开关：启用时校验驱动配置、初始化 runtime/gtnh 并注册全部控制接口；关闭时跳过驱动校验、导入和初始化。应用启动只创建本地目录，Engine 不可达不阻止启动。

| 配置 | 环境变量 | 默认值 / 说明 |
| --- | --- | --- |
| gtnh.control.timeout | GTNH_CONTROL_TIMEOUT | 120，整次后台任务总秒数，重启两步共用 |
| gtnh.control.driver.type | GTNH_CONTROL_DRIVER_TYPE | docker |
| gtnh.control.driver.config.engine.url | GTNH_CONTROL_DRIVER_CONFIG_ENGINE_URL | unix:///var/run/docker.sock |
| gtnh.control.driver.config.engine.cert_dir | GTNH_CONTROL_DRIVER_CONFIG_ENGINE_CERT_DIR | 空；HTTPS 时为包含 ca.pem、cert.pem、key.pem 的绝对目录 |
| gtnh.control.driver.config.engine.timeout | GTNH_CONTROL_DRIVER_CONFIG_ENGINE_TIMEOUT | 5，只读 status/info 查询总秒数 |

Engine 支持显式 Unix socket 或 https://主机:端口 加双向 TLS，不使用 Docker CLI 的当前 context，不接受带凭据的 URL。要求 Engine API >= 1.41。

container 的环境变量统一使用前缀 GTNH_CONTROL_DRIVER_CONFIG_CONTAINER_：

| container 字段 | 环境变量后缀 | 规则 |
| --- | --- | --- |
| image | IMAGE | 必填，已经存在于配置 Engine 的镜像，不拉取镜像 |
| container_name | CONTAINER_NAME | 必填，专用名称，不接管已有外部容器 |
| entrypoint | ENTRYPOINT | 字符串、字符串数组或 null，null 继承镜像 |
| command | COMMAND | 字符串、字符串数组或 null，不隐式启动 shell |
| network_mode | NETWORK_MODE | bridge（默认）、host、none |
| ports | PORTS | 字符串数组，支持 HOST:CONTAINER 或 IPv4:HOST:CONTAINER[/tcp|udp] |
| volumes | VOLUMES | 字符串数组，支持 SOURCE:/TARGET[:ro|rw] |
| environment | ENVIRONMENT | 字符串键值映射，默认 {} |

这是受限的 Compose 风格配置，**不是完整 Compose 文件**。未知键直接报错，不支持任意 Docker flags、privileged、auto_remove、restart、端口范围、匿名卷、相对源路径或变量插值。host/none 网络不能同时配置 ports；host 网络应设置 ports: []。volumes 的源为 Engine 主机的绝对 POSIX 路径或具名卷，不是 redstinger 容器内的路径；目标必须为唯一的绝对路径。世界、配置和需要保留的文件必须正确挂载，否则 stop 删除容器时会丢弃可写层。

环境变量中的 ENTRYPOINT、COMMAND、PORTS、VOLUMES、ENVIRONMENT 使用 JSON，其他字段为普通字符串。例如：

~~~sh
export GTNH_CONTROL_DRIVER_CONFIG_CONTAINER_NETWORK_MODE=host
export GTNH_CONTROL_DRIVER_CONFIG_CONTAINER_PORTS='[]'
export GTNH_CONTROL_DRIVER_CONFIG_CONTAINER_COMMAND='["java","-jar","server.jar"]'
export GTNH_CONTROL_DRIVER_CONFIG_CONTAINER_VOLUMES='["/srv/gtnh:/server:rw"]'
export GTNH_CONTROL_DRIVER_CONFIG_CONTAINER_ENVIRONMENT='{"EULA":"true"}'
~~~

command/entrypoint 为 null 时继承默认行为；提供 entrypoint 而 command 为 null 时清空镜像 CMD，遵循 Compose 语义。复杂参数建议使用数组。

## 旧配置迁移

- 删除 gtnh.control.enabled；GTNH_CONTROL_ENABLED 不再读取，统一使用 gtnh.enabled / GTNH_ENABLED。
- gtnh.enabled 缺省仍为 true；启用时必须提供驱动的 image 和 container_name，只运行其他模块时设置 gtnh.enabled: false。

- gtnh.rcon_host/rcon_port/rcon_password/rcon_timeout 移到 rcon.host/port/password/timeout。
- GTNH_RCON_* 改为 RCON_*；RCON 开关改为 RCON_ENABLED，独立于 GTNH_ENABLED。
- 字符串 gtnh.control.driver 改为对象，驱动名放在 driver.type。
- engine_url、cert_dir 移到 driver.config.engine.url/cert_dir。
- container_name 移到 driver.config.container.container_name，并配置 image 和持久化挂载。
- 旧 GTNH_CONTROL_ENGINE_URL/CONTAINER_NAME/CERT_DIR/DRIVER 环境变量不再读取。
- 不再接管旧容器；迁移前在部署环境自行停止旧容器、确认存档保存并复用其数据挂载，再使用新的专用名称创建容器。

## 运行目录与日志

启动时总会创建项目根 runtime/，GTNH 使用 runtime/gtnh/，内含控制器归属标识、跨进程操作锁与最近任务记录。runtime/ 已被 Git 和镜像构建上下文忽略。不要删除或替换正在使用的运行目录，部署重建时应保留挂载，详见 [部署说明](deployment.md)。

| 环境变量 | 默认值 | 说明 |
| --- | --- | --- |
| LOG_LEVEL | INFO | DEBUG、INFO、WARNING、ERROR、CRITICAL，大小写不敏感 |
| LOG_DIR | 空 | 留空仅控制台，非空增加 default.log 和 error.log；目录须可写 |

日志目录相对路径按进程工作目录解析，支持 ~。Docker 推荐使用绝对可写目录和持久挂载，见 [日志说明](logging.md)。.env.example 列出支持的变量；应用不自动加载 .env。当前没有数据库或 Redis 配置。
