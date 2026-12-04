# Linux / NAS 部署

## 构建与运行

在项目根目录执行，Dockerfile 位于 `docker/`，构建上下文必须是项目根目录：

```sh
docker build -f docker/Dockerfile -t redstinger:local .
docker run -d --name redstinger --restart unless-stopped -p 8000:8000 redstinger:local
```

默认访问 `http://<NAS地址>:8000/api/v1/health`，预期 HTTP 200，业务码 `0`，`data.status` 为 `ok`。接口文档默认开启，交互式页面位于 `/docs`，原始 OpenAPI 位于 `/api/v1/openapi.json`；设置 `app.docs.enabled: false` 或 `APP_DOCS_ENABLED=false` 并重启后关闭两者，不影响业务接口和健康探针。

配置优先级是环境变量 > `/app/config.yaml`。镜像仅将仓库的 `config.example.yaml` 复制为默认配置，不包含开发机真实 `config.yaml`；默认预设 `APP_HOST=0.0.0.0`。自定义名称和端口可改用下面的启动命令：

```sh
docker run -d --name redstinger --restart unless-stopped \
  -e APP_NAME=redstinger-nas -e APP_PORT=9000 \
  -p 9000:9000 redstinger:local
```

Gunicorn 和健康探针都通过同一个加载器读取 `APP_HOST`、`APP_PORT`，不再固定端口。修改容器端口后必须同步调整 `-p` 右侧的容器端口；Dockerfile 的 `EXPOSE 8000` 仅描述默认端口。若更改主机地址，请保持它能接收所需的容器外连接。

也可用 Docker 的 `--env-file` 读取自行准备的环境文件，变量见 `.env.example`；应用本身不自动读取 `.env`。文件配置可用只读挂载覆盖 `/app/config.yaml`，环境变量仍优先。日志配置和挂载见 [配置说明](configuration.md) 与 [日志说明](logging.md)。

## 业务模块开关

`gtnh.enabled`、`health_check.enabled` 默认开启，分别可用 `GTNH_ENABLED`、`HEALTH_CHECK_ENABLED` 覆盖；布尔环境值只接受 `true`/`false`，修改后重启。关闭 GTNH 后不导入和初始化模块、不注册 RCON 路由/hooks/OpenAPI，相关接口返回 404；无效连接字段或 `GTNH_RCON_*` 环境变量也会被忽略。模块启用而密码为空时，接口仍存在，调用返回业务码 1001 / HTTP 503。

关闭健康模块后 `/api/v1/health` 返回 404，必须同时关闭 Docker 镜像中的健康探针，例如：

```sh
docker run -d --name redstinger --restart unless-stopped \
  --no-healthcheck -e HEALTH_CHECK_ENABLED=false \
  -p 8000:8000 redstinger:local
```

独立运行健康探针时，它会识别健康模块关闭并明确报错，不发送 HTTP，也不会把停用状态伪装成健康。两个业务模块都可关闭，服务仍能启动；`APP_DOCS_ENABLED` 独立决定 `/docs` 与 OpenAPI 是否存在。

部署验收应分别验证开关的环境覆盖、关闭模块的接口 404 和 OpenAPI 条目消失、两模块均关闭仍能启动。全局应用配置、YAML 语法、模块节映射结构及 enabled 本身仍需合法，不能通过关闭模块跳过这些检查。

## 使用代理构建

先编辑 `scripts/build.sh` 顶部的 `PROXY_HOST` 常量，填写完整代理地址（协议、主机、端口），例如 `http://192.168.1.10:7890`。该地址仅为格式示例，须替换为构建环境能够访问的实际代理；默认留空，未填写时脚本会提示并退出。

```sh
sh scripts/build.sh
```

脚本自动定位项目根目录，以 `docker/Dockerfile` 构建 `redstinger:local`，通过 `--build-arg` 传入 `http_proxy`、`https_proxy`、`HTTP_PROXY`、`HTTPS_PROXY`。HTTP 和 HTTPS 流量共用 `PROXY_HOST`，构建失败时保留 Docker 的退出码。

这些是 Docker 预定义的代理参数，无需在 Dockerfile 中追加 ARG 或 ENV；它们用于构建步骤中的网络访问。拉取基础镜像使用的 Docker daemon/BuildKit 代理需要在构建主机另行配置，不能仅靠这些参数解决。参见 [Docker 构建代理参数](https://docs.docker.com/build/building/variables/#proxy-arguments)。

代理地址必须能从构建网络访问；常规桥接网络中 `127.0.0.1` 指向构建容器自身，不是 NAS 主机。脚本不改动 Docker 网络模式。

## 镜像与运行约定

基础镜像来自 Docker Hub 官方 `docker.io/library/python:3.13-slim`。通过 `python -m pip install --no-cache-dir uv==0.12.19` 安装固定版本 uv，再读取 `uv.lock` 安装生产依赖，不安装 pytest、Ruff。构建时新建 Linux 虚拟环境，不复制本机 `.venv`。

`.dockerignore` 仅放行 Dockerfile、Gunicorn 配置、依赖声明、README、config.example.yaml 和源码，并排除源码中的缓存、环境文件和日志。真实 `config.yaml` 不进入构建上下文。

容器以 UID 10001 的非 root 用户运行，工作目录为 `/app`，`PYTHONPATH=/app/src` 让 Gunicorn 配置、应用和健康探针共享源码导入路径。保留 Dockerfile 的 Gunicorn CMD，使用 `/app/gunicorn.conf.py` 加载配置，通过 `app:create_app()` 创建应用，默认监听 `0.0.0.0:8000`。访问和错误日志输出到标准输出/错误。

Gunicorn 配置为 `worker_class="gevent"`、`workers=2`、`worker_connections=64`、`preload_app=False`。gevent worker 在加载 Flask 应用前 patch 网络 I/O，同步 mctools 等待 RCON 时会让出 greenlet。不要通过命令行或 `GUNICORN_CMD_ARGS` 启用 `--preload`、改成 sync worker，或覆盖这些并发设置而跳过验收。

Windows 本地仍用 `uv run python src/app.py`，入口在导入 Flask 前 patch，再运行 gevent WSGIServer；这是本地运行与测试方式，生产继续使用 Gunicorn。

默认启用健康模块时，镜像探针每 30 秒调用配置主机和端口的 `/api/v1/health`；通配地址 `0.0.0.0`、`::` 分别转为 `127.0.0.1`、`::1`。HTTP 请求超时为 3 秒，Docker 检查超时为 5 秒，连续失败 3 次标记 unhealthy，启动宽限期 10 秒。检查只验证 HTTP 服务存活，unhealthy 状态不会自行触发 Docker 重启。

## 检查与停止

使用 `--no-healthcheck` 时容器没有健康状态，跳过下面读取 `State.Health.Status` 的命令。

```sh
docker logs redstinger
docker inspect --format '{{.State.Health.Status}}' redstinger
docker stop redstinger
docker rm redstinger
```

停止时 Docker 将信号发送给 Gunicorn；后端容器不保存业务数据，白名单增删由 GTNH 服务端执行和保存。停止 redstinger 不会停止 GTNH。

## 验证范围

代理构建脚本已通过 Windows Git 自带 sh 的语法检查及替身命令验证，覆盖未填写代理时退出、含空格路径、代理参数和失败退出码传递；验证未调用真实 Docker。

Windows 本地测试验证配置合并、Gunicorn 配置值、健康探针参数及 Flask 接口；隔离子进程中的 gevent WSGIServer 与回环假 RCON 用于验证并发等待和总时限。未在本机执行 Docker、WSL 或 Linux Gunicorn；镜像构建、真实 worker 行为及实际端口映射需要在 Linux/NAS 验证。

基础 Python 镜像使用可更新的 3.13 标签；若要求镜像逐位可复现，需要额外固定镜像 digest。构建只拉取 Docker Hub 的 Python 镜像，安装 uv 和依赖仍需访问 Python 包索引。安装方式参考 [uv 官方 PyPI 安装说明](https://docs.astral.sh/uv/getting-started/installation/#pypi)。

## GTNH RCON 连接与验收

在 GTNH 服务端的 `server.properties` 中启用 `enable-rcon=true`，配置 `rcon.port` 和 `rcon.password`，按服务端要求重启后生效。后端的 `gtnh.rcon_host`、`gtnh.rcon_port`、`gtnh.rcon_password` 必须对应此服务端，`rcon_timeout` 是整次 RCON 连接、认证和命令操作共用的总秒数，同时传给 socket 作为超时值；HTTP 排队等额外耗时不在此预算内。

部署时使用真实配置的只读挂载或 `--env-file` 提供 `GTNH_RCON_HOST`、`GTNH_RCON_PORT`、`GTNH_RCON_PASSWORD`、`GTNH_RCON_TIMEOUT`，不要把密码写入镜像。Docker 桥接网络下的 `127.0.0.1` 指向后端容器自身，需要配置容器实际可访问的 GTNH 服务地址；当前 mctools RCON 客户端使用 IPv4 socket。

启动 HTTP 服务不会连接 GTNH。以下验收需启用 `gtnh.enabled` 和 `health_check.enabled`，按顺序进行：

1. 请求 `/api/v1/health` 确认 HTTP 服务存活，再请求 `GET /api/v1/gtnh/rcon/status`，确认 `connected` 和 `authenticated` 为 `true`、`elapsed_ms` 非负；此接口不发送游戏命令。
2. 请求 `GET /api/v1/gtnh/rcon/list`，对照服务端控制台 `list` 的在线人数、人数上限和名字，验证无人在线时返回空数组。
3. 请求 `GET /api/v1/gtnh/rcon/whitelist` 和 `GET /api/v1/gtnh/rcon/whitelist/list`，确认两个接口与控制台 `whitelist list` 返回相同的 `count`、`players`；不以此推断白名单开关状态。
4. 在隔离服务端使用专用测试玩家，调用 `GET /api/v1/gtnh/rcon/whitelist/add?player_name=RconTestPlayer`，查询确认后，再调用相应的 `/whitelist/remove` 并再次查询，检查服务端成功回复和实际名单。测试玩家名须是 1 至 16 个英文字母、数字或下划线。
5. 验证未配置密码、错误密码和连接失败均返回对应业务错误，健康检查仍正常；非法或未知查询参数返回 422，写端点 HEAD 返回 405 且不修改名单，RCON 响应均带 `Cache-Control: no-store`。

白名单增删按当前约定使用 GET，访问 URL 就会触发修改；客户端和代理不得对这些地址预取或自动重试。收到业务码 1006 表示服务端明确拒绝命令；收到 1007 表示写入结果未知，应先通过白名单查询确认实际状态，再决定是否再次操作。连接断开或超时不证明命令未生效。

当前 HTTP 接口按用户要求公开；RCON 密码仅用于后端连接，不是 HTTP 鉴权凭据。RCON 不提供传输加密，部署时限定在可信内网。RCON 只能操作正在运行的服务端，容器启停使用下文的独立驱动。存档、备份和性能监控尚未实现。

Windows 本地验证使用模拟客户端、Flask test client，以及隔离子进程中的 gevent HTTP 服务和回环假 RCON；实际 RCON 端口连通性、模组回复格式、白名单修改及 Linux/NAS 容器连接仍需由用户在部署环境验收。

## Gunicorn/gevent 并发验收

以下验收由用户在 Linux/NAS 的隔离环境完成，不在本地运行 Docker 或修改生产服务器。使用真实 Gunicorn 配置与可控制延迟的测试 RCON 服务，启用 GTNH 与健康模块，并保持 `worker_class="gevent"` 和 `preload_app=False`：

1. 同时发起至少 3 个等待 RCON 回复的只读请求，使其等待时间足以观察；等待期间持续请求 `/api/v1/health`，应保持 HTTP 200，无需等慢请求结束或超时。
2. 分别让连接/登录或读取阶段超过 `GTNH_RCON_TIMEOUT`，检查业务码 1004 / HTTP 504，并确认连接关闭后能继续处理新请求；分段缓慢回复也不能反复重置整次操作时限。
3. 在隔离服务端让白名单写命令发出后延迟回复，检查返回业务码 1007 / HTTP 502；确认没有自动重复发送，随后查询真实名单判断结果。
4. 给并发请求分别设置不同的 `X-Trace-ID`，例如 `rcon-a`、`rcon-b`、`health-c`，核对每个响应原样返回自己的 ID；出现业务或异常日志时，同一请求的日志与响应 ID 必须一致。
5. 查看 Gunicorn 启动日志和实际加载配置，确认使用 gevent 与 2 个 worker，未通过环境变量或启动参数改为 sync 或预加载。再次确认 `/docs`、OpenAPI、健康检查和现有 RCON 返回格式保持不变。

本地隔离测试覆盖协作 I/O 的核心行为，不能代替 Linux Gunicorn 的进程模型、容器网络或真实 GTNH 验收。

## Docker 生命周期控制

只操作已有的 GTNH 容器。Docker Engine API 需为 1.41 或更新版本。镜像默认不挂载 socket，不开放生命周期接口。启用后，能访问 HTTP 服务的人就能启停 GTNH。只向可信管理员开放，建议将端口绑定到回环地址并通过受控入口访问。

同机部署可将有权限的 Unix socket 挂载到容器内。redstinger 使用 UID 10001，需要额外赋予 socket 所属组的权限。**直接挂载 Docker socket 等于授予后端进程管理整个引擎的权限，即使挂载标记为只读。** 可用受限代理或 Engine 授权插件只允许版本查询、目标容器检查和启停。以下命令仅供已决定授予引擎权限的 Linux 隔离环境使用，先将 `gtnh` 替换为实际容器名。

```sh
docker run -d --name redstinger -p 127.0.0.1:8000:8000 \
  --mount type=bind,src=/var/run/docker.sock,dst=/var/run/docker.sock \
  --group-add "$(stat -c '%g' /var/run/docker.sock)" \
  -e GTNH_CONTROL_ENABLED=true -e GTNH_CONTROL_CONTAINER_NAME=gtnh \
  redstinger:local
```

远程部署使用 `GTNH_CONTROL_ENGINE_URL=https://主机:2376` 和 `GTNH_CONTROL_CERT_DIR=/run/docker-certs`。将证书目录只读挂载到该路径，保证运行用户可读取。服务端证书须匹配主机名，客户端证书也应限制权限。见 [Docker Engine 访问保护](https://docs.docker.com/engine/security/protect-access/)。

容器须长期保留，入口必须处理或转发 SIGTERM 或 SIGINT，并允许 Java 保存世界后退出。若启动脚本用 `while true` 重启 Java，先改为单次 `exec java` 或使用能转发信号、等待退出的入口。驱动不修改重启策略，不发送 RCON 命令。容器退出码不能证明存档成功。

[Docker stop](https://docs.docker.com/reference/cli/docker/container/stop/) 使用 `t=-1`，避免等待超时触发 SIGKILL。后端按配置限制等待时间，代理和客户端超时应略长于此值。**客户端断线或超时后，Engine 可能仍在执行停止。** 先查状态和日志，不要自动重发。重启中止可能留下已停止的容器，确认安全后再手动启动。

| 业务码 | HTTP | 处理方式 |
| --- | --- | --- |
| 1101 | 502 | 检查 Engine 版本、权限、连接和证书 |
| 1102 | 404 | 检查容器是否存在且名称完全匹配 |
| 1103 | 409 | 检查并发操作、暂停或重启等状态、停止信号、自动删除设置和退出码 |
| 1104 | 504 | 操作在写入前超时，检查网络或引擎 |
| 1105 | 502 | 写入后未确认结果，先检查状态与日志 |

隔离验收时，先备份测试世界并核对 `GET /api/v1/gtnh/status`。分别 POST 同级 `start`、`stop` 和 `restart`，核实容器 ID 未变、日志有保存完成记录、世界数据重启后仍在。停止后遇到 OOM 或退出码不属于 0、130、143，重启会中止。模拟慢停止时，验证健康检查仍可响应、并发启停返回 409、超时后不会接着启动。容器运行后另查 RCON 和游戏连接。若原 MCP 的恢复流程仍在使用，恢复期间须停用本控制入口，双方未共享恢复锁。
