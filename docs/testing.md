# 本地验证

使用 Windows 本地 uv，不运行 WSL 或本地 Docker：

~~~powershell
uv sync --locked --group dev
uv run pytest
uv run ruff check .
uv run ruff format --check .
~~~

测试使用临时 config.yaml 与 runtime，并清理 APP_*、GTNH_*、RCON_*、HEALTH_CHECK_* 环境覆盖，不依赖开发机配置或凭据。

- HTTP、Schema、日志：健康检查、统一 code/message/data、日期转换、404/405/422/500、敏感异常隐藏、文档开关、trace 头与日志隔离、默认控制台和可选文件轮转。
- 配置与模块：环境优先、默认值、严格布尔/整数、关闭模块跳过业务校验但保留结构校验；隔离子进程验证停用模块不导入。gtnh.enabled 控制驱动、快照和整个 GTNH 路由。关闭 GTNH 时跳过无效驱动和 RCON 配置，不创建 GTNH 子目录，但仍创建 runtime 根目录。
- RCON：每次连接配置与关闭、info 健康/认证/耗时及隐藏目标地址、固定命令、新旧英文名单、颜色和分隔符、未知/重复/非法名字；写接口使用 POST，GET/HEAD 无副作用，参数仍为查询字符串。验证移除不存在成员的新旧回复、重复调用、大小写及早期短名；错误目标名、权限失败及未知回复仍不作为成功。所有业务错误保留独立 HTTP 映射，不重试。实际 OpenAPI 名字正则在本机 Node.js 可用时额外验证 JavaScript 兼容性。
- 生命周期就绪由标准输出决定。覆盖同一容器重启时旧标志失效、聊天伪造标志、停服与进程退出的区别、跨 worker 读取、长连接空闲时的 HTTP 并发、监听接管和同时间戳事件重放。
- 并发：隔离 Python 子进程先 gevent patch，再启动回环 HTTP/RCON 假服务，覆盖 gevent WSGIServer 与 Werkzeug threaded 服务。验证慢请求期间健康响应、总时限不被分段数据重置、写入后超时未知、trace 不串用，不污染 pytest 主进程。
- 独立文档地址覆盖配置继承、环境变量、Gunicorn 双监听、同端口不同主机、回环 HTTP 文档读取、业务隔离和 Host 头伪造。
- cleanup 覆盖按固定 ID 非强制删除、保留卷、重复调用、后续启动重建、名称不符、非停止状态、维护互斥、未确认启动与删除失败。
- 模拟 Engine 创建请求验证 GTNH 默认 Java 参数、JVM 堆大小覆盖、proxychains 布尔开关、文件名和容器内绝对路径，以及对相对路径和夹带参数的拒绝行为。真实代理连通性在部署环境验收。
- Docker 控制使用 Flask 和真实 SDK，仅模拟 HTTP 传输。检查 status 和 stop 在资源缺失时不创建、validate 重复调用只创建一次且不启动、准确名称、启动和重启按需创建、创建冲突复查、既有实例免镜像查询、启停及存档维护前后 ID 不变、常规启停无删除和拉取请求。验证 stop 不传 t，支持 restarting，非零退出码或 OOM 不阻止复用。覆盖不安全信号、AutoRemove、不支持状态、镜像缺失、创建失败和停止超时。
- 容器参数：使用 YAML 加载并检查 SDK 实际创建请求的 WorkingDir/User/Hostname、资源限制、DNS/ExtraHosts 与 RestartPolicy；验证所有新增字段的环境覆盖、严格类型、单位换算、已移除字段的拒绝行为及 restarting 容器停止。
- 后台任务覆盖同 worker 与跨 worker 重复请求独立提交、后台再次核对名称、超时后显式调用重新查状态、停止失败不继续启动、普通启停后不追加查询。预检查允许创建未启动实例，派发失败不会启动服务。旧任务、owner 文件与旧 operation.lock 不阻塞新操作。
- 容器名称：配置可省略/null/空字符串，环境优先；验证首次生成使用独立名称锁、跨进程一致、已有名称不等待锁、重启复用、配置覆盖后恢复备用名、无效持久名称拒绝，以及创建/查询实际使用解析后的名称。
- 文档与路由：/api/v1/server 的 GET 查询/POST 写，/api/v1/rcon 的查询及 POST 白名单写，旧 /api/v1/gtnh 路径 404，GET/HEAD 写路径 405，OPTIONS 不执行写操作；运行时数据对照 Marshmallow Schema。
- 部署配置：Gunicorn gevent/网关 2 worker、内嵌内核 1 worker/64 连接/preload_app=False，健康探针跟随监听配置；Werkzeug 入口在不同工作目录下读取相同应用配置，保持 gevent patch 且不启用调试器/重载。验证镜像默认以 root（UID 0）运行，应用能创建并写入 /app/runtime，不把本地 runtime 打包。

本地测试没有连接真实 Engine、RCON/GTNH，没有构建镜像，也没有运行 Linux Gunicorn 或真实证书握手。真实世界保存、卷挂载、worker 退出、Engine 并发冲突与名称生成锁效果由用户在隔离 Linux/NAS 环境验收，见 [部署说明](deployment.md)；不使用生产服作为首次测试。


## GTNH 快照

使用 `uv run pytest tests/test_gtnh_snapshot.py tests/test_gtnh_control.py tests/test_rcon.py` 验证。测试在临时配置和真实临时目录中创建 SQLite、ZIP 和存档，控制器使用模拟状态或真实 SDK 的模拟 HTTP 传输。覆盖手动快照回复、索引与轮换、展示名称和描述更新及扫描保留、文件替换后元数据重置、路径校验、UUID 删除、CRC 和空间不足、stopped/started 下的 restore、在线恢复自动停启、中间状态拒绝、启动失败状态、每一次移动失败及补偿、重复恢复目录快照、恢复前进度保留、失败任务与超额点清理、跨应用互斥和子进程切换中退出。真实 Linux 挂载、权限、文件锁和游戏存档一致性按[部署说明](deployment.md#快照部署与故障处理)验收。

快照用例覆盖多次开始、重复日志回放、跨 worker 补读、ZIP 延迟入库、并发限额、目录快照重复恢复和旧路由移除。

网关测试验证隔离挂载、固定路由、追踪头、写入失败不重试。内核测试覆盖并发信号拒绝、异常释放、恢复期间保护、旧占用迁移、缺少完成日志时的 ZIP 校验、超时失败和迟到完成。部署时需在隔离环境核对两个服务的健康检查与内核重启。

## 事件通知

使用临时目录预置历史 ZIP，验证首次索引无通知、实时完成只发布一次、失败后迟到补登记、恢复终态、启停关联、游标分页和保留缺口。联调时将消息发送定向到隔离测试适配器，验证订阅重合仅投递一次、单目标重试及重启续读。
