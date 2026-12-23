# 架构

src/app.py 提供 Flask 应用工厂。Python 3.13 / uv，Flask-Smorest 与 Marshmallow 生成 OpenAPI。每个模块使用 api.py、service.py、model.py、schemas.py；GTNH 使用标准库 sqlite3 管理快照和恢复任务。common 提供统一 HTTP 响应与缓存占位，utils 提供配置、运行目录、trace 与日志。

应用工厂先加载并校验配置、创建根 runtime，再检查 health_check.enabled 和 gtnh.enabled。GTNH 生命周期控制、快照和 RCON 接口统一跟随 gtnh.enabled。关闭部分不导入、初始化或注册相关路由/hooks/OpenAPI，也不校验其业务字段。GTNH 本地工作区为 runtime/gtnh，无更深的 gtnh_control 子目录。

本地入口先 gevent monkey patch 再导入 Flask 与网络库，使用 gevent.pywsgi.WSGIServer。另有 deploy/run_werkzeug.py 开发入口，同样先 patch，再以 threaded=True 运行 Werkzeug，关闭自动重载与调试器。生产与镜像共用 deploy/run_gunicorn.sh 和 deploy/gunicorn.conf.py，使用 Gunicorn gevent worker（2 个 worker、每个 64 个连接、preload_app=False）。业务函数保留同步写法，网络等待让出 greenlet；不混用 asyncio。

## HTTP 与追踪

JSON envelope 只有 code、message、data，业务码常量位于 common/http/api_response.py；HTTP 状态单独使用 HTTPStatus。Controller 映射业务异常，意外异常由 Flask 统一处理，不暴露堆栈或敏感上游消息。ok/fail 返回 Response，因此 Schema 负责文档，运行时输出须由测试核对。

X-Trace-ID 只出现在请求/响应头和请求日志中，合法上游值原样透传，缺省或无效时生成新值。它不是身份或幂等凭据。RCON 协议不支持 HTTP 头，不发送 X-Trace-ID；后台启停日志仅记录简洁动作结果与安全业务错误，当前不自动继承请求日志上下文。

接口为动作式路径，读 GET、写 POST。全部业务路径位于 /api/v1，健康检查为 /api/v1/health；Swagger UI 为 /docs，OpenAPI 为 /api/v1/openapi.json，app.docs.enabled 同时控制两者。独立文档地址复用同一个 Flask 应用，本地入口额外启动 gevent 监听器，Gunicorn 使用多地址绑定。按本地监听标记或套接字区分文档与业务请求，忽略客户端 Host 头。HTTP 当前公开，后续统一增加鉴权。

## GTNH RCON

gtnh_admin/api/rcon_api.py 调用 gtnh_admin/service/rcon_service.py，配置位于 gtnh.rcon。mctools 1.4.1 每请求建立并关闭连接，不共享连接、不重试。路径为 /api/v1/gtnh/rcon：GET info/list/whitelist/whitelist/list；POST whitelist/add、whitelist/remove，白名单写操作通过 player_name 查询参数传名。POST /api/v1/gtnh/snapshot/create 始终发送 ServerUtilities 的 backup start <随机 ID>，识别手动提交和已有快照两种回复。RCON 用于手动创建快照和游戏指令，启用 gtnh.enabled 时密码必须配置。

info 只连接、认证并关闭，仅返回 healthy、elapsed_ms（不暴露 host/port）；elapsed_ms 是连接、认证及关闭总耗时，不是 ICMP ping 或游戏 tick 延迟。认证和网络失败沿用各自业务错误，不伪装成功。

名单解析保留原版新旧英文格式、颜色码、逗号及 and 分隔支持；未知格式、人数不符或非法/重复名字拒绝。名字允许 1–16 位英文字母、数字、下划线，兼容历史短名字。白名单列表不代表是否开启白名单限制。写参数在 HTTP 与 Service 层都校验，不能传目标、凭据或任意命令。

增删白名单在同一连接和总超时内先查 whitelist list，按不区分大小写的完整玩家名判断。已满足目标时不写入，返回 changed=false 和空字符串 response，不回传预查名单。预查失败不写入。预查与写入并非原子操作，changed=true 表示预查时需要修改且写命令明确回复成功。若写入时收到 Player is already whitelisted（添加）、目标名匹配的 Could not remove ... from the whitelist 或 Player is not whitelisted（移除），返回 changed=false。保留写命令原始回复。权限错误、目标不匹配和未知结果不报成功。

gtnh.rcon.timeout 限制整次连接、认证、命令操作；socket 超时使用同值。读取超时为 1004/504，写命令发出后的超时、断线或未知回复为 1007/502，须查名单或快照列表后再决定，不自动重试。所有响应 no-store；GET/HEAD 访问写路径返回 405，无副作用。

## GTNH 生命周期

gtnh_admin 将 api 与 service 拆为同名子包，包含生命周期控制（control_api.py/control_service.py）、资源文件快照恢复（snapshot_api.py/snapshot_service.py）和 RCON（rcon_api.py/rcon_service.py）；GTNHControl 提供 start、stop、restart、status、info、validate、cleanup。validate 是抽象方法，各驱动自行检查并按需准备资源，不启动服务。DockerGTNHControl 的 start/stop/restart 分别编排自己的预检查、后台任务和返回值，API 直接调用对应方法；连接、镜像校验、底层启停和错误处理共用。应用工厂构造控制器时显式传入 engine_timeout 和 control_timeout，查询使用前者，后台启停使用后者；_client 接收明确的 timeout，不再根据 write 选择。每个后台任务使用独立 SDK 会话和一次总超时，restart 的停止与启动在同一个任务内完成。Docker 启动配置通过受限字段白名单校验；cpus/restart 转为 SDK 参数，其他常用字段按配置传递。

DockerGTNHControl 在创建阶段覆盖镜像入口和命令，组装 Java 参数和可选的代理程序前缀（默认使用 proxychains4，也可指定文件名或容器内绝对路径），使用参数数组，不拼接 shell 脚本。Java 模块参数由整合包的 java9args.txt 提供。

容器按准确名称识别。有效配置 container_name 优先，否则读取 runtime/gtnh/container_name；首次生成 UUID 名称，在 container_name.lock 内通过临时文件、fsync、原子替换持久化，保证多个 worker 共用同一名称。名称锁只用于首次生成，已有文件直接读取；无效文件不自动重置。配置名称不覆盖备用名称文件，取消配置后可复用原生成名称。

POST start/stop/restart 同步查 Docker 实况，通过本次启动后的日志判断运行阶段。对外 state 使用 starting、started、stopping、stopped、restarting、unavailable，不暴露 Docker 原始状态。start 对运行且 ready 的服务返回“服务已经启动”，对处于 starting 阶段返回“服务正在启动”，对已停止服务提交启动任务。stop 对已停止服务返回“服务已经停止”，对运行服务提交停止任务。restart 依次停止并启动同一实例。需要执行的请求派发独立 gevent greenlet，返回 202、accepted=true、in_progress=true 和阶段文案。各启停请求不去重，启动、停止和重启遵循维护锁。

validate 按准确名称检查容器，缺失时使用本地镜像创建，创建受共享维护锁和 engine.timeout 限制。start 和 restart 自动调用 validate。status 和 stop 在容器缺失时返回 stopped，不创建资源。已有容器沿用原配置，普通重启不会应用新的镜像、环境变量、端口或挂载。 多 worker 不串行化启停。后台重新核对名称和状态后固定 ID，restart 的两步不保证原子性。info 和存档维护内的状态检查始终只读。

POST cleanup 同步清理已停止服务的资源，HTTP 200 的 data.removed 表示本次是否实际删除。Docker 驱动只删除名称匹配且处于 created 或 exited 的容器。容器不存在时返回 removed=false，不执行创建。服务未停止、维护锁冲突或启动结果未确认时返回 409。清理全程持有独占维护锁，使用 engine.timeout 限制同步调用。检查名称后按固定 ID 删除，不强制停止，不删除卷。

stop 对 running/restarting 不传 timeout，遵循容器 StopTimeout 或 Engine 默认宽限期，到期可由 Engine 发送 SIGKILL。启动和停止前检查 AutoRemove 及停止信号。created/exited 可直接启动，退出码和 OOM 不阻止复用。单独停止遇到 404 按已停止处理。重启过程中目标消失、停止失败或超时均中止，不换用其他实例。创建遇到 409 时只重新查询一次准确名称，确认同名实例已出现才复用。其他 409 按冲突处理。失败仅记录安全日志，不自动重试。

不维护 operation.lock、operation.json、owner 或 owner.lock；旧文件不读取、不修改。后台不再对 start/stop 追加 inspect 或 reload，也不生成结果状态快照；只记录命令执行结果，服务状态由用户调用 status 查询。任务结果仅存于当前 greenlet，进程退出不恢复执行；后续请求重新读实况，不受历史任务影响。所有 worker 使用相同配置与 runtime，以复用持久化容器名。

GET status 仅读取状态，data 含 state/running/ready/checked_at（不暴露 container_id）。存在活跃存档任务时优先从共享维护状态返回 restoring，不执行应用探测。其他情况下 Docker 负责进程实况，running 时通过 service_phase 判断本次启动进度。停止中的容器返回 stopping，已停止返回 stopped，不支持状态返回 unavailable。后台 409 不缓存、不回写已发出的 HTTP 响应。GET info 仅返回 healthy 与 elapsed_ms，异常说明放顶层 message，不输出底层驱动、URL、宿主机、环境、凭据或证书内容。

## 快照与恢复

SQLite 的 `snapshot` 表存储 ZIP、目录快照索引与展示元数据，`snapshot_restore` 表保留恢复状态、目录校验及中断保护信息。启动时以 BEGIN IMMEDIATE 串行迁移旧表并补齐字段。即使未配置游戏目录，已有数据库仍需迁移，供启停控制检查存档状态。

应用工厂把 GTNHControl 实例注入 GTNHSnapshotService。快照依赖 control 与 RCON，control 使用标准输出事件判断生命周期阶段。手动快照在 control 独占维护窗口内确认 ready 后发送 RCON 命令。所有手动创建请求先在同一事务中预留名额并将游戏目录、预期 ZIP 文件名、显示名称、描述和标签写入 snapshot_pending_name。仅将随机 UUID 的 32 位十六进制表示传给模组，未指定名称时用该 ID 作为默认显示名称。明确拒绝时撤销预留和名称，写入结果不明时保留。扫描先从 snapshot_stream.files 确认待命名文件已有 Created 日志，再在 ZIP 就绪的事务内按目录和完整文件名匹配并写入元数据、删除暂存记录，允许乱序完成和重启补登记，不按完成顺序推断。

文件服务独立扫描 backups/，无需连接游戏。列表、元数据更新与删除通过 snapshot-index.lock 串行更新索引，文件身份由设备、文件编号、时间和大小确定。文件变化或重新出现时发新 UUID。display_name、description 与 JSON 数组 tags 绑定快照 UUID；扫描使用保留元数据的 UPSERT，文件身份变化时清空旧展示元数据。每次 SQLite 事务使用独立连接，扫描和解压交给 gevent 线程池，事务不跨网络调用或解压。

模组直接写入 ZIP，首次扫描及文件变化时检查中央目录、内部路径和所需文件，检查前后比较元数据。无法读取的包在修改后 30 秒内标记 pending，超过后为 invalid。恢复时重新验证文件身份，逐项解压选中的两个目录并校验 CRC。只接受普通文件和目录，拒绝链接、路径穿越、加密、重复目标和危险文件名。解压总量上限 256 GiB，并预留 64 MiB 空间。

启动、停止和重启在派发前获取 maintenance.lock 共享锁，任务结束后释放。删除快照、修改快照元数据和白名单增删也需共享锁。白名单写入从预查到命令完成全程持锁。restore 在 stopped 或 started 终态下独占该锁，记录 restart_after 后后台执行。服务运行时先解压和校验，再通过 control 的直接维护方法停止到 stopped、切换、重新启动并等待 started。生命周期接口无法插入该窗口。手动快照触发也在独占窗口内完成就绪检查与命令提交。ZIP 解压至运行目录后，先移出两份旧目录，再移入两份新目录。每步记录进度，失败反序还原。恢复目录快照将指定操作前的存档复制到 staging，当前进度成为新的目录快照。切换成功后重新启动失败记录 succeeded_start_failed，世界不回退。成功状态和超额点过期标记在 SQLite 中记录，再校验并清理过期目录。数据库记录和目录重命名无法组成单个事务，进程异常退出后的处理见[部署说明](deployment.md#快照部署与故障处理)。

## 配置与日志

utils/config.py 安全加载固定位置 config.yaml，环境变量优先，停用模块跳过业务校验；具体规则见 [配置说明](configuration.md)。运行目录不依赖 cwd；镜像默认以 root（UID 0）运行，应用启动时创建 /app/runtime。使用绑定挂载时须预先创建可写的宿主机目录。

日志默认控制台，LOG_DIR 非空才写文件，使用 concurrent-log-handler 支持多进程轮转。Flask logger 共用业务日志器，请求 trace 不串用；不配置第三方/root logger，不记录凭据或原始敏感异常。详见 [日志说明](logging.md)。

## 标准输出与事件

每个 worker 创建一个同步 EventBus 和一个 StdoutListener。gevent greenlet 通过 listener.lock 选主，持锁者调用 GTNHControl.iter_stdout(since, follow=True) 跟随 Docker stdout。长连接等待网络时让出执行权。没有独立监听进程或线程。没有容器、进程退出或连接中断时退避重连，备用 worker 在主监听器退出后接管。

事件在进程内分发。跨进程共享的是 SQLite 状态。stdout_cursor 保存时间戳和同一时间戳内的行序号，正常跟随时有新输出才会约每 30 秒记录一次，流结束或有限补读完成时再记录。日志重放可能重复投递，订阅者按位置去重。普通输出不逐行写库。

- LifecycleHandler 识别服务端 INFO 日志，发布 service.starting、service.started 和 service.stopping。service_phase 保存最近阶段。读取时忽略 Docker StartedAt 之前的标志。Done 表示本次启动完成，Stopping server 后存档可能仍在写入，必须等进程退出才能执行离线切换。
- 配置快照目录时，SnapshotHandler 识别 Server Utilities 的 Suspended world saving 和 Created，分别发布 snapshot.started 和 snapshot.created。events.lock 串行化占用与事件去重。每条完成日志只抵消一个开始事件。文件延迟落盘时单独重试索引，进入 ready 后释放占用。

手动创建快照先尝试独占 snapshot-submit.lock，再进入 maintenance.lock 独占窗口。前者被占用时直接返回快照冲突，后者被其他操作占用时保留维护提示。提交结束即释放两把锁，后续任务占用由 snapshot_stream 跟踪到文件 ready。

状态查询只读引擎和共享阶段。涉及快照冲突的写操作在提交前等待监听器在独立 greenlet 内有限补读，replay.lock 跨 worker 串行化补读。长连接不会持有 events.lock 等待下一行。外部调度仍可能在检查后发起新任务。
