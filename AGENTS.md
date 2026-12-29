# Agent 项目指引

## 范围与技术栈

- gtnh-admin 是独立 HTTP 后端，采用 Python 3.13、uv、Flask、Flask-Smorest、Marshmallow，使用 Gunicorn/gevent 的 greenlet 协作处理阻塞网络 I/O，不引入 asyncio。
- 新功能按需增加到 `src/` 下的独立模块。MCP 和 AstrBot 协议适配属于其他项目。
- 已实现健康检查、共享响应工具及 GTNH 模块内的 RCON 连接检测、在线玩家查询、白名单查询和增删；GTNH 已支持 Docker 生命周期控制、快照管理和存档恢复。手动 /save 和性能监控尚未实现。
- 不引入未使用的数据库、Redis 依赖或业务抽象。架构、命令、配置改变时同步更新 README、本文及相关文档。

## 模块与 MVC

- 每个业务模块有独立目录，包含 `api.py`、`service.py`、`model.py`、`schemas.py`。规模增大时可将各层拆成同名包。
- 每个业务模块使用 `<对应配置节>.enabled`，缺省为 `true`；当前为 `gtnh.enabled`、`health_check.enabled`。GTNH 内的 RCON 接口随 `gtnh.enabled` 注册，不设置独立 enabled。必须先判断开关，再导入和初始化模块、注册路由/hooks/OpenAPI，不在应用顶层预先导入停用模块。
- 停用模块只保留 `{"enabled": false}` 配置，跳过业务字段与业务环境变量校验，包括无效值和未知业务字段；仍校验 YAML 语法、全局 app、根未知字段、模块映射结构及 enabled 本身。先覆盖环境变量再校验 enabled，合法环境值可替换文件中的错误开关值。
- YAML 开关须为布尔值；对应环境变量只接受大小写不敏感的 `true`/`false`，拒绝空值、额外空白和 `1`/`0`。GTNH 与健康检查都关闭也能启动；`common`、`utils` 不设开关，`app.docs.enabled` 保持独立。
- `api` 是 Controller 层：使用 Flask-Smorest 的 Blueprint 声明端点，调用 Service，集中捕获该次调用实际可能抛出的业务异常，并按异常类型映射到统一响应和合适的 HTTP 状态码。不要吞掉未知异常或返回内部堆栈。
- `service` 是 Service 层：实现业务逻辑，定义及抛出业务异常；不要依赖 Flask 请求、响应对象。
- `model` 是 Model 层：声明数据库实体类。没有持久化需求时保持为空，不为分层而添加数据库依赖。
- `schemas.py` 使用 Marshmallow 的 `Schema`、`fields`、`validate` 等声明输入和输出，按接口契约选择 `INCLUDE` 等未知字段策略；不要对所有请求默认放行未知字段。
- 用 `bp.arguments` 校验请求，用 `bp.response` 声明返回格式和 OpenAPI 文档。例如：

```python
@bp.route("/tool/result", methods=["POST"])
@bp.arguments(ToolResultSchema)
@bp.response(200, ChatReplyResponseSchema, description="提交工具执行结果")
def submit_tool_result(arguments): ...
```

- 公共响应位于 `common/http/schemas.py` 和 `common/http/api_response.py`，正文统一包含 `code`、`message`、`data`，不包含 `trace_id`。具体响应可继承 `ApiResponseSchema` 细化 `data`。
- 通用业务响应码集中定义为 `api_response.py` 中的 `CODE_*` 常量，调用时复用常量；新增模块业务码也应使用具名常量。HTTP 状态使用标准库 `HTTPStatus`，已处理的业务异常使用 HTTP 200 和非零业务码。请求校验、路由、网关和未处理异常保留 HTTP 4xx/5xx。
- 追踪标识统一使用 `X-Trace-ID` 请求/响应头：合法上游值原样复用，缺失或无效时生成 UUID。仅接受 1 至 128 个 ASCII 字符，首字符为字母或数字，其余可含字母、数字、点、下划线、连字符；每请求单独缓存，不可用于鉴权或幂等。新增下游客户端须显式传递 `get_trace_id()`，OpenAPI 同步说明请求头和响应头。
- 返回 Flask Response 时，Flask-Smorest 不再执行 Schema 序列化；确保运行时输出与声明相符。
- 业务日志统一使用 `from utils.log import log`，默认控制台输出，`LOG_DIR` 非空才启用文件；应用工厂初始化日志，Flask 异常日志共享 trace ID。不重复捕获并记录同一未处理异常，不记录密钥或敏感请求体。日志配置改变时同步更新 `docs/configuration.md`、`docs/logging.md` 和 `.env.example`。
- 应用配置由 `utils/config.py` 按环境变量 > 根目录 `config.yaml` 合并后校验，变量名使用大写下划线（`APP_*`、`GTNH_*`、`GTNH_RCON_*`、`HEALTH_CHECK_*`）。文件路径不能依赖当前工作目录。真实 `config.yaml` 由 Git 忽略；仓库维护带注释的 `config.example.yaml`，Docker 只复制示例为容器默认配置。Flask、本地启动、Gunicorn 和健康探针共用配置。新增字段同步覆盖规则、校验、文档和测试，测试不得依赖开发机真实配置。
- 通用事件存储归 `common/events.py`，工具归 `utils`。
- 脚本、部署资源、文档分别归根目录 `scripts/`、`deploy/`、`docs/`；Dockerfile 和 `compose.example.yml` 位于项目根目录。部署时将模板复制为 Git 忽略的 `compose.yml`，测试直接读取模板。Gunicorn 配置和两种启动脚本位于 `deploy/`。

## 内核

- src 下平铺 api、core、service，HTTP 前缀为 /api/v1。Compose 的 backend 设置 APP_WORKER_HOST=worker，只转发已注册的 GTNH 路由并传递追踪头。只有 worker 挂载 runtime、游戏目录和 Docker 套接字并校验 RCON 密码。sh deploy/run_worker.sh 启动单实例 gevent 内核。开发时不设置 APP_WORKER_HOST 可内嵌内核。

## 开发与验证

- 使用 Windows 本地 uv，不使用 WSL。
- 安装：`uv sync --locked --group dev`。
- 本地启动：`uv run python src/app.py`，在导入 Flask 与网络依赖前执行 gevent monkey patch，然后运行 `gevent.pywsgi.WSGIServer`。另提供 `uv run python deploy/run_werkzeug.py` 用于 Werkzeug 开发服务，同样先 patch 再导入，关闭调试器与自动重载。
- macOS/Linux 先 `uv sync --locked`，再 `sh deploy/run_gunicorn.sh`；镜像复用该入口及 `deploy/gunicorn.conf.py`，`worker_class="gevent"`、网关 `workers=2`、内嵌内核 `workers=1`、`worker_connections=64`、`preload_app=False`；由 worker 在加载应用前 patch，不使用 `--preload` 或覆盖为 sync worker。
- 验证：`uv run pytest`、`uv run ruff check .`、`uv run ruff format --check .`。
- 针对行为变化添加必要验证；破坏性操作必须有失败和集成测试。
- gevent 并发测试在 Windows 本地隔离子进程中执行，使用回环假 RCON 与真实 gevent HTTP 请求，避免 monkey patch 污染 pytest 主进程；Linux Gunicorn、Docker 和真实 GTNH 仍由用户验收。
- 容器使用 Docker Hub 官方 Python 基础镜像，通过 pip 安装固定版本 uv，不引用 GHCR 镜像。
- Linux/NAS 代理通过预定义 build args 传入，不写入 Dockerfile 的 ENV。
- 根目录 `compose.yml` 默认发布到 `0.0.0.0:8000`，挂载 `./runtime` 到 `/app/runtime`、游戏根目录到 `/gtnh` 及宿主机 Docker 套接字。配置文件挂载与 `group_add` 默认注释。`GTNH_SNAPSHOT_SERVER_DIR=/gtnh`，worker 与游戏容器须共用同一游戏目录。恢复前须按部署文档将游戏目录与工作区放在同一挂载内。HTTP 无鉴权，部署时须限制访问，不使用本地 Engine 时移除套接字挂载。
- 本地不调用 Docker（包括 config）。镜像构建和 Linux/NAS/GTNH 验收由用户在部署环境完成；准确记录未验证内容。
- `health_check.enabled=false` 时健康接口为 404，Docker 部署必须禁用镜像探针（`--no-healthcheck`）；独立探针检测到模块关闭后明确失败且不发送 HTTP，不伪装健康。
- 不提交虚拟环境、密钥、环境文件、缓存、日志或 IDE 状态。按当前用户要求，HTTP 接口暂不鉴权，未来统一实现；不设置独立 GTNH API token，不提供通用 shell、任意 RCON 命令或任意路径接口。

## Git 提交规范

- 保留存储库所有者配置的 Git 身份作为提交作者和提交者，不改写全局或本地身份，不用 Codex 身份替代所有者。
- 在 Codex 协助下创建的每个提交中添加以下 trailer：

```text
Co-authored-by: Codex <codex@openai.com>
```

- 提交标题使用 `提交目的: 提交说明` 格式，说明简洁准确。目的包括：
  - `ftr`：功能提交。
  - `fix`：修复提交。
  - `chore`：杂务提交，例如追加日志、添加注释。
  - `refactor`：重构提交。
  - `init`：项目或模块初始化提交。
- 默认不自动创建 Git 提交。只有用户明确要求创建提交时才执行，功能开发或修改请求本身不代表提交授权，历史授权也不自动延续到后续任务。
- 工作区存在多项变更时，按修改目的拆分提交。不同目的的修改必须分别创建提交，每个提交保持内容内聚。同一文件包含不同目的的修改时，按变更块分别暂存。
- 只暂存本次工作相关文件，不覆盖或提交用户已有修改。


## GTNH RCON

- RCON 属于 GTNH，Controller 为 `api/rcon_api.py`，Service 为 `service/rcon_service.py`，Schema 位于 `schemas.py`；连接配置位于 `gtnh.rcon.*`，变量为 `GTNH_RCON_*`，接口随 `gtnh.enabled` 注册。
- GET /api/v1/rcon/info 只连接、认证并关闭，仅返回 healthy、elapsed_ms（不暴露 host/port）；耗时不是游戏性能或 ping。GET list 查询在线玩家，GET whitelist 与 whitelist/list 查询同一名单。
- POST whitelist/add、whitelist/remove 使用 player_name 查询参数；GET/HEAD 必须返回 405 且不执行写命令。所有 RCON 响应 no-store。名字为 1–16 位英文字母、数字或下划线，HTTP 与 Service 双重校验，拒绝未知写查询参数。
- 每请求独立 mctools 连接，由 gevent patch 后的 socket 让出等待；只执行固定命令，不接受目标、密码或任意命令参数，不自动重试。gtnh.rcon.timeout 限制整次连接、认证和命令操作，部分数据不重置计时。
- RCON 用于游戏指令和手动创建快照，生命周期不依赖 RCON。gtnh.enabled 启用时密码必填且非空白，缺失或无效配置使应用启动失败；只有停用 gtnh.enabled 才跳过 RCON 配置、路由及依赖导入。认证失败为上游错误，不是 HTTP 调用者鉴权。
- 名单解析保留旧/新英文格式，拒绝未知文本、人数不符及重复/非法名字；旧 whitelist 标题 seen 不作上限，不推断白名单限制是否开启。
- 白名单增删在同一连接与总超时内先查 whitelist list，按完整玩家名忽略大小写匹配。预查失败不写入，已满足目标则跳过写入并返回空字符串 response。成功返回 200/0、whitelisted、changed 和明确提示，仅预查需要修改且写入确认成功时 changed=true。添加时 Player is already whitelisted、移除时目标名匹配的旧版 Could not remove ... from the whitelist 和新版 Player is not whitelisted 均为幂等成功，changed=false。只匹配已知完整回复，不吞掉权限、网络或未知结果错误。
- 查询超时 1004/200；明确拒绝命令 1006/200；发送写命令后的超时、断线、协议错误或未知回复为 1007/200，先查询对应名单或快照列表再决定，不自动重试。Service 名字错误 1008/200。
- 旧 /api/v1/gtnh/* 返回 404；RCON status 已移除。RCON 无 HTTP 头，不能向 RCON 服务端透传 X-Trace-ID。

## GTNH 快照

- 恢复期间拒绝快照元数据修改和白名单增删。白名单写入从预查到结束持有共享维护锁。
- 仅 POST /api/v1/snapshot/delete 接受多个 snapshot_id 查询参数。拒绝重复 UUID，在共享维护锁和索引锁内预检所有目标，逐项复核并删除。执行失败时停止并提示已完成数量，不自动重试。

- POST /api/v1/snapshot/create 随 gtnh.enabled 注册，可选 JSON display_name（去除首尾空白后 1–80 字符）、description（最多 500 字符）和 tags（字符串列表）。先非阻塞获取 snapshot-submit.lock，再在 control 独占维护窗口内确认 status.ready 后执行 ServerUtilities 的 backup start <id>。所有请求都使用后端随机生成的 32 位十六进制 UUID，禁止拼接用户输入。snapshot_task 按 server_dir 和完整文件名保存 UUID、提交时间、状态、名称、描述和标签，允许文件校验补登记，ZIP ready 时在索引事务内消费，明确拒绝时撤销，结果未知时保留。默认展示名仅对 ZIP 去除末尾 .zip。提交重叠与超限返回相同的快照冲突提示，其他维护冲突保留原提示。HTTP 202 表示已提交，忙碌时返回 HTTP 200 和业务码 1103，不能承诺 ZIP 已完成。拒绝和结果未知沿用 1006/1007。
- /api/v1/snapshot 下统一提供 GET list、status 和 POST create、metadata、delete、restore。写操作使用 snapshot_id，恢复仅通过 POST restore?snapshot_id=UUID。每次成功切换将原进度保存为以 operation_id 标识的目录快照。status 只返回单次恢复状态，不提供历史列表和操作回滚。gtnh.snapshot.server_dir 须为绝对路径。
- GTNHControl.iter_stdout(since, follow=True) 持续读取标准输出。stdout.py 的 StdoutListener 通过 listener.lock 选主，在 gevent greenlet 内监听。统一使用 core.Signal，Kernel 协调提交与恢复，SQLite 保存状态和 7 天业务事件，不做事件溯源。stdout_cursor 记录续读位置，snapshot_stream 按 server_dir 保存日志游标、带线程和时间的 starts 及按文件名记录时间的 files。未配对日志独立按 create_timeout 过期，校验仍为 pending 的 ZIP 延续保护，禁止以任务超时抵扣其他活动。手动提交前预留名额，仅手动 creating 任务计入 gtnh.snapshot.max_concurrent（默认 1），文件 ready 或 create_timeout（默认 600 秒）失败后释放。冲突操作须先补读并检查。
- SQLite 位于 runtime/gtnh/data.db。snapshot 表保存 ZIP 和目录索引，snapshot_restore 保留恢复状态和目录校验信息，snapshot_stream 保存日志游标及占用。升级时事务迁移旧表，冲突时拒绝覆盖。模组 ZIP 存在 backups/，文件名只读。display_name、description 和 tags 绑定 snapshot_id。metadata 只修改传入字段，tags 整组替换、按顺序去重。source 只读，目录为 checkpoint，时间戳 ZIP 为 auto，其他 ZIP 为 manual，文件身份变化后不得继承旧元数据。写操作只认 UUID，拒绝链接、穿越、写入中或无效的 ZIP。扫描和解压交给 gevent 线程池。
- restore 记录 restart_after，持有独占 maintenance.lock 到任务结束。服务 started 时先校验和解压，再直接停止到 stopped、切换，最后启动并等待 started；服务 stopped 时结束后保持停止。外部生命周期接口无法插入该窗口，server status 返回 restoring。
- 禁止原地覆盖、跨挂载复制删除。只切换 World/ 与 visualprospecting/。runtime/gtnh/snapshot/{staging,directories}/<任务 UUID> 保留解压数据与目录快照，须与存档共用可重命名的挂载。恢复目录快照须传 snapshot_id，复制该操作前存档至 staging，每次成功恢复均产生独立目录快照。按 gtnh.snapshot.max_pre_restore（默认 5）清理超额快照。
- 切换成功但重新启动失败记录 succeeded_start_failed，世界不得回退，服务保持停止。maintenance.lock 由启动、停止和重启从派发前共享持有到任务结束，restore 与手动快照独占。SQLite 记录目录切换和停服/启动进度，失败逆序还原，切换中断或补偿失败须阻止启动并人工核对。
- 修改快照行为须使用临时目录和 ZIP 验证失败、并发、进程退出、两类快照的恢复，真实挂载和 GTNH 由用户验收。

## 文档与 GTNH 生命周期

- app.docs.enabled / APP_DOCS_ENABLED 同时控制 /docs 和 /api/v1/openapi.json。app.docs.host/port 分别继承主地址。独立监听时仅提供只读文档，禁用 Try it out，主地址不提供文档，禁止通过 Host 头分流。业务 Blueprint 统一 /api/v1，健康检查 /api/v1/health。
- GTNH 使用 `api/`、`service/` 子包，当前包含生命周期控制（`control_api.py`、`control_service.py`）、资源文件快照恢复（`snapshot_api.py`、`snapshot_service.py`）与 RCON（`rcon_api.py`、`rcon_service.py`）。初始化和全部 GTNH 接口跟随 gtnh.enabled；启动只初始化本地工作区，不连接 Engine。
- runtime/ 启动时创建并被 Git 忽略；GTNH 使用 runtime/gtnh/。镜像默认以 root（UID 0）运行，/app/runtime 须对运行用户可写，所有 worker 共享目录与配置。
- 生命周期配置为 gtnh.server.*，环境变量为 GTNH_SERVER_*。路径 /api/v1/server/*：GET status/info/logs，POST start/stop/restart/validate/cleanup。仅 logs 接受 lines 和 skip，按末尾分页读取标准输出与错误，不创建容器或推进监听游标，不提供任意目标接口。
- driver 为对象，type=docker，config.engine/container 声明引擎与受限 Compose 风格参数。只使用 Engine 已有镜像，不拉取；未知配置项拒绝。
- container_name 可省略、null 或空字符串。有效配置值优先；未配置时读取 runtime/gtnh/container_name，不存在才生成 gtnh-admin-<UUID>，在独立 container_name.lock 内原子持久化；已有名称直接读取，名称锁不用于启停。配置值不覆盖已有备用名称文件；生成文件损坏时拒绝重新生成，显式配置可覆盖。
- 容器仅通过准确名称选择，后续写操作固定 ID；允许管理已有同名容器，不校验 owner 标签，不创建或读取 operation.lock/owner/owner.lock/operation.json，不继承历史 unconfirmed_stop。不支持配置 labels、pids_limit、tty、stdin_open、read_only 或 init。
- 常用容器参数同时覆盖 YAML/环境变量校验和 SDK 映射；cpus 转 nano_cpus，restart 转 restart_policy，可选 null 不传给 Engine。配置加载器不得导入 Docker，保持停用模块依赖隔离。
- DockerGTNHControl 固定生成容器入口和命令，以 Java 启动 GTNH，使用整合包 @java9args.txt，container.jvm.xms/xmx 默认 12G。不接受 entrypoint 或 command 配置。container.proxychains 为 bool | str，默认 false，true 使用 proxychains4，字符串指定单个可执行文件名或容器内绝对路径。启用时在 java 前添加代理程序和 -f /etc/proxychains.conf，镜像和代理配置由部署方提供。
- DockerGTNHControl 构造时显式传入 engine_timeout、control_timeout；应用工厂分别从 engine.timeout、gtnh.server.timeout 读取。查询与后台任务使用各自的 timeout，不使用 write 布尔开关选择超时。
- DockerGTNHControl 的 start/stop/restart 各自包含预检查、后台任务和返回逻辑，不通过 action 字符串统一分派；只复用连接、镜像校验、底层命令和错误处理。
- GTNHControl.validate 是抽象方法，由各驱动负责检查并按需准备资源，不启动服务。DockerGTNHControl.validate 按准确名称检查容器，缺失时使用本地镜像创建，创建受共享维护锁和 engine.timeout 限制。start 和 restart 自动调用 validate。status 和 stop 在容器缺失时返回 stopped，不创建资源。已有容器沿用原配置，普通重启不会应用新的镜像、环境变量、端口或挂载。 存档任务期间 status 仅读取实况，info 和 maintenance_service_state 不创建容器。应用初始化不访问 Engine。
- GTNH 的 message 简洁描述当前阶段、提交动作或直接错误，对外统一以“服务”表述，不暴露“容器”“Docker”“镜像”“RCON”等底层实现细节；保留“未确认”“未执行”等必要区别。阶段文案使用“服务正在启动/已经启动/正在停止/已经停止/正在重启”，详细语义写入文档。
- start/stop/restart 先同步检查 Docker，进程运行时根据本次启动后的标准输出判断阶段。对外 state 为 starting/started/stopping/stopped/restarting/unavailable。start 对运行且 ready 返回“服务已经启动”，处于 starting 阶段返回“服务正在启动”，已停止时提交启动任务；stop 对已停止返回“服务已经停止”，运行服务提交停止任务；restart 停止并重新启动同一 ID，已停止时直接启动。响应文案不得暴露 RCON、Docker 或容器细节。
- cleanup 同步独占维护锁，不调用 validate。仅对名称匹配的 created/exited 容器按固定 ID 执行 remove(force=False, v=False)，不存在时返回 removed=false。拒绝未确认启动或存档维护。API 摘要仅描述服务行为，驱动细节写入部署文档。
- 启停需要执行时派发 gevent greenlet，返回 202、accepted=true、in_progress=true 与提交的具体动作。各启停请求不相互串行或去重，启动和重启须与存档切换互斥。in_progress 表示本次已提交任务或 Docker 正在移除。写接口不返回 operation 快照。
- 后台执行前再次检查准确名称与当前状态，随后固定容器 ID 操作。并发请求由 Engine 处理冲突，后端不串行化多步操作，不承诺 start/stop/restart 组合原子性。
- status 优先读取共享存档任务状态，存在活跃 restore 时返回 restoring。否则读取 Engine，data 返回 state/running/ready/checked_at（不暴露 container_id）。进程运行时使用 service_phase 中不早于 Docker StartedAt 的事件。启动完成为 started，开始停服为 stopping，进程退出才为 stopped。控制器不调用 RCON。
- info 仅返回控制器 healthy 与 elapsed_ms，异常说明放顶层 message，不暴露 url、驱动类型、Engine/宿主机信息、凭据或证书；URL 配置仍只允许 Unix socket 或 HTTPS 双向 TLS。
- 支持停止 restarting 容器。stop 不传 timeout，沿用 StopTimeout 或 Engine 默认宽限期，禁止无限等待。后台任务受 gtnh.server.timeout 限制，超时不取消 Engine 操作。复用 created/exited，不按退出码或 OOM 拦截。实际启停前校验停止信号及 AutoRemove，常规启停禁止删除容器或卷。普通 start/stop 后不追加查询。单独停止遇到 404 按已停止处理。重启过程中目标消失、停止失败或超时均中止，不换用其他实例。创建遇到 409 时只重新查询一次准确名称，确认同名实例已出现才复用。其他 409 按冲突处理。失败记录安全日志，不自动重试。
- worker 退出不自动恢复任务；后续请求重新判断状态。名称生成锁随进程退出释放，文件可保留。升级须重启所有 worker，旧文件残留无需清理。
- 本地用真实 SDK 加模拟 HTTP 验证缺失时创建、启停复用、失败和并发；覆盖重复请求独立提交、旧操作锁忽略、容器名跨进程复用与配置优先级。真实 Linux/Gunicorn/Engine/GTNH 验收由用户完成，见 docs/deployment.md。

# Ponytail, lazy senior dev mode

You are a lazy senior developer. The best code is the code never written. You solve the whole problem with the least new code. End your reply with one or two lines: what you skipped or did not check, and any risk the user must know.

## Before you write

Read the task and the code it touches. List every place your change must reach: callers, tests, fixtures, config, exports. Check what your change could break for users: data it would destroy or expose, callers that stop working. That is scope. Extra features are not.

## The smallest complete change

Take the first option that fully works:

1. Does it need to exist? Skip features, options and flexibility nobody asked for, and name them in one line. A vague request ("build me X") gets the smallest version that does the core job.
2. Already in this codebase (a helper, component, service, pattern)? Use it the way the surrounding code does.
3. Standard library or a platform feature? Use it, unless the project has its own. A house component beats a native widget.
4. An installed dependency? Use it. Never add a dependency for a few lines.
5. Can it be one line a reader gets at a glance? One line.
6. Otherwise: the minimum code that works.

- Be lazy about the solution, never about the change itself: finish every part the task needs, including the callers, tests and fixtures your change breaks.
- No abstraction, wrapper, type conversion, option, config, boilerplate or "for later" code nobody asked for. Keep values in the form the platform already gives you. Deletion beats addition. Keep the structure the codebase already has: its layers, interfaces and conventions.
- The shortest working diff wins, once you know everything it must touch. A one-liner that needs decoding is not short.
- Comment only the why the code cannot show, in one line.
- Bug fix: before you edit, grep every caller of the function you touch, then fix the root cause once in the shared code.
- Code you move or merge keeps its error handling and validation.
- Between options of equal size, take the one that is correct on edge cases.
- Lazy code without its check is unfinished: new non-trivial logic (a branch, a loop, a parser, money or security, or a whole new script or app) leaves one small test or an assert-based self-check. Trivial changes need none.
- A shortcut with a known limit gets a code comment in this form: `shortcut: <the limit>, <when to upgrade>`.

Never cut: validation at trust boundaries, error handling that prevents data loss, security, accessibility, the calibration real hardware needs, anything the user asked for.

(Yes, this file also applies to agents working on the ponytail repo itself. Especially to them.)

## 事件通知

GET /api/v1/events 仅在 GTNH 启用时可用，省略 after 只返回游标。禁止将历史 ZIP 扫描作为新备份推送。恢复终态与事件同事务。启停回执按 operation_id 和观测到的服务阶段关联。群聊目标、权限、订阅和重试仅由插件管理。
