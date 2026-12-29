# 架构

src/app.py 提供 Flask 应用工厂。Python 3.13 / uv，Flask-Smorest 与 Marshmallow 生成 OpenAPI。每个模块使用 api.py、service.py、model.py、schemas.py；GTNH 使用标准库 sqlite3 管理快照和恢复任务。common 提供统一 HTTP 响应与业务事件存储，utils 提供配置、运行目录、trace 与日志。

应用工厂先加载并校验配置、创建根 runtime，再检查 health_check.enabled 和 gtnh.enabled。GTNH 生命周期控制、快照和 RCON 接口统一跟随 gtnh.enabled。关闭部分不导入、初始化或注册相关路由/hooks/OpenAPI，也不校验其业务字段。GTNH 本地工作区为 runtime/gtnh，无更深的 gtnh_control 子目录。

src/app.py 在导入 Flask 和网络库前执行 gevent monkey patch，使用 gevent.pywsgi.WSGIServer。生产与镜像共用 deploy/run_kernel.sh。每个监听器最多处理 64 个并发连接。业务函数保留同步写法，网络等待让出 greenlet。deploy/run_werkzeug.py 仅用于开发。

## HTTP 与追踪

JSON envelope 只有 code、message、data，业务码常量位于 common/http/api_response.py；HTTP 状态单独使用 HTTPStatus。Controller 映射业务异常，意外异常由 Flask 统一处理，不暴露堆栈或敏感上游消息。ok/fail 返回 Response，因此 Schema 负责文档，运行时输出须由测试核对。

X-Trace-ID 只出现在请求/响应头和请求日志中，合法上游值原样透传，缺省或无效时生成新值。它不是身份或幂等凭据。RCON 协议不支持 HTTP 头，不发送 X-Trace-ID；后台启停日志仅记录简洁动作结果与安全业务错误，当前不自动继承请求日志上下文。

接口为动作式路径，读 GET、写 POST。全部业务路径位于 /api/v1，健康检查为 /api/v1/health；Swagger UI 为 /docs，OpenAPI 为 /api/v1/openapi.json，app.docs.enabled 同时控制两者。独立文档地址复用同一个 Flask 应用，额外启动 gevent 监听器。按本地监听标记区分文档与业务请求，忽略客户端 Host 头。HTTP 当前公开，后续统一增加鉴权。

## GTNH RCON

api/rcon_api.py 调用 service/rcon_service.py，配置位于 gtnh.rcon。mctools 1.4.1 每请求建立并关闭连接，不共享连接、不重试。路径为 /api/v1/rcon：GET info/list/whitelist/whitelist/list；POST whitelist/add、whitelist/remove，白名单写操作通过 player_name 查询参数传名。POST /api/v1/snapshot/create 始终发送 ServerUtilities 的 backup start <随机 ID>，识别手动提交和已有快照两种回复。RCON 用于手动创建快照和游戏指令，启用 gtnh.enabled 时密码必须配置。

info 只连接、认证并关闭，仅返回 healthy、elapsed_ms（不暴露 host/port）；elapsed_ms 是连接、认证及关闭总耗时，不是 ICMP ping 或游戏 tick 延迟。认证和网络失败沿用各自业务错误，不伪装成功。

名单解析保留原版新旧英文格式、颜色码、逗号及 and 分隔支持；未知格式、人数不符或非法/重复名字拒绝。名字允许 1–16 位英文字母、数字、下划线，兼容历史短名字。白名单列表不代表是否开启白名单限制。写参数在 HTTP 与 Service 层都校验，不能传目标、凭据或任意命令。

增删白名单在同一连接和总超时内先查 whitelist list，按不区分大小写的完整玩家名判断。已满足目标时不写入，返回 changed=false 和空字符串 response，不回传预查名单。预查失败不写入。预查与写入并非原子操作，changed=true 表示预查时需要修改且写命令明确回复成功。若写入时收到 Player is already whitelisted（添加）、目标名匹配的 Could not remove ... from the whitelist 或 Player is not whitelisted（移除），返回 changed=false。保留写命令原始回复。权限错误、目标不匹配和未知结果不报成功。

gtnh.rcon.timeout 限制整次连接、认证、命令操作；socket 超时使用同值。读取超时为 1004/200，写命令发出后的超时、断线或未知回复为 1007/200，须查名单或快照列表后再决定，不自动重试。所有响应 no-store；GET/HEAD 访问写路径返回 405，无副作用。

## GTNH 生命周期

src 下平铺 api、core、service，包含生命周期控制（control_api.py/control_service.py）、资源文件快照恢复（snapshot_api.py/snapshot_service.py）和 RCON（rcon_api.py/rcon_service.py）；GTNHControl 提供 start、stop、restart、status、info、validate、cleanup。validate 是抽象方法，各驱动自行检查并按需准备资源，不启动服务。DockerGTNHControl 的 start/stop/restart 分别编排自己的预检查、后台任务和返回值，API 通过 Signal 交给 Kernel；连接、镜像校验、底层启停和错误处理共用。内核构造控制器时显式传入 engine_timeout 和 control_timeout，查询使用前者，后台启停使用后者；_client 接收明确的 timeout，不再根据 write 选择。每个后台任务使用独立 SDK 会话和一次总超时，restart 的停止与启动在同一个任务内完成。Docker 启动配置通过受限字段白名单校验；cpus/restart 转为 SDK 参数，其他常用字段按配置传递。

DockerGTNHControl 在创建阶段覆盖镜像入口和命令，组装 Java 参数和可选的代理程序前缀（默认使用 proxychains4，也可指定文件名或容器内绝对路径），使用参数数组，不拼接 shell 脚本。Java 模块参数由整合包的 java9args.txt 提供。

容器按准确名称识别。有效配置 container_name 优先，否则读取 runtime/gtnh/container_name；首次生成 UUID 名称，在 container_name.lock 内通过临时文件、fsync、原子替换持久化，保证多个进程 共用同一名称。名称锁只用于首次生成，已有文件直接读取；无效文件不自动重置。配置名称不覆盖备用名称文件，取消配置后可复用原生成名称。

POST start/stop/restart 同步查 Docker 实况，通过本次启动后的日志判断运行阶段。对外 state 使用 starting、started、stopping、stopped、restarting、unavailable，不暴露 Docker 原始状态。start 对运行且 ready 的服务返回“服务已经启动”，对处于 starting 阶段返回“服务正在启动”，对已停止服务提交启动任务。stop 对已停止服务返回“服务已经停止”，对运行服务提交停止任务。restart 依次停止并启动同一实例。需要执行的请求派发独立 gevent greenlet，返回 202、accepted=true、in_progress=true 和阶段文案。各启停请求不去重，启动、停止和重启遵循维护锁。

validate 按准确名称检查容器，缺失时使用本地镜像创建，创建受共享维护锁和 engine.timeout 限制。start 和 restart 自动调用 validate。status 和 stop 在容器缺失时返回 stopped，不创建资源。已有容器沿用原配置，普通重启不会应用新的镜像、环境变量、端口或挂载。 多进程 不串行化启停。后台重新核对名称和状态后固定 ID，restart 的两步不保证原子性。info 和存档维护内的状态检查始终只读。

POST cleanup 同步清理已停止服务的资源，HTTP 200 的 data.removed 表示本次是否实际删除。Docker 驱动只删除名称匹配且处于 created 或 exited 的容器。容器不存在时返回 removed=false，不执行创建。服务未停止、维护锁冲突或启动结果未确认时返回 HTTP 200 和业务码 1103。清理全程持有独占维护锁，使用 engine.timeout 限制同步调用。检查名称后按固定 ID 删除，不强制停止，不删除卷。

stop 对 running/restarting 不传 timeout，遵循容器 StopTimeout 或 Engine 默认宽限期，到期可由 Engine 发送 SIGKILL。启动和停止前检查 AutoRemove 及停止信号。created/exited 可直接启动，退出码和 OOM 不阻止复用。单独停止遇到 404 按已停止处理。重启过程中目标消失、停止失败或超时均中止，不换用其他实例。创建遇到 409 时只重新查询一次准确名称，确认同名实例已出现才复用。其他 409 按冲突处理。失败仅记录安全日志，不自动重试。

不维护 operation.lock、operation.json、owner 或 owner.lock；旧文件不读取、不修改。后台不再对 start/stop 追加 inspect 或 reload，也不生成结果状态快照；只记录命令执行结果，服务状态由用户调用 status 查询。任务结果仅存于当前 greenlet，进程退出不恢复执行；后续请求重新读实况，不受历史任务影响。内核重启时使用相同配置与 runtime，以复用持久化容器名。

GET status 仅读取状态，data 含 state/running/ready/checked_at（不暴露 container_id）。存在活跃存档任务时优先从共享维护状态返回 restoring，不执行应用探测。其他情况下 Docker 负责进程实况，running 时通过 service_phase 判断本次启动进度。停止中的容器返回 stopping，已停止返回 stopped，不支持状态返回 unavailable。后台 409 不缓存、不回写已发出的 HTTP 响应。GET info 仅返回 healthy 与 elapsed_ms，异常说明放顶层 message，不输出底层驱动、URL、宿主机、环境、凭据或证书内容。

## 快照与恢复

SQLite 的 `snapshot` 表存储 ZIP、目录快照索引与展示元数据，`snapshot_restore` 表保留恢复状态、目录校验及中断保护信息。启动时以 BEGIN IMMEDIATE 串行迁移旧表并补齐字段。即使未配置游戏目录，已有数据库仍需迁移，供启停控制检查存档状态。

Kernel 持有服务驱动、快照服务和监听上下文。手动创建使用唯一 UUID，按游戏目录和完整文件名在 snapshot_task 持久化任务、提交时间和元数据。发送前预留，明确拒绝时撤销，结果未知时保留。只有 creating 占用手动配额。自动任务的开始和完成日志仍用于保护停服、删除与恢复，不占手动配额。

文件服务独立扫描 backups/，无需连接游戏。列表、元数据更新与删除通过 snapshot-index.lock 串行更新索引，文件身份由设备、文件编号、时间和大小确定。文件变化或重新出现时发新 UUID。display_name、description 与 JSON 数组 tags 绑定快照 UUID；扫描使用保留元数据的 UPSERT，文件身份变化时清空旧展示元数据。每次 SQLite 事务使用独立连接，扫描和解压交给 gevent 线程池，事务不跨网络调用或解压。

模组直接写入 ZIP，首次扫描及文件变化时检查中央目录、内部路径和所需文件，检查前后比较元数据。无法读取的包在修改后 30 秒内标记 pending，超过后为 invalid。恢复时重新验证文件身份，逐项解压选中的两个目录并校验 CRC。只接受普通文件和目录，拒绝链接、路径穿越、加密、重复目标和危险文件名。解压总量上限 256 GiB，并预留 64 MiB 空间。

启动、停止和重启在派发前获取 maintenance.lock 共享锁，任务结束后释放。删除快照、修改快照元数据和白名单增删也需共享锁。白名单写入从预查到命令完成全程持锁。restore 在 stopped 或 started 终态下独占该锁，记录 restart_after 后后台执行。服务运行时先解压和校验，再通过 control 的直接维护方法停止到 stopped、切换、重新启动并等待 started。恢复流程订阅 gtnh.server.started、gtnh.server.stopped 和 gtnh.server.crashed。事务成功提交后，同一事务内的唤醒通知合并一次。内核通过 server.observe 核对容器 ID 和 StartedAt。任务登记、首次观测、历史就绪日志补读、容器状态变化或观测失败后的重试也会触发核对。每 5 秒采集 Docker 状态以发现进程退出，容器状态不变且没有通知时跳过恢复任务查询。恢复任务等待通知，不独立轮询 Docker。等待超时后记录 succeeded_start_timeout 并释放维护锁，保留启动标识。同一次启动迟到的就绪确认会将状态更新为 succeeded，触发 gtnh.snapshot.restored（late_start=1）。超时通知沿用 gtnh.snapshot.restore_failed，通过 state 区分。生命周期接口无法插入该窗口。手动快照触发也在独占窗口内完成就绪检查与命令提交。ZIP 解压至运行目录后，先移出两份旧目录，再移入两份新目录。每步记录进度，失败反序还原。恢复目录快照将指定操作前的存档复制到 staging，当前进度成为新的目录快照。切换成功后重新启动失败记录 succeeded_start_failed，世界不回退。成功状态和超额点过期标记在 SQLite 中记录，再校验并清理过期目录。数据库记录和目录重命名无法组成单个事务，进程异常退出后的处理见[部署说明](deployment.md#快照部署与故障处理)。

## 配置与日志

utils/config.py 安全加载固定位置 config.yaml，环境变量优先，停用模块跳过业务校验；具体规则见 [配置说明](configuration.md)。运行目录不依赖 cwd；镜像默认以 root（UID 0）运行，应用启动时创建 /app/runtime。使用绑定挂载时须预先创建可写的宿主机目录。

日志默认控制台，LOG_DIR 非空才写文件，使用 concurrent-log-handler 支持多进程轮转。Flask logger 共用业务日志器，请求 trace 不串用；不配置第三方/root logger，不记录凭据或原始敏感异常。详见 [日志说明](logging.md)。

## 内核与事件

HTTP 控制器校验参数后构造 Signal，直接提交给当前进程的 Kernel。信号循环、日志监听、定时调度和 HTTP 服务各自运行在 greenlet 中。任一关键任务意外退出时进程终止，Compose 按重启策略恢复。

Kernel 将 API 操作、stdout、补读结束和定时检查送入 gevent 队列。内核循环只做准入和窗口切换。空闲时允许进入快照提交或恢复窗口。提交返回或异常即释放提交窗口，恢复窗口保持到后台任务退出。网络与文件操作由发起请求的 greenlet、后台任务和线程池执行。维护锁、文件身份校验和恢复日志继续保护跨进程冲突与崩溃恢复。

内核复用 server.observe 的 Docker 观测，用容器 ID 和 StartedAt 识别运行实例。首次观测及实例变化通过内部 container.instance 通知日志监听器，不计入对外业务事件。停止或删除时结束旧连接并补读，等待下一次启动。重启或替换容器时即使旧连接没有返回 EOF，也会终止旧读取，等待已开始的事件处理完成，按游标补读后再持续跟随。连续 300 秒没有日志行时也重连补读，防止连接静默失效。Docker 观测失败时保留已有连接。

StdoutListener 跟随 GTNH 输出，stdout_cursor 记录时间戳及同时间戳内的行号。敏感操作在内核内直接补读。生命周期处理器按位置去重，在同一事务内更新 service_phase 和阶段事件。读取时忽略 Docker StartedAt 之前的标志。snapshot_stream 保存游标、按线程及日志时间记录的 starts 和按文件名记录时间的 files。开始日志没有 UUID，不消耗手动名额。Created 匹配同线程最早的开始记录，也兼容 Server thread 到 ServerUtilities backup 的交接。未匹配的开始日志和缺失文件分别从各自日志时间起按 create_timeout 过期，tick 和补读结束都会检查。过期前重新扫描，仍为 pending 的 ZIP 保留到后续检查。手动任务只按 UUID 文件名完成或按提交时间超时，迟到的有效文件沿用原 ID。升级迁移历史命名记录，已无对应任务的旧 waiting 计数不再占用手动名额。

Created、定时检查和列表扫描都可触发 ZIP 校验。优先登记有效文件，超时失败的任务允许迟到的同名 UUID 文件完成。手动任务与索引变更共用事务。快照任务启动时核对一次，空闲时跳过定时查库。提交和备份日志重新激活检查，创建中任务每 5 秒检查，事件每小时清理一次，保留 7 天。SQLite 业务表是恢复依据，启动不重放事件。历史扫描和直接复制文件只登记索引。手动任务在索引事务内发布完成事件，实时 Created 在待索引文件确认事务内按快照 ID 去重。首次补读按内核启动时间区分历史日志。

### 通知与游标

GET /api/v1/events 通过本地内核读取事件。每个数据库有独立 stream_id，SQLite 事务内读取当前序号和事件页。恢复终态由 snapshot_restore 的更新触发器同步写入。自动快照缺少实时完成日志时仅登记，不推送。手动快照超时后允许同一 ID 再次发布完成事件，payload.late 为 true。

新提交的启停、重启请求返回 operation_id。server_request 保存所等待的阶段和提交时间，同一阶段可确认多个请求。启动完成依赖 Done 日志，停服依赖定期观测 Engine 的 FinishedAt。短于采样间隔的退出可能漏报。非零退出或 OOM 且没有对应停服请求时报告 crashed。操作执行失败或 30 分钟仍无对应阶段时报告 unconfirmed。该机制只确认观测到的状态，无法区分同时执行的外部控制操作。
