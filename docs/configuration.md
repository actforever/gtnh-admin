# 配置

## 应用配置与优先级

`utils/config.py` 的 `load_config()` 以 **环境变量 > config.yaml** 的优先级合并配置，返回嵌套字典。文件路径根据模块源码位置确定，不受当前工作目录影响。

仓库提供带注释的 `config.example.yaml`。首次开发时复制为 `config.yaml`，不要覆盖已有配置：

```powershell
if (-not (Test-Path -LiteralPath config.yaml)) {
    Copy-Item -LiteralPath config.example.yaml -Destination config.yaml
}
```

真实的 `config.yaml` 已被 Git 忽略，不能提交密钥或本地配置。初始示例内容：

```yaml
app:
  name: redstinger
  host: 127.0.0.1
  port: 8000
  docs:
    enabled: true
gtnh:
  rcon_host: 127.0.0.1
  rcon_port: 25575
  rcon_password: ""
  rcon_timeout: 5
```

| 配置字段 | 环境变量 | 示例值 | 说明 |
| --- | --- | --- | --- |
| `app.name` | `APP_NAME` | `redstinger` | 非空白字符串，用于 Flask 应用名称和 OpenAPI 标题。 |
| `app.host` | `APP_HOST` | `127.0.0.1` | 不含空白的监听主机地址，本地入口和 Gunicorn 共用。IPv6 使用不带方括号的地址，如 `::`。 |
| `app.port` | `APP_PORT` | `8000` | 1 至 65535 的整数，本地入口、Gunicorn 和容器健康探针共用。 |
| `app.docs.enabled` | `APP_DOCS_ENABLED` | `true` | 同时控制 Swagger UI 页面和 OpenAPI JSON，关闭后两个文档地址返回 404，业务接口不受影响。 |
| `gtnh.rcon_host` | `GTNH_RCON_HOST` | `127.0.0.1` | RCON IPv4 地址或可解析为 IPv4 的主机名，不含空白。 |
| `gtnh.rcon_port` | `GTNH_RCON_PORT` | `25575` | RCON 端口，1 至 65535 的整数。 |
| `gtnh.rcon_password` | `GTNH_RCON_PASSWORD` | 空 | 原样使用的服务端密码；空值禁用全部 RCON 接口，不影响健康检查。 |
| `gtnh.rcon_timeout` | `GTNH_RCON_TIMEOUT` | `5` | 整次 RCON 连接、认证和命令操作的总秒数，正整数；同时作为 socket 超时值。 |

只覆盖已设置的环境变量，其余字段读取文件；无效值会报错，不会悄悄回退。`GTNH_RCON_PASSWORD` 允许空值并覆盖文件中的密码，此时 RCON 接口返回未配置错误。端口和 RCON 超时的环境变量以十进制整数解析，YAML 中必须使用整数，不能使用字符串或布尔值。

RCON 操作共用一个 gevent 总时限，连接、认证、等待命令回复均消耗同一预算，部分回复不会重置计时。读取或登录超时返回业务码 1004 / HTTP 504；白名单写命令发送后超时返回结果未知的 1007 / HTTP 502，先查询名单确认，不能自动重试。此配置不包含 HTTP 请求排队等额外耗时。

先覆盖字段再统一校验，因此环境变量能补齐文件中缺失的字段，或替换同字段的无效值。`app.name`、`app.host`、`app.port` 均必填，`app.docs.enabled` 缺省为 `true`；`gtnh` 节或其字段缺失时使用表中的默认值，兼容已有的仅含 `app` 配置文件。未知文件字段会报错，无关环境变量不参与配置。文件仍必须存在且内容为合法 YAML 映射，文件语法错误或 `app`、`app.docs`、`gtnh` 不是映射时不会被环境变量掩盖。错误以 `ConfigError` 中止启动。

```python
from utils.config import load_config

settings = load_config()
app_name = settings["app"]["name"]
```

`app.docs.enabled` 在 YAML 中必须使用布尔值 `true`/`false`，不能写成字符串或数字。`APP_DOCS_ENABLED` 接受 `true`/`false`，忽略大小写；空值、额外空白、`1`/`0` 等均报错，不回退到文件。缺少整个 `app.docs` 节或设置为空映射时默认开启，兼容旧配置。

模块导入时不读取文件；每次调用重新读取文件及环境变量。运行中的应用不自动重载，修改配置后重启生效。日志实例名仍固定为 `redstinger`。

Windows PowerShell 覆盖示例：

```powershell
$env:APP_NAME = "redstinger-dev"
$env:APP_PORT = "9000"
uv run python src/app.py
```

Docker 只将 `config.example.yaml` 复制为镜像的 `/app/config.yaml`，不会打包开发机真实配置。镜像预设 `APP_HOST=0.0.0.0`，使默认发布端口可从容器外访问；需要更改主机时使用环境变量覆盖它。端口默认来自示例配置，设置 `APP_PORT` 后须同步调整端口映射。部署示例见 [deployment.md](deployment.md)。

## 日志环境变量

日志配置由进程环境变量提供，保持现有规则：

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `LOG_LEVEL` | `INFO` | 日志最低级别：DEBUG、INFO、WARNING、ERROR、CRITICAL，大小写不敏感。无效值使启动失败。 |
| `LOG_DIR` | 空 | 空值仅输出控制台；非空时同时写 default.log 和 error.log。相对路径按进程工作目录解析，支持用户目录 ~，目录必须可创建且可写。 |

`.env.example` 列出所有应用、GTNH 和日志环境变量，但应用不会自动读取 `.env`。可在启动前设置进程环境变量，或给 Docker 使用 `--env-file`。

不需要文件日志时，将 `LOG_DIR` 留空或移除该变量。Docker 工作目录为 `/app`，由非 root 用户运行，文件日志应使用可写的绝对路径和持久挂载，见 [logging.md](logging.md)。当前没有数据库或 Redis 配置。
