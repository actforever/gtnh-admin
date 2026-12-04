# 架构

src/app.py 提供 Flask 应用工厂。Python 3.13 / uv，Flask-Smorest 与 Marshmallow 生成 OpenAPI。每个模块使用 api.py、service.py、model.py、schemas.py；暂无数据库实体。common 提供统一 HTTP 响应与缓存占位，utils 提供配置、运行目录、trace 与日志。

应用工厂先加载并校验配置、创建根 runtime，再分别检查 health_check.enabled、rcon.enabled、gtnh.enabled。关闭模块不导入、初始化或注册路由/hooks/OpenAPI，也不校验业务字段。GTNH 控制器及接口统一跟随 gtnh.enabled；其本地工作区为 runtime/gtnh，无更深的 gtnh_control 子目录。模块之间没有启用依赖。

本地入口先 gevent monkey patch 再导入 Flask 与网络库，使用 gevent.pywsgi.WSGIServer。另有 deploy/run_werkzeug.py 开发入口，同样先 patch，再以 threaded=True 运行 Werkzeug，关闭自动重载与调试器。生产与镜像共用 deploy/run_gunicorn.sh 和 deploy/gunicorn.conf.py，使用 Gunicorn gevent worker（2 个 worker、每个 64 个连接、preload_app=False）。业务函数保留同步写法，网络等待让出 greenlet；不混用 asyncio。

## HTTP 与追踪

JSON envelope 只有 code、message、data，业务码常量位于 common/http/api_response.py；HTTP 状态单独使用 HTTPStatus。Controller 映射业务异常，意外异常由 Flask 统一处理，不暴露堆栈或敏感上游消息。ok/fail 返回 Response，因此 Schema 负责文档，运行时输出须由测试核对。

X-Trace-ID 只出现在请求/响应头和请求日志中，合法上游值原样透传，缺省或无效时生成新值。它不是身份或幂等凭据。RCON 协议不支持 HTTP 头，不发送 X-Trace-ID；后台任务用持久 operation.id 追踪，当前不自动继承请求日志上下文。

接口为动作式路径，读 GET、写 POST。全部业务路径位于 /api/v1，健康检查为 /api/v1/health；Swagger UI 为 /docs，OpenAPI 为 /api/v1/openapi.json，app.docs.enabled 同时控制两者。HTTP 当前公开，后续统一增加鉴权。

## 独立 RCON

rcon/api.py 调用 rcon/service.py，使用独立 rcon 配置。mctools 1.4.1 每请求建立并关闭连接，不共享连接、不重试。路径为 /api/v1/rcon：GET info/list/whitelist/whitelist/list；POST whitelist/add、whitelist/remove，写操作通过 player_name 查询参数传名。原 /api/v1/gtnh/rcon/* 和 RCON status 均移除。

info 只连接、认证并关闭，返回 host、port、healthy、connected、authenticated、elapsed_ms；elapsed_ms 是连接、认证及关闭总耗时，不是 ICMP ping 或游戏 tick 延迟。认证和网络失败沿用各自业务错误，不伪装成功。

名单解析保留原版新旧英文格式、颜色码、逗号及 and 分隔支持；未知格式、人数不符或非法/重复名字拒绝。名字允许 1–16 位英文字母、数字、下划线，兼容历史短名字。白名单列表不代表是否开启白名单限制。写参数在 HTTP 与 Service 层都校验，不能传目标、凭据或任意命令。

移除白名单以“目标成员不存在”为成功状态。已成功移除、旧版带目标名的 Could not remove ... from the whitelist、新版 Player is not whitelisted 均返回 200/0、whitelisted=false，并提示“玩家不在白名单中或已被移除”；保留原始回复，不增加查询或重试。目标名称不匹配或未知回复仍拒绝宣称成功，添加接口行为不变。

rcon.timeout 限制整次连接、认证、命令操作；socket 超时使用同值。读取超时为 1004/504，写命令发出后的超时、断线或未知回复为 1007/502，须查名单后再决定，不自动重试。所有响应 no-store；GET/HEAD 访问写路径返回 405，无副作用。

## GTNH 生命周期

gtnh_admin/api.py 和 service.py 为扁平结构，GTNHControl 定义 start、stop、restart、status、info。当前仅支持 Docker，配置 type 校验为 docker。container 按明确字段白名单校验，支持工作目录、运行用户、资源限制、DNS/主机映射、标签和重启策略等常用项；cpus 和 restart 转为 SDK 参数，归属标签始终由控制器持有。可选 null 不覆盖镜像或 Engine 默认值。

POST start/stop/restart 先取得 runtime/gtnh/operation.lock 的非阻塞跨进程锁。start/stop 在锁内同步调用 status：已运行的 start、不存在的 stop 直接返回 HTTP 200、accepted=false、in_progress=false、operation=null 和明确提示；状态查询失败不创建任务，未确认停止仍阻止“已启动”成功返回。

需要执行时持久化 operation.json，再派发 gevent greenlet，返回 HTTP 202、accepted=true、in_progress=true 和 operation。锁覆盖预检查到后台结束；其他 worker 返回 202、accepted=false、in_progress=true 和“请等待”，不派发第二个任务。预检查阶段尚无当前任务时 operation 为 null，已派发时返回当前任务。业务成功码 0 不代表后台操作已完成。

后台任务通过独立 SDK 会话再次检查当前容器和归属，不直接沿用预检查快照。start 从已存在镜像创建并启动容器；stop 确认停止后删除；restart 在同一锁和时限内停止、删除后重新创建。按配置的准确名称定位，后续对固定 ID 操作，归属标签必须匹配持久 owner。已运行 start 和不存在 stop 幂等；已存在但未运行的容器需显式 stop 清理后再 start。

停止使用 timeout=-1，不因等待时间到而强杀。异常状态、AutoRemove、不安全停止信号、OOM、异常退出码拒绝删除或后续启动。remove 使用 force=False、v=False，保留卷及宿主机目录。写入后超时记 uncertain；未确认的 stop 标记跨请求保留，直到后续显式请求观察到退出或不存在，避免重复停止或启动。失败不自动重试，不自动清理不确定状态。

GET status 同步执行有界的只读 Engine inspect，只返回 state/running/container_id/checked_at，不读写或返回 operation；不创建查询任务、不等待启停锁。它仍可能等待网络，受 engine.timeout 限制。running 只说明容器进程运行，不代表游戏已加载完成。没有容器返回 absent；未启用模块则 404。

GET info 查询控制器本身，返回 type、healthy、配置 URL、elapsed_ms 和 Engine 版本、系统、架构、CPU 数、内存大小。连接失败返回 healthy=false 与安全错误摘要，不输出完整 docker info、容器环境或证书信息。

任务是进程内 greenlet，不是可恢复任务队列。worker 退出时锁释放，下次获得锁的写请求将残留 running 标为 interrupted；不会恢复执行。服务状态只来自 Engine 实况，任务记录用于写操作互斥、异常停止保护与故障诊断。操作文件损坏时拒绝继续控制，但不影响只读 status。多个 worker 必须共享相同配置与同一 runtime。本机文件锁不协调外部 Docker、旧 MCP 恢复流程或未共享目录的其他部署。

## 配置与日志

utils/config.py 安全加载固定位置 config.yaml，环境变量优先，停用模块跳过业务校验；具体规则见 [配置说明](configuration.md)。运行目录不依赖 cwd；Docker 为 UID 10001 创建可写 /app/runtime。

日志默认控制台，LOG_DIR 非空才写文件，使用 concurrent-log-handler 支持多进程轮转。Flask logger 共用业务日志器，请求 trace 不串用；不配置第三方/root logger，不记录凭据或原始敏感异常。详见 [日志说明](logging.md)。
