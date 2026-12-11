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
- 配置与模块：环境优先、默认值、严格布尔/整数、关闭模块跳过业务校验但保留结构校验；隔离子进程验证停用模块不导入。gtnh.enabled 控制驱动、备份和整个 GTNH 路由。关闭 GTNH 时跳过无效驱动和 RCON 配置，不创建 GTNH 子目录，但仍创建 runtime 根目录。
- RCON：每次连接配置与关闭、info 健康/认证/耗时及隐藏目标地址、固定命令、新旧英文名单、颜色和分隔符、未知/重复/非法名字；写接口使用 POST，GET/HEAD 无副作用，参数仍为查询字符串。验证移除不存在成员的新旧回复、重复调用、大小写及早期短名；错误目标名、权限失败及未知回复仍不作为成功。所有业务错误保留独立 HTTP 映射，不重试。实际 OpenAPI 名字正则在本机 Node.js 可用时额外验证 JavaScript 兼容性。
- 生命周期就绪：进程运行时执行 RCON list，成功返回 state=started、ready=true；连接失败或超时返回 state=starting、ready=false 和“服务正在启动”。start/stop/restart 使用同一阶段模型，备份触发要求 ready，恢复和撤销继续要求 state=stopped。
- 并发：隔离 Python 子进程先 gevent patch，再启动回环 HTTP/RCON 假服务，覆盖 gevent WSGIServer 与 Werkzeug threaded 服务。验证慢请求期间健康响应、总时限不被分段数据重置、写入后超时未知、trace 不串用，不污染 pytest 主进程。
- Docker 控制：Flask + 真实 Docker SDK，只有 HTTP 传输被替换。验证已有镜像检查、创建参数、host 网络、启动、停止后删除、重启改变 ID、保留卷、不拉取；检查真实 SDK 发出的 stop 请求不带 t 参数，沿用容器/Engine 宽限期；同名已有容器直接管理、新控制器清理上次启动的容器；非零退出码/OOM 不阻止已退出容器清理，created/exited 不校验停止配置。运行中不安全信号/不支持状态、镜像缺失、创建失败、停止超时仍不删除或继续启动。
- 容器参数：使用 YAML 加载并检查 SDK 实际创建请求的 WorkingDir/User/Hostname、布尔选项、资源限制、DNS/ExtraHosts、标签与 RestartPolicy；验证所有新增字段的环境覆盖、严格类型、单位换算、自定义标签透传及 restarting 容器停止。
- 后台任务：派发前查询实况，无需执行返回 200；检查失败或派发异常不写 Engine。覆盖同 worker/跨 worker 重复启停独立提交、后台执行前再次检查名称、已退出容器清理、超时后显式调用重新查状态；验证 stop 后紧接 remove，start/remove 后不追加状态查询，后台不生成状态快照，Engine 拒绝删除时不继续重启；旧任务和 owner 文件即使损坏也不影响请求，旧 operation.lock 被其他进程持有也不阻止启停。
- 容器名称：配置可省略/null/空字符串，环境优先；验证首次生成使用独立名称锁、跨进程一致、已有名称不等待锁、重启复用、配置覆盖后恢复备用名、无效持久名称拒绝，以及创建/查询实际使用解析后的名称。
- 文档与路由：GTNH control 的 GET 查询/POST 写，/api/v1/gtnh/rcon 的查询及 POST 白名单写，旧 /api/v1/rcon 路径 404，GET/HEAD 写路径 405，OPTIONS 不执行写操作；运行时数据对照 Marshmallow Schema。
- 部署配置：Gunicorn gevent/2 worker/64 连接/preload_app=False，健康探针跟随监听配置；Werkzeug 入口在不同工作目录下读取相同应用配置，保持 gevent patch 且不启用调试器/重载。镜像提供非 root 可写 runtime，不把本地 runtime 打包。

本地测试没有连接真实 Engine、RCON/GTNH，没有构建镜像，也没有运行 Linux Gunicorn 或真实证书握手。真实世界保存、卷挂载、worker 退出、Engine 并发冲突与名称生成锁效果由用户在隔离 Linux/NAS 环境验收，见 [部署说明](deployment.md)；不使用生产服作为首次测试。


## GTNH 备份

使用 `uv run pytest tests/test_gtnh_backup.py tests/test_gtnh_control.py tests/test_rcon.py` 验证。测试在临时配置和真实临时目录中创建 SQLite、ZIP 和存档，控制器使用模拟状态或真实 SDK 的模拟 HTTP 传输。覆盖手动备份回复、索引与轮换、展示名称和描述更新及扫描保留、文件替换后元数据重置、路径校验、UUID 删除、CRC 和空间不足、stopped/started 下的 restore/rollback、在线恢复自动停启、中间状态拒绝、启动失败状态、每一次移动失败及补偿、重复选择历史点、回滚前进度保留、失败任务与超额点清理、跨应用互斥和子进程切换中退出。真实 Linux 挂载、权限、文件锁和游戏存档一致性按[部署说明](deployment.md#备份部署与故障处理)验收。
