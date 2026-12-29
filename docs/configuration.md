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
| app.worker_host | APP_WORKER_HOST | 可选，设置后只转发 GTNH 接口到指定主机的 8000 端口。网关跳过本地 GTNH 业务配置，内核必须留空（省略此项）并配置 RCON 和驱动。 |
| app.host | APP_HOST | 必填，HTTP 监听地址，不含空白 |
| app.port | APP_PORT | 必填，1–65535 的整数 |
| app.docs.enabled | APP_DOCS_ENABLED | true；Swagger UI 在 /docs，OpenAPI 在 /api/v1/openapi.json |
| app.docs.host | APP_DOCS_HOST | 可选，文档监听地址，省略继承最终 app.host |
| app.docs.port | APP_DOCS_PORT | 可选，1–65535 的整数，省略继承最终 app.port |
| gtnh.enabled | GTNH_ENABLED | true；GTNH 管理模块 |
| health_check.enabled | HEALTH_CHECK_ENABLED | true；健康检查模块 |

模块关闭时不导入、初始化、注册路由、hooks 或 OpenAPI，结果只保留 enabled: false，跳过业务字段与业务环境变量校验。关闭 gtnh.enabled 会同时跳过 gtnh.rcon、快照和控制配置。GTNH 与健康检查都关闭时仍能启动。YAML 语法、根未知字段、app、模块映射结构和开关本身始终校验；启用模块拒绝未知字段。

YAML 开关只接受布尔值；开关环境变量只接受大小写不敏感的 true/false，不接受空值、空白或 1/0。先覆盖环境变量再校验，合法环境值可以替换文件中的错误值。整数环境变量按十进制读取；整数 YAML 字段不接受字符串、布尔值或小数。

文档开启且监听地址与主服务不同时，主服务不再提供文档。独立监听仅提供 /docs 和 /api/v1/openapi.json，Swagger UI 禁用 Try it out。文档关闭时不额外监听。共用端口需要两个可分别绑定的地址，例如 127.0.0.1 与 127.0.0.2。主服务监听 0.0.0.0 时请为独立文档选择其他端口，避免绑定冲突。

镜像设置 APP_HOST=0.0.0.0；本地入口、Gunicorn 和健康探针使用相同配置。健康模块关闭时部署须加 --no-healthcheck，独立探针会明确失败。

## GTNH RCON 接口

RCON 是 GTNH 管理的必备能力，连接配置位于 gtnh.rcon。接口路径统一位于 /api/v1/gtnh/rcon，随 gtnh.enabled 注册，每次调用独立连接和关闭。启用 gtnh.enabled 时缺少密码、密码仅为空白或字段无效都会导致应用配置校验失败。

| 配置 | 环境变量 | 默认值 / 说明 |
| --- | --- | --- |
| gtnh.rcon.host | GTNH_RCON_HOST | 127.0.0.1，IPv4 地址或能解析为 IPv4 的主机名 |
| gtnh.rcon.port | GTNH_RCON_PORT | 25575，1–65535 |
| gtnh.rcon.password | GTNH_RCON_PASSWORD | 必填且非空白；缺失或空白会导致应用启动失败 |
| gtnh.rcon.timeout | GTNH_RCON_TIMEOUT | 5，连接、认证和命令共用的总秒数，正整数 |

超时也用于 socket。接收部分回复不重置总时限；写命令发送后的超时或断线返回结果未知，不能自动重试。控制接口的 ready 取决于本次启动的日志事件，与 RCON 连接是否成功无关。

## GTNH 快照

| 配置 | 环境变量 | 默认值 / 说明 |
| --- | --- | --- |
| gtnh.snapshot.server_dir | GTNH_SNAPSHOT_SERVER_DIR | 空字符串，配置后须为后端本机绝对目录，如 /app/runtime/server |
| gtnh.snapshot.max_concurrent | GTNH_SNAPSHOT_MAX_CONCURRENT | 手动提交时允许的并发创建总数，正整数，默认 1，仅计入手动任务 |
| gtnh.snapshot.create_timeout | GTNH_SNAPSHOT_CREATE_TIMEOUT | 手动任务确认期限和每条未配对备份日志的保护期限，正整数秒，默认 600 |
| gtnh.snapshot.max_pre_restore | GTNH_SNAPSHOT_MAX_PRE_RESTORE | 每个游戏目录保留的操作前存档数，正整数，默认 5。修改后重启所有 worker |

兼容旧 gtnh.backup 配置节和 GTNH_BACKUP_* 环境变量。原 max_rollback_points 改为 max_pre_restore。请勿同时声明新旧 YAML 节或重复指定保留数。同一字段以新环境变量优先，其次旧环境变量，最后读取 YAML。

目录下应有 `backups/`、`World/` 和 `visualprospecting/`。留空时手动创建和文件接口返回 1201/503。GTNH 文件接口与触发 ServerUtilities 的快照创建接口均随 gtnh.enabled。

启用文件管理时，GTNH 在 runtime/gtnh/data.db 初始化 SQLite，工作目录固定为 runtime/gtnh/snapshot。需确保存档与工作目录可以相互重命名。不要将工作目录放入快照或世界目录。安装示例及中断处理见[部署说明](deployment.md#快照部署与故障处理)。

## 生命周期驱动

gtnh.enabled 是 GTNH 模块唯一开关：启用时校验驱动与 RCON 配置、初始化 runtime/gtnh 并注册控制、快照与 RCON 接口。关闭总开关时跳过全部 GTNH 业务校验、导入和初始化。应用启动只初始化本地工作区，Engine 不可达不阻止启动。

| 配置 | 环境变量 | 默认值 / 说明 |
| --- | --- | --- |
| gtnh.server.timeout | GTNH_SERVER_TIMEOUT | 120，整次后台任务总秒数，重启两步共用，不是 Docker 停止宽限期 |
| gtnh.server.driver.type | GTNH_SERVER_DRIVER_TYPE | docker |
| gtnh.server.driver.config.engine.url | GTNH_SERVER_DRIVER_CONFIG_ENGINE_URL | unix:///var/run/docker.sock |
| gtnh.server.driver.config.engine.cert_dir | GTNH_SERVER_DRIVER_CONFIG_ENGINE_CERT_DIR | 空；HTTPS 时为包含 ca.pem、cert.pem、key.pem 的绝对目录 |
| gtnh.server.driver.config.engine.timeout | GTNH_SERVER_DRIVER_CONFIG_ENGINE_TIMEOUT | 5，Engine 同步检查、按需创建或清理的总秒数 |

应用工厂将 engine.timeout 作为 engine_timeout、gtnh.server.timeout 作为 control_timeout 显式传入 DockerGTNHControl，分别限制同步操作（含创建和清理）和后台启停；配置文件与环境变量仍使用上表名称。

Engine 支持显式 Unix socket 或 https://主机:端口 加双向 TLS，不使用 Docker CLI 的当前 context，不接受带凭据的 URL。要求 Engine API >= 1.41。

container 的环境变量统一使用前缀 GTNH_SERVER_DRIVER_CONFIG_CONTAINER_：

| container 字段 | 环境变量后缀 | 规则 |
| --- | --- | --- |
| image | IMAGE | 必填，已经存在于配置 Engine 的镜像，不拉取镜像 |
| container_name | CONTAINER_NAME | 可省略、null 或空；配置优先，否则复用或生成持久名称 |
| jvm.xms | JVM_XMS | 默认 12G，Java 初始堆大小 |
| jvm.xmx | JVM_XMX | 默认 12G，Java 最大堆大小 |
| proxychains | PROXYCHAINS | 布尔值或字符串，默认 false。true 使用 proxychains4，字符串指定代理程序 |
| network_mode | NETWORK_MODE | bridge（默认）、host、none |
| ports | PORTS | 字符串数组，支持 HOST:CONTAINER 或 IPv4:HOST:CONTAINER[/tcp|udp] |
| volumes | VOLUMES | 字符串数组，支持 SOURCE:/TARGET[:ro|rw] |
| environment | ENVIRONMENT | 字符串键值映射，默认 {} |
| working_dir | WORKING_DIR | 容器内绝对 POSIX 路径，如 /server；省略或 null 继承镜像 |
| user | USER | 用户名、UID 或 user:group，如 "1000:1000"；YAML 也支持非负整数 UID |
| hostname | HOSTNAME | 容器主机名 |
| mem_limit | MEM_LIMIT | 内存上限，字节整数或容量字符串，如 8g；0 不设上限 |
| mem_reservation | MEM_RESERVATION | 内存软限制，如 4g；不能超过非零 mem_limit |
| shm_size | SHM_SIZE | /dev/shm 容量，如 64m |
| cpus | CPUS | CPU 配额，如 2.5；0 不限制，最多九位小数 |
| dns | DNS | DNS 服务器 IPv4/IPv6 字符串数组 |
| extra_hosts | EXTRA_HOSTS | 主机名到 IPv4/IPv6 或 host-gateway 的字符串映射 |
| restart | RESTART | "no"、always、unless-stopped、on-failure 或 on-failure:3 |

container_name 的非空配置优先（环境变量 > YAML）；否则读取 runtime/gtnh/container_name，不存在才生成 gtnh-admin-<UUID> 并在 container_name.lock 内原子持久化；该锁仅用于首次名称生成。空环境变量可覆盖 YAML 名称以启用自动命名。配置名称不会覆盖已有的备用名称文件；配置指定的同名容器可直接管理，不检查 owner 标签。

其余可选字段省略或设为 null 时不覆盖镜像/Engine 默认值；列表和映射也可使用 [] / {}。restart 的 "no" 在 YAML 中须加引号，避免被解析为布尔值。

容量单位接受 b、k/kb、m/mb、g/gb，大小写不敏感，以 1024 换算，支持如 1.5g；无单位整数按字节处理，最终必须为非负整数字节数。资源限制影响容器内进程，JVM 堆和原生内存总量应留在 mem_limit 范围内。

字段保持 Compose 命名：cpus 转为 Docker 的 NanoCpus，restart 转为 RestartPolicy，working_dir 等字段透传给 [Docker SDK 容器创建接口](https://docker-py.readthedocs.io/en/stable/containers.html)。

这是受限的 Compose 风格配置，**不是完整 Compose 文件**。未知键直接报错，不支持任意 Docker flags、privileged、auto_remove、端口范围、匿名卷、相对源路径或变量插值。host/none 网络不能同时配置 ports；host 网络应设置 ports: []。volumes 的源为 Engine 主机的绝对 POSIX 路径或具名卷，不是 gtnh-admin 容器内的路径；目标必须为唯一的绝对路径。世界、配置和需要保留的文件必须正确挂载，以免外部更换容器时丢失数据。

环境变量中的 PORTS、VOLUMES、ENVIRONMENT、DNS、EXTRA_HOSTS 使用 JSON；布尔值用 true/false，其他字段使用普通字符串或数值文本。例如：

~~~sh
export GTNH_SERVER_DRIVER_CONFIG_CONTAINER_WORKING_DIR=/server
export GTNH_SERVER_DRIVER_CONFIG_CONTAINER_USER=1000:1000
export GTNH_SERVER_DRIVER_CONFIG_CONTAINER_MEM_LIMIT=8g
export GTNH_SERVER_DRIVER_CONFIG_CONTAINER_CPUS=2.5
export GTNH_SERVER_DRIVER_CONFIG_CONTAINER_RESTART=unless-stopped
export GTNH_SERVER_DRIVER_CONFIG_CONTAINER_NETWORK_MODE=host
export GTNH_SERVER_DRIVER_CONFIG_CONTAINER_PORTS='[]'
export GTNH_SERVER_DRIVER_CONFIG_CONTAINER_VOLUMES='["/srv/gtnh:/server:rw"]'
export GTNH_SERVER_DRIVER_CONFIG_CONTAINER_ENVIRONMENT='{"EULA":"true"}'
~~~

DockerGTNHControl 在创建容器时覆盖镜像的 ENTRYPOINT 和 CMD，使用以下命令直接启动 Java。工作目录必须含有两个命令中引用的文件。

```sh
java -Xms12G -Xmx12G -Dfml.readTimeout=180 @java9args.txt -jar lwjgl3ify-forgePatches.jar nogui
```

堆大小为正整数加 K、M 或 G，单位忽略大小写。xms 不能大于 xmx。请根据可用内存调整两项，并为 JVM 堆外内存留出空间。环境变量分别为 GTNH_SERVER_DRIVER_CONFIG_CONTAINER_JVM_XMS、GTNH_SERVER_DRIVER_CONFIG_CONTAINER_JVM_XMX 和 GTNH_SERVER_DRIVER_CONFIG_CONTAINER_PROXYCHAINS。代理环境变量中的 true 和 false 忽略大小写，其他值作为程序名或绝对路径保留原始大小写。

YAML 中请使用未加引号的布尔值。设置 `proxychains: true` 时，控制器在 java 前添加 `proxychains4 -f /etc/proxychains.conf`。设置 `proxychains: proxychains` 或 `proxychains: /usr/local/bin/proxychains4` 可替换可执行文件。只接受单个文件名或容器内绝对路径，不支持相对路径、空格、额外参数或 shell 表达式。镜像原有的初始化脚本不会执行，所需文件和环境应提前准备好。

restart 配置是 [Docker Engine 的自动重启策略](https://docs.docker.com/engine/containers/start-containers-automatically/)，不是 gtnh-admin 对失败 API 操作的自动重试；POST stop 保留容器。处于 restarting 的容器也会先停止；stop 不覆盖容器 StopTimeout 或 Engine 默认宽限期，等待到期由 Engine 终止进程。stop 成功后不追加状态确认查询。退出码和 OOM 记录不阻止再次启动。

参数只在创建容器时应用。若需更换镜像、挂载或其他创建参数，请先备份并核对持久化数据，停止游戏并确认 stopped，调用 POST /api/v1/gtnh/server/cleanup 清理旧容器，再更新配置并重启全部 worker。新配置加载后，首次 validate、start 或 restart 会在缺失时创建实例。普通 restart 不会重建容器。

## 旧配置迁移

- 生命周期接口改用 /api/v1/gtnh/server/*。将 gtnh.control 整节改名为 gtnh.server，并把 GTNH_CONTROL_* 改为 GTNH_SERVER_*，包括本地 compose.yml 中的变量。启用 GTNH 时旧名称会触发启动错误。

- 顶层 rcon 映射移到 gtnh.rcon；RCON_HOST/PORT/PASSWORD/TIMEOUT 改为 GTNH_RCON_HOST/PORT/PASSWORD/TIMEOUT。删除 RCON_ENABLED 或早期 GTNH_RCON_ENABLED，接口统一随 gtnh.enabled。
- /api/v1/rcon/* 改为 /api/v1/gtnh/rcon/*，旧路径返回 404。
- 删除旧 gtnh.control.enabled 和 GTNH_CONTROL_ENABLED，统一使用 gtnh.enabled / GTNH_ENABLED。
- gtnh.enabled 缺省仍为 true；启用时必须提供驱动的 image，container_name 可选，只运行其他模块时设置 gtnh.enabled: false。
- 更早的 gtnh.rcon_host/rcon_port/rcon_password/rcon_timeout 扁平字段改为 gtnh.rcon.host/port/password/timeout。
- 字符串 gtnh.server.driver 改为对象，驱动名放在 driver.type。
- engine_url、cert_dir 移到 driver.config.engine.url/cert_dir。
- container_name 移到 driver.config.container.container_name，并配置 image 和持久化挂载。
- 删除旧 GTNH_CONTROL_ENGINE_URL/CONTAINER_NAME/CERT_DIR/DRIVER 环境变量。
- 升级时从 container 中删除 entrypoint、command、labels、pids_limit、tty、stdin_open、read_only 和 init，即使值为 null 或空映射也要删除。启用 GTNH 时这些旧键会触发未知字段错误。对应环境变量不再读取。
- 直接使用配置的 container_name 管理同名容器，不再校验归属标签；旧 operation.lock、owner、owner.lock、operation.json 不再读取，残留无需清理。升级后重启所有 worker。

## 运行目录与日志

启动时总会创建项目根 runtime/，GTNH 使用 runtime/gtnh/，使用 container_name 保存自动生成的名称，container_name.lock 仅保护首次名称生成，不参与启停；显式配置名称时无需创建名称文件或名称锁。runtime/ 已被 Git 和镜像构建上下文忽略。不要删除或替换正在使用的运行目录，部署重建时应保留挂载，详见 [部署说明](deployment.md)。

| 环境变量 | 默认值 | 说明 |
| --- | --- | --- |
| LOG_LEVEL | INFO | DEBUG、INFO、WARNING、ERROR、CRITICAL，大小写不敏感 |
| LOG_DIR | 空 | 留空仅控制台，非空增加 default.log 和 error.log；目录须可写 |

日志目录相对路径按进程工作目录解析，支持 ~。Docker 推荐使用绝对可写目录和持久挂载，见 [日志说明](logging.md)。.env.example 列出支持的变量；应用不自动加载 .env。GTNH 使用内置 SQLite，无需单独配置数据库或 Redis。
