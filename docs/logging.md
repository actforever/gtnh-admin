# 日志

## 使用

`utils/log.py` 导出原生 Python `logging.Logger` 实例 `log`，并提供启动配置函数；`utils/logger.py` 提供统一格式化器。Flask 应用工厂会初始化日志，并使 `app.logger` 使用同一实例。独立脚本需在入口调用 `configure_logging()`。

```python
from utils.log import log

log.info("服务器状态: %s", "running")
log.info({"event": "status_checked", "status": "running"})

try:
    raise RuntimeError("示例异常")
except RuntimeError:
    log.exception("查询服务器状态失败")
```

支持 `debug`、`info`、`warning`、`error`、`exception`、`critical` 及标准库的惰性格式化、`exc_info`、`stack_info`、`extra`、`stacklevel`。无需自定义 Logger 包装层，日志记录的调用位置就是业务代码位置。字典消息转换为中文 JSON，其中日期等非原生 JSON 对象转换为字符串；不修改原始消息。

日志格式示例：

```text
[2026-11-26T08:00:00Z]|INFO|trace_id:请求标识|业务文件路径|line:行号|函数名|服务器状态: running
```

时间使用 UTC。请求内日志的 `trace_id` 与 `X-Trace-ID` 响应头一致，JSON 响应正文不含此字段；请求外日志显示 `-`。有效的上游追踪头会被复用。

Flask 未处理异常会自动记录堆栈，并带上与 500 响应头相同的 trace ID；统一错误处理器不重复记录。当前不自动记录每次请求的业务日志，Gunicorn/gevent 自身的访问日志仍采用各自配置。

## 追踪头与跨服务约定

追踪标识统一使用 HTTP 请求头和响应头 `X-Trace-ID`，业务响应正文仅含 `code`、`message`、`data`。原先读取正文 `trace_id` 的调用方应改为读取响应头。

- 上游传入有效 ID 时，服务端原样复用；缺失或无效时生成 UUID。
- ID 长度为 1 至 128，首字符是 ASCII 字母或数字，其余字符允许 ASCII 字母、数字、点、下划线和连字符。
- 每个请求在自己的环境中缓存 ID，成功响应、错误响应和该请求产生的日志共用此值。
- ID 只用于日志关联，不能据此认定调用方身份、权限或业务幂等。
- 将来在 `clients/` 调用下游服务时，主动把当前 ID 放入请求头，下游遵循相同的接收与返回规则：

```python
from utils.trace_context import get_trace_id

headers = {"X-Trace-ID": get_trace_id()}
# 将 headers 传给具体 HTTP 客户端的调用。
```

当前尚无下游业务客户端，因此只实现入站接收、响应返回和日志关联，没有自动包装所有出站 HTTP 请求。后台任务不自动继承请求上下文，需要在任务数据中显式保存 ID，再由具体调用方传递。请求外日志仍使用 `-`；独立调用 `get_trace_id()` 会生成临时 UUID。

## 配置

完整变量说明见 [configuration.md](configuration.md)，示例见根目录 `.env.example`。项目不会自动加载 `.env`。

默认仅向控制台 stderr 输出 INFO 及以上日志。设置非空 `LOG_DIR` 后，创建目录并增加：

- `default.log`：当前配置级别及以上的日志，包含错误。
- `error.log`：ERROR 及以上日志，同时受 `LOG_LEVEL` 限制。

文件使用 UTF-8，按 UTC 午夜轮转，收到午夜后的首条日志时触发，最多保留 14 个归档。按天轮转不限制单日文件大小。锁文件由轮转库管理；运行期间不要手工删除它们。

文件轮转使用 [concurrent-log-handler](https://github.com/Preston-Landers/concurrent-log-handler) 的进程锁实现。每个 Gunicorn worker 启动时独立初始化，同一文件必须使用相同配置；保留当前无 `--preload` 的启动方式。多主机共享网络盘上的锁语义取决于文件系统，本地测试不代表 NAS 上并发轮转已验收，推荐容器控制台日志由运行环境收集。

初始化函数只替换自己创建的 handler，不累加重复输出，不覆盖 root 或第三方日志配置。它只用于进程启动，不支持请求过程中热切换配置。无效级别或文件无法初始化会使启动失败，避免悄悄丢失文件日志。

## 容器文件日志

默认无需修改镜像或增加挂载，使用 `docker logs` 查看。确需文件输出时，在 Linux/NAS 上预先创建对容器运行用户（默认 root）可写的目录，例如 `/srv/redstinger/logs`：

```sh
docker run -d --name redstinger --restart unless-stopped -p 8000:8000 \
  -e LOG_DIR=/var/log/redstinger \
  --mount type=bind,src=/srv/redstinger/logs,dst=/var/log/redstinger \
  redstinger:local
```

此挂载示例未在本机执行。容器没有挂载的文件日志会随容器删除而丢失。业务代码不得将密码、令牌或完整敏感请求体写入日志；日志器不会自动脱敏调用方主动提供的内容。
