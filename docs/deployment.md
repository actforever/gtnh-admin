# Linux / NAS 部署

## 直接启动

在项目根目录执行 `uv sync --locked` 安装依赖，准备好 `config.yaml` 后，在 macOS/Linux 使用 `sh deploy/run_gunicorn.sh`。脚本定位项目根目录，加载 `deploy/gunicorn.conf.py`；启动时不重新同步依赖，更新依赖后须先重新执行 `uv sync --locked`。

本地可用 `uv run python deploy/run_werkzeug.py` 启动 Werkzeug，Windows 同样适用。该入口先执行 gevent patch，保持网络等待与后台任务可用，关闭调试器和自动重载；[Werkzeug 开发服务器](https://werkzeug.palletsprojects.com/en/stable/serving/) 不用于生产。

两种入口均按环境变量 > 根目录 `config.yaml` 读取 `app.name`、`app.host`、`app.port`。原 `uv run python src/app.py` 仍启动 gevent WSGIServer。

## Compose 部署

同一镜像启动 api 与 kernel。仅 api 向宿主机发布 8000 端口，kernel 在 Compose 网络内使用 8000 端口。只运行一个 kernel，勿向外发布其端口。api 配置 APP_KERNEL_HOST=kernel，kernel 不设置此项。游戏目录、运行目录、引擎挂载与 RCON 配置均放在 kernel。健康探针分别检查各容器自身，网关健康不保证内核可用。禁用模块时在两个服务中同步设置开关。

从旧版升级时，先在原目录执行 docker compose down，再修改 compose.yml。将 backend、worker 服务分别改名为 api、kernel，同步修改 depends_on、启动脚本 deploy/run_kernel.sh 和 APP_KERNEL_HOST=kernel。旧变量 APP_WORKER_HOST 和 YAML 配置 app.worker_host 已停用，后者改为 app.kernel_host。默认发布 0.0.0.0:8000，接口无鉴权，请限制可访问的来源。

迁移前先停止旧 Compose 项目并备份游戏目录和 runtime。新项目名称会改变默认网络与服务名，已部署的客户端应核对后端地址。不要让两个项目同时操作游戏。单机独立模式可直接使用 sh deploy/run_kernel.sh，另起网关时给网关设置 APP_KERNEL_HOST，内核必须在该主机 8000 端口监听。

升级时同步更新本地 compose.yml 中的 GTNH_CONTROL_* 为 GTNH_SERVER_*，并将自定义 config.yaml 中的 gtnh.control 改为 gtnh.server。

在项目根目录执行。只部署 gtnh-admin 后端，GTNH 镜像、游戏目录及 RCON 服务需另行准备。

首次部署时执行 `cp compose.example.yml compose.yml`，再编辑本地配置。仓库只跟踪 [Compose 模板](../compose.example.yml)。从旧版升级前先将现有 `compose.yml` 备份到仓库外，更新后恢复本地配置并对照模板检查差异。

将 `compose.yml` 中 `GTNH_SERVER_DRIVER_CONFIG_CONTAINER_VOLUMES` 和 kernel `/gtnh` 挂载的 `source` 都改为同一宿主机绝对路径，例如 `/home/hank/GTNH`。该目录须已存在，包含游戏存档及备份。后端通过 `GTNH_SNAPSHOT_SERVER_DIR=/gtnh` 访问它。

**默认的独立挂载不支持跨挂载恢复存档。** 需要恢复时，按[快照部署说明](#快照部署与故障处理)改用共享父目录挂载。

> **部署前请限制访问。** Compose 默认发布 `0.0.0.0:8000` 并挂载宿主机 Docker 套接字，HTTP 接口尚未鉴权。仅本机使用时将端口映射改为 `127.0.0.1:8000:8000`。仅测试 HTTP 时请移除套接字挂载，关闭 GTNH 不会取消挂载。

```sh
# 在 .env 或宿主机环境中设置 GTNH_RCON_PASSWORD。
# 已有目录请检查 容器运行用户的写权限，不要覆盖原有数据。
test -d ./runtime || mkdir -m 0750 ./runtime
docker compose config -q
docker compose up -d --build
docker compose ps
docker compose logs --tail=50 api kernel
curl -fsS http://127.0.0.1:8000/api/v1/health
```

- 默认使用镜像内置配置。如需自定义文件，先准备 `config.yaml`，再取消对应只读挂载的注释。环境变量优先。宿主机默认发布到所有 IPv4 接口的 8000 端口。独立文档端口需另外发布。停用健康模块时在服务下增加 `healthcheck: {disable: true}`。
- 只验证 HTTP 时在 Compose 的 `environment` 中设置 `GTNH_ENABLED: "false"`，移除 `GTNH_RCON_PASSWORD` 行和后端的 `/gtnh` 挂载。启用时将 `GTNH_RCON_HOST` 指向后端可达的游戏服地址。健康检查通过仅表示 HTTP 可用，可分别访问 `/api/v1/server/info` 和 `/api/v1/rcon/info` 检查引擎与 RCON。
- 默认挂载 `/var/run/docker.sock`。常规 Linux 环境下，容器内 root 通常可直接访问该套接字，`group_add` 保持注释。若改用非 root 用户且套接字允许所属组读写，可取消 `group_add` 的注释，并在启动前执行 `export DOCKER_GID=$(stat -c '%g' /var/run/docker.sock)`。使用远程引擎时移除本地套接字挂载，按下文配置双向 TLS。
- 默认将项目根目录的 `./runtime` 挂载到 `/app/runtime`。从旧版具名卷升级时，请先停止旧服务，备份并迁移整个卷的数据，避免丢失快照索引和控制状态。要复用已有数据或操作游戏存档，请修改 `compose.yml` 中对应的 `source` 并确认目录可写。恢复时按下文快照目录布局调整挂载和环境变量。切换挂载不会自动迁移数据。
- 镜像默认以 root（UID 0）运行。由旧版 UID 10001 升级时，保留已有数据和属主。新文件可能归宿主机 root 所有，回退旧镜像或改用非 root 用户前，检查运行目录、快照和日志的读写权限。

## 单独构建与运行

在项目根目录执行，构建上下文为当前目录。预先准备好上文中的配置文件与运行目录。

```sh
docker build -t gtnh-admin:local .
docker run -d --name gtnh-admin --restart unless-stopped -p 127.0.0.1:8000:8000 \
  --mount type=bind,src="$PWD/config.yaml",dst=/app/config.yaml,readonly \
  --mount type=bind,src="$PWD/runtime",dst=/app/runtime gtnh-admin:local
```

需要代理时，先导出 `HTTP_PROXY` 和 `HTTPS_PROXY`，再运行 `docker build --build-arg HTTP_PROXY --build-arg HTTPS_PROXY -t gtnh-admin:local .`。镜像复制 `deploy/` 中的 Gunicorn 配置与启动脚本，通过 `sh /app/deploy/run_gunicorn.sh` 启动。

在宿主机访问 `http://127.0.0.1:8000/api/v1/health`，预期 HTTP 200，业务码 `0`，`data.status` 为 `ok`。接口文档默认开启，交互式页面位于 `/docs`，原始 OpenAPI 位于 `/api/v1/openapi.json`；设置 `app.docs.enabled: false` 或 `APP_DOCS_ENABLED=false` 并重启后关闭两者，不影响业务接口和健康探针。

配置优先级是环境变量 > `/app/config.yaml`。镜像仅将仓库的 `config.example.yaml` 复制为默认配置，不包含开发机真实 `config.yaml`；默认预设 `APP_HOST=0.0.0.0`。自定义名称和端口可改用下面的启动命令：

```sh
docker run -d --name gtnh-admin --restart unless-stopped \
  -e APP_NAME=gtnh-admin-nas -e APP_PORT=9000 \
  --mount type=bind,src="$PWD/config.yaml",dst=/app/config.yaml,readonly \
  -p 127.0.0.1:9000:9000 gtnh-admin:local
```

Gunicorn 和健康探针都通过同一个加载器读取 `APP_HOST`、`APP_PORT`，不再固定端口。修改容器端口后必须同步调整 `-p` 右侧的容器端口；Dockerfile 的 `EXPOSE 8000` 仅描述默认端口。若更改主机地址，请保持它能接收所需的容器外连接。

也可用 Docker 的 `--env-file` 读取自行准备的环境文件，变量见 `.env.example`；应用本身不自动读取 `.env`。文件配置可用只读挂载覆盖 `/app/config.yaml`，环境变量仍优先。日志配置和挂载见 [配置说明](configuration.md) 与 [日志说明](logging.md)。

## 模块与 RCON

gtnh.enabled 和 health_check.enabled 控制两个业务模块，对应 GTNH_ENABLED、HEALTH_CHECK_ENABLED；GTNH 内的 RCON 接口与控制和备份接口一起随 GTNH 注册。关闭健康模块时部署须加 --no-healthcheck。RCON 密码必填，缺失或空白会使应用启动失败。

配置 GTNH_RCON_HOST、GTNH_RCON_PORT、GTNH_RCON_PASSWORD、GTNH_RCON_TIMEOUT，确认服务端已开启 RCON，在可信内网使用。隔离验收时：

1. GET /api/v1/rcon/info 检查目标、认证和总连接耗时。
2. GET /api/v1/rcon/list 与实际在线玩家比较；GET /api/v1/rcon/whitelist 与实际白名单比较。
3. 选择原本不在白名单的测试玩家，连续两次 POST /api/v1/rcon/whitelist/add?player_name=RconTestPlayer，再连续两次 POST remove。两组请求的 changed 均应先为 true 再为 false，核对 message 和实际名单。
4. GET/HEAD 访问写路径应为 405 且无副作用。结果未知（1007/200）先查名单，不能自动重试。

旧 /api/v1/gtnh/* 和 RCON status 已移除，名字允许 1–16 位英文字母、数字或下划线。POST /api/v1/snapshot/create 仅触发手动备份。当前未实现存档 /save 和性能监控。

## Gunicorn/gevent 并发验收

保留镜像 Gunicorn 入口：网关 2 个 gevent worker，内嵌内核时 1 个，每个最多 64 个连接，preload_app=False；不使用 sync worker 或 --preload。本地入口同样使用 gevent，Windows 不运行 Gunicorn/Docker。

在 Linux/NAS 隔离环境验证慢 RCON、慢 Engine 停止期间，健康检查与其他只读请求仍能响应；X-Trace-ID 不串用。让连接或读取超过总时限，核对 RCON 1004/200、写入后 1007/200，不自动重试。

## 独立文档地址

设置 APP_DOCS_HOST 和 APP_DOCS_PORT 后重启 api。独立监听时，主端口访问 /docs 应返回 404，文档端口访问 /docs 和 /api/v1/openapi.json 应返回 200，访问 /api/v1/health 应返回 404。健康探针继续使用主端口。容器内如需映射文档端口，可设置 APP_DOCS_HOST=0.0.0.0、APP_DOCS_PORT=8001 并使用 `-p 127.0.0.1:8001:8001` 限制到宿主机本地。

## Docker 生命周期

目标容器缺失时，validate、start 和 restart 会使用 Engine 已有镜像创建容器。validate 不会启动它。日常启停和重启复用同一容器 ID。世界、模组配置等所有需保留的数据必须正确配置 volumes，不能依赖容器可写层。挂载源路径属于 Engine 主机，远程 Engine 亦如此。

要直接运行整合包，请让镜像提供兼容的 Java，将游戏目录挂载到工作目录，保留整合包的 java9args.txt 和 lwjgl3ify-forgePatches.jar。以下为 gtnh.server.driver.config.container 的配置示例，按实际路径和镜像名修改。

```yaml
image: gtnh-proxychains:local
working_dir: /gtnh
jvm:
  xms: 12G
  xmx: 12G
proxychains: true
volumes:
  - /srv/gtnh:/gtnh
  - /srv/proxychains.conf:/etc/proxychains.conf:ro
```

启用代理前在游戏镜像内安装兼容的代理程序。true 默认使用 PATH 中的 proxychains4。若只有 proxychains，可填写 `proxychains: proxychains`。程序不在 PATH 中时填写容器内绝对路径。运行用户须能执行该程序并读取 /etc/proxychains.conf。配置文件可随镜像提供或如上只读挂载。控制器不会安装软件或验证代理连通性。请在重建后核对 Mojang 登录、DNS 解析及停服保存日志。关闭代理时可省略代理配置挂载。

先在隔离环境准备 GTNH 镜像和测试世界，验证 Java 收到停止信号后能保存世界并退出。新建容器跳过镜像入口和整合包启动脚本。按 config.example.yaml 配置 image、container_name、jvm、proxychains、network_mode、ports、volumes、environment 后，通过 gtnh.enabled 统一开启模块和控制接口。需要固定启动目录时配置 container.working_dir，例如 /server；可再配置 user、资源限制和 restart。确保世界和临时文件目录可写。修改创建参数后须重启 gtnh-admin 并重建 GTNH 容器，已运行的容器不会因 start 再次调用而更新。

container_name 可选：显式配置的名称直接作为控制目标，已有同名容器也会被管理；未配置时在 runtime/gtnh/container_name 生成并保存名称。后续配置值优先，详见配置说明。

为 gtnh-admin 持久挂载 /app/runtime，容器默认以 root（UID 0）运行，宿主机 bind mount 必须可写。自动生成的容器名位于 /app/runtime/gtnh/container_name，内核重启时复用此目录和配置。container_name.lock 仅用于首次名称生成，不参与启停；不要在运行时删除名称文件或名称锁文件。

以下仅供已准备好配置文件与可写 runtime 目录的 Linux 隔离环境使用：

~~~sh
docker run -d --name gtnh-admin -p 127.0.0.1:8000:8000 \
  --mount type=bind,src=/srv/gtnh-admin/config.yaml,dst=/app/config.yaml,readonly \
  --mount type=bind,src=/srv/gtnh-admin/runtime,dst=/app/runtime \
  --mount type=bind,src=/var/run/docker.sock,dst=/var/run/docker.sock \
  gtnh-admin:local
~~~

Docker socket 赋予后端引擎管理权限，readonly 挂载不能限制 API 写操作。当前 HTTP 接口公开，入口应限定可信管理员。Engine 授权代理需允许版本/info、镜像检查、目标容器检查、创建、启动、停止，使用 cleanup 时还需允许按 ID 删除指定容器。无需拉取或删除镜像，也无需删除卷。

远程使用 GTNH_SERVER_DRIVER_CONFIG_ENGINE_URL=https://主机:2376 和 GTNH_SERVER_DRIVER_CONFIG_ENGINE_CERT_DIR=/run/docker-certs，目录只读挂载 ca.pem、cert.pem、key.pem，确保容器运行用户可读。验证证书主机名，参见 [Docker Engine 访问保护](https://docs.docker.com/engine/security/protect-access/)。

要求 API >= 1.41；应用启动只初始化本地工作区，info 请求才检查引擎健康。参数是 [Compose 风格](https://docs.docker.com/reference/compose-file/services/) 的受限子集，host 网络须 ports: []；完整规则见 [配置说明](configuration.md)。

## 操作与故障处理

| 方法与路径 | 行为 |
| --- | --- |
| GET /api/v1/server/status | 查询服务状态 |
| GET /api/v1/server/logs | 查询最近的服务日志，默认 lines=10、skip=0 |
| GET /api/v1/server/info | 检查控制器健康和耗时，不创建容器 |
| POST /api/v1/server/validate | 检查并按需准备服务资源 |
| POST /api/v1/server/start | 启动已有实例，缺失时先创建 |
| POST /api/v1/server/stop | 停止服务，保留已有资源 |
| POST /api/v1/server/restart | 重启服务，缺失时先创建 |
| POST /api/v1/server/cleanup | 清理已停止服务的资源 |

POST validate 同步检查资源是否存在，缺失时创建，不启动服务。创建成功或已有资源时均返回 HTTP 200，data 为 null。该操作不检查游戏是否就绪。

POST cleanup 同步清理已停止服务的资源，HTTP 200 的 data.removed 表示本次是否实际删除。Docker 驱动只删除名称匹配且处于 created 或 exited 的容器。容器不存在时返回 removed=false，不执行创建。服务未停止、维护锁冲突或启动结果未确认时返回 HTTP 200 和业务码 1103。清理会丢弃容器可写层和本地容器日志，保留镜像、卷与挂载目录。请先核对容器名称和数据挂载。清理后可继续轮询 status。

logs 从末尾跳过 skip 行后取 lines 行，data.lines 按原顺序返回标准输出和错误。lines 为 1 到 100，skip 非负，两者之和至多 10000。日志文本超过 8 KiB 时保留末尾并以省略号标记。服务停止后仍可查询，容器缺失时返回空列表。日志可能包含玩家 IP 和聊天记录，HTTP 无鉴权，务必限制访问。

所有接口拒绝正文，除 logs 外不接受查询参数。start/stop/restart 先同步检查状态，运行时读取已记录的生命周期阶段。data.state 是 starting/started/stopping/stopped 等对外阶段。运行且 ready 的 start 返回“服务已经启动”；处于 starting 阶段的 start 返回“服务正在启动”；已停止服务的 stop 返回“服务已经停止”：HTTP 200、code=0、accepted=false。validate 按准确名称检查容器，缺失时使用本地镜像创建，创建受共享维护锁和 engine.timeout 限制。start 和 restart 自动调用 validate。status 和 stop 在容器缺失时返回 stopped，不创建资源。已有容器沿用原配置，普通重启不会应用新的镜像、环境变量、端口或挂载。

新任务返回 202、accepted=true、in_progress=true，并使用“正在启动服务”“正在停止服务”或“正在重启服务”。进程运行但就绪检查失败时 start 返回 202、“服务正在启动”、in_progress=true；已停止服务的 start 提交启动任务，已停止服务的 stop 返回“服务已经停止”。Docker 正在停止时不创建任务，返回 202、accepted=false、in_progress=true、“服务正在停止”。各启停请求独立判断，启动、停止和重启受存档维护保护。预检查失败直接返回错误。

status 的 data 包含 state/running/ready/checked_at；启停和重启接口的 data 仅包含 accepted/in_progress/state；info 仅返回 healthy 与 elapsed_ms。state 为 starting、started、stopping、stopped、restarting、restoring、unavailable。运行中的服务输出 Done 标志后为 started/ready=true，之前为 starting/ready=false，输出 Stopping server 后为 stopping/ready=false；已停止为 stopped。存在活跃 restore 时返回 restoring，并拒绝其他生命周期操作。RCON 失败不会丢失生命周期状态，也不向 control 响应暴露 RCON 错误细节。

status/info 同步访问 Engine，不创建查询任务、不等启停任务。Engine 查询受 engine.timeout 限制。status 的 Engine 网络失败为 1101/200 或 1104/200；info 返回 healthy=false。running=true 只表示进程存在，ready=true 表示本次启动已完成且尚未收到停服信号。

[Docker stop](https://docs.docker.com/reference/cli/docker/container/stop/) 不指定 timeout，使用容器 StopTimeout 或 Engine 默认宽限期（Linux 未配置时为 10 秒）；先发送停止信号，到期仍未退出则由 Engine 发送 SIGKILL。后端在 stop 成功返回后保留容器，不追加状态确认查询，也不再用 -1 覆盖为无限等待。gtnh.server.timeout 是后台任务总时限，超时不会撤销 Engine 操作，也不触发自动重试。Java 应在宽限期内保存退出，否则 Engine 终止进程可能导致未保存的数据丢失。

后台错误日志包含动作和安全业务错误。启动请求未确认时保留保护标记。普通 start/stop 后不追加查询，实际状态由 status 核对。创建前检查本地镜像，启停前拒绝不安全停止信号及 AutoRemove。单独停止遇到 404 按已停止处理。重启过程中目标消失、停止失败或超时均中止，不换用其他实例。创建遇到 409 时只重新查询一次准确名称，确认同名实例已出现才复用。其他 409 按冲突处理。容器已退出不保证世界已保存。

kernel 退出不会自动恢复任务；新请求以 Docker 实况重新判断。旧 operation.lock、operation.json、owner、owner.lock 不再使用，即使残留也不会阻止操作。升级须重启 kernel，持久化 container_name 保留自动生成的目标名称。

启停请求不串行化，Engine 处理冲突；多步 start/stop/restart 不保证组合原子性。接受请求不代表执行成功，失败见日志。

## 快照部署与故障处理

升级前停止旧 kernel，确认没有进行中的创建或恢复任务，备份整个 runtime/gtnh 与游戏存档。SQLite 将 backups 或 backup 迁移为 snapshot，backup_history 或 restore_operations 迁移为 snapshot_restore，backup_stream 迁移为 snapshot_stream，恢复任务的 backup_id 改为 snapshot_id。新旧表同时存在时中止迁移。

配置游戏目录后，服务在维护锁内将 runtime/gtnh/backup 重命名为 snapshot，再将其中的 rollback 重命名为 directories。若有未确认的存档切换，先按旧路径核对，处理后再重启。新旧目录冲突时不得覆盖。不要混用新旧 kernel。调低 max_pre_restore 会清理超额目录快照，长期保存的存档请提前离线归档。

**让 gtnh-admin 在同一个挂载内看到游戏目录和恢复工作区。** 先停服并保留独立备份。按下表准备数据，移除后端单独的 `/gtnh` 挂载，将 `/srv/gtnh-admin/runtime` 挂到 `/app/runtime`。在 Compose 的 `environment` 中将 `GTNH_SNAPSHOT_SERVER_DIR` 改为 `/app/runtime/server`，将 `GTNH_SERVER_DRIVER_CONFIG_CONTAINER_VOLUMES` 改为 `'["/srv/gtnh-admin/runtime/server:/gtnh"]'`。游戏容器的工作目录仍为 `/gtnh`。

| 宿主机目录 | gtnh-admin 中可见路径 | 用途 |
| --- | --- | --- |
| /srv/gtnh-admin/runtime/server | /app/runtime/server | 游戏根目录，包含 World、visualprospecting、backups |
| /srv/gtnh-admin/runtime/gtnh | /app/runtime/gtnh | data.db、维护锁和 snapshot/ 工作区 |

游戏只需访问 server 子目录。后端和游戏用户均需能读写新旧存档，检查 UID、共享组和默认 ACL。恢复不会从 ZIP 继承文件属主。后端内将两处分别 bind mount 即便设备号相同也可能报 EXDEV，程序会中止并尝试回退。远程 Engine 连接本身不授予文件访问能力。

- 触发 ServerUtilities 备份要求控制 status 的 ready=true，并在 control 独占维护窗口内提交 RCON 命令。等待列表中的目标 ZIP 变为 ready 后再停服。手动创建依赖 ServerUtilities 的 `backup start <id>`。核对 ZIP 文件名为 32 位十六进制 UUID 加 `.zip`，Created 日志包含相同文件名。完成日志缺失时可通过文件校验登记。若 `delete_custom_name_backups=false`，这类 ZIP 可能不参与模组滚动清理，请核对磁盘空间和保留策略。
- restore 接受 state=stopped 或 started。服务的状态必须为终态，starting/stopping/restarting 返回 HTTP 200 和业务码 1203。任务记录 restart_after，运行时先完成备份校验和解压，再停止、切换并重新启动。整个任务持有独占维护锁。
- 切换成功后重新启动失败时，任务进入 succeeded_start_failed。存档已经切换，服务保持 stopped，使用 snapshot/list 查询恢复前的目录快照。
- 仅内核挂载 runtime。需验证 SQLite 事务、文件锁和重命名语义。网络共享盘需单独验收。备份期间避免外部脚本替换文件，恢复期间禁用其他启动入口。维护锁只能约束共用它的进程。
- GTNH 2.8.4 使用 ServerUtilities 2.2.2。核对模组配置的备份路径、额外探矿文件和 `only_snapshot_claimed_chunks=false`。仅备份认领区块时，ZIP 校验通过也不能保证世界完整。先用非生产 ZIP 检查内部确有 World/level.dat 和 visualprospecting/ 下的文件，其他目录不恢复。
- 首次验收在隔离服触发备份，等列表返回 ready。分别验证 stopped 和 started 状态下的 restore：运行态应自动停止、切换并重新启动，server status 全程显示 restoring，外部启停返回 HTTP 200 和业务码 1103。恢复后检查两个目录、实际进服和写入权限，再从目录快照恢复并核对 directories/ 内保存的进度。对独立副本验证删除和轮换，切勿用唯一备份做删除测试。
- 恢复成功后，operation_id 对应恢复前的目录快照。再次恢复时先把所选目录快照复制到 staging 后再切换，请预留一份完整存档的临时空间并核验复制后游戏用户的读写权限。每次成功及重启加载较小的保留上限时会淘汰超额快照。清理异常会记录日志，需离线核对残留目录。
- `start-*.pending` 表示某次启动未确认。先停止相关 kernel，核实控制端没有待完成的启动请求、服务确已停止且无其他写入者，再人工移走对应标记。不要仅凭一次 stopped 判断未确认请求已结束。
- preparing 或 extracting 中断后，下一次持独占锁核对时任务标记 failed。切换中断或自动回退未完成时为 `recovery_required`，禁止启动、重启和再次切换。停止 kernel，保留 data.db 及其日志文件、游戏目录和整个 snapshot/ 的副本，再离线核对 `snapshot_restore` 表中该任务的 id、snapshot_id、step。前两步依次移出 World 与 visualprospecting 至 directories/<任务 ID>，后两步从 staging/<任务 ID>（若为旧版中断，需核对旧目录布局） 移入同名目录。进程可能在重命名和记账之间退出，以实际内容为准。先把新数据另存，成对还原原存档并验证一致性。确认安全后仅将该任务的 state 更新为 failed、step 归零并记录处理原因，再重启 kernel。无法确认时保持停服，勿直接删除数据库或覆盖目录。

## 隔离验收

1. 在无目标的隔离环境调用 status 和 stop，确认均返回 stopped 且未创建容器。连续调用两次 validate，确认只创建一个未启动实例。start 后核对挂载、容器名称、RCON 和游戏连接，就绪后再次 start 应返回 200 与“服务已经启动”。
2. stop 后核对保存日志、原 ID、挂载目录和卷，再次 stop 应返回 200 与“服务已经停止”，再 start 验证原 ID 及世界数据。
3. restart 应保持容器 ID 不变，确认运行会话更新。停止失败不得继续启动。
4. 慢停止时连续三次 stop，确认不发删除请求。停止完成后再次调用应返回“服务已经停止”。健康检查及 status 可响应。
5. 模拟异常退出和 OOM，确认已退出容器可重新启动。模拟停止超时确认不继续重启。重启 kernel 后，同名已有容器仍可操作。
6. 重建 gtnh-admin 并复用 runtime，确认自动生成的名称不变；添加显式配置后应优先使用配置的容器。

本地使用真实 SDK 与模拟 Engine/回环服务验证失败、并发和响应契约。停止过程中的 404、短暂 stopping 状态与其他冲突由本地集成测试覆盖。真实 RCON、完整游戏就绪、世界保存、镜像构建和证书握手仍需用户在 Linux/NAS 的隔离服务器上验收。

### 服务阶段排查

所有 GTNH 部署均需允许读取带时间戳的 stdout，并保留服务端 INFO 日志。升级后首次监听会补读已有日志。如果本次启动的 Done 标志已经被轮换清除，运行中的服务可能保持 starting，直到下一次正常启动。不要把 ready 用作卡服检测。升级时同时重启 api 和 kernel。

### 快照事件排查

检查 snapshot_task 的目录、文件名、提交时间和状态。迁移旧版未完成任务时从升级时开始计时。旧 running 计数与待索引文件从迁移时起保留一个 create_timeout 窗口。新日志从各自日志时间计时。若停服或恢复仍受阻，请检查 snapshot_stream.starts、files 以及游戏日志和实际文件。超时不能证明游戏已停止写入，期限应大于正常备份最长耗时，尤其要考虑大存档和慢盘。没有完成日志且未发现写入迹象时，到期会解除该条日志的保护。不要在备份期间手工清空状态。收到网关失败回执后请先核对任务和文件，再决定是否重试。
