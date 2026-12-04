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
  enabled: true
  rcon_host: 127.0.0.1
  rcon_port: 25575
  rcon_password: ""
  rcon_timeout: 5

health_check:
  enabled: true
```

| 配置字段 | 环境变量 | 示例值 | 说明 |
| --- | --- | --- | --- |
| `app.name` | `APP_NAME` | `redstinger` | 非空白字符串，用于 Flask 应用名称和 OpenAPI 标题。 |
| `app.host` | `APP_HOST` | `127.0.0.1` | 不含空白的监听主机地址，本地入口和 Gunicorn 共用。IPv6 使用不带方括号的地址，如 `::`。 |
| `app.port` | `APP_PORT` | `8000` | 1 至 65535 的整数，本地入口、Gunicorn 和容器健康探针共用。 |
| `app.docs.enabled` | `APP_DOCS_ENABLED` | `true` | 同时控制 Swagger UI 页面和 OpenAPI JSON，关闭后两个文档地址返回 404，业务接口不受影响。 |
| `gtnh.enabled` | `GTNH_ENABLED` | `true` | 是否加载 GTNH 管理模块；关闭后不注册 RCON 接口或文档。 |
| `health_check.enabled` | `HEALTH_CHECK_ENABLED` | `true` | 是否加载健康检查模块；关闭后健康接口返回 404。 |
| `gtnh.rcon_host` | `GTNH_RCON_HOST` | `127.0.0.1` | RCON IPv4 地址或可解析为 IPv4 的主机名，不含空白。 |
| `gtnh.rcon_port` | `GTNH_RCON_PORT` | `25575` | RCON 端口，1 至 65535 的整数。 |
| `gtnh.rcon_password` | `GTNH_RCON_PASSWORD` | 空 | 原样使用的服务端密码；模块启用时空值使 RCON 调用返回 1001 / HTTP 503，不移除接口。 |
| `gtnh.rcon_timeout` | `GTNH_RCON_TIMEOUT` | `5` | 整次 RCON 连接、认证和命令操作的总秒数，正整数；同时作为 socket 超时值。 |

只覆盖已设置的环境变量，其余字段读取文件；参与校验的无效值会报错，不会悄悄回退。停用模块的业务字段和业务环境变量不参与校验。GTNH 模块启用时，`GTNH_RCON_PASSWORD` 允许空值并覆盖文件中的密码，此时 RCON 接口返回未配置错误。端口和 RCON 超时的环境变量以十进制整数解析，YAML 中必须使用整数，不能使用字符串或布尔值。

RCON 操作共用一个 gevent 总时限，连接、认证、等待命令回复均消耗同一预算，部分回复不会重置计时。读取或登录超时返回业务码 1004 / HTTP 504；白名单写命令发送后超时返回结果未知的 1007 / HTTP 502，先查询名单确认，不能自动重试。此配置不包含 HTTP 请求排队等额外耗时。

先覆盖环境变量再校验，因此环境变量能补齐文件中缺失的字段，或替换同字段的无效值。`app.name`、`app.host`、`app.port` 均必填；`app.docs.enabled`、`gtnh.enabled`、`health_check.enabled` 缺省为 `true`，缺少对应配置节也兼容旧配置。GTNH 启用时，缺失连接字段使用表中的默认值。

文件必须存在且内容为合法 YAML 映射；全局 `app`、根级未知字段以及 `app`、`app.docs`、`gtnh`、`health_check` 的映射结构始终校验，文件语法或映射结构错误不能由环境变量掩盖。启用模块拒绝未知业务字段；停用模块忽略所有业务字段及业务环境变量，包括无效的 `GTNH_RCON_PORT` 和未知模块业务字段，只返回 `{"enabled": false}`。开关 `enabled` 自身仍须有效，错误以 `ConfigError` 中止启动。无关环境变量不参与配置。

```python
from utils.config import load_config

settings = load_config()
app_name = settings["app"]["name"]
```

`app.docs.enabled`、`gtnh.enabled`、`health_check.enabled` 在 YAML 中必须使用布尔值 `true`/`false`，不能写成字符串或数字。对应环境变量 `APP_DOCS_ENABLED`、`GTNH_ENABLED`、`HEALTH_CHECK_ENABLED` 只接受大小写不敏感的 `true`/`false`；空值、额外空白、`1`/`0` 均报错，不回退到文件。合法环境值可以覆盖 YAML 中同一开关的错误值；缺少开关时默认开启。

设置 `gtnh.enabled: false` 会跳过 GTNH 模块导入、初始化和路由/hooks/OpenAPI 注册，接口返回 404。设置 `health_check.enabled: false` 同样移除健康检查接口；两个模块均关闭时应用仍可启动。`common`、`utils`、`clients` 是基础设施，不提供模块开关；`app.docs.enabled` 仅控制 Swagger UI 和 OpenAPI，保持独立。

GTNH 模块关闭和密码留空含义不同：关闭模块时接口不存在；模块开启但密码为空时接口及文档仍存在，RCON 请求返回未配置错误。Docker 中关闭健康模块时须使用 `--no-healthcheck`，否则独立探针会明确失败且不会发送 HTTP。

模块导入时不读取文件；每次调用重新读取文件及环境变量。运行中的应用不自动重载，修改配置后重启生效。日志实例名仍固定为 `redstinger`。

Windows PowerShell 覆盖示例：

```powershell
$env:APP_NAME = "redstinger-dev"
$env:APP_PORT = "9000"
uv run python src/app.py
```

Docker 只将 `config.example.yaml` 复制为镜像的 `/app/config.yaml`，不会打包开发机真实配置。镜像预设 `APP_HOST=0.0.0.0`，使默认发布端口可从容器外访问；需要更改主机时使用环境变量覆盖它。端口默认来自示例配置，设置 `APP_PORT` 后须同步调整端口映射。部署示例见 [deployment.md](deployment.md)。

## 生命周期驱动

`gtnh.control` 为可选子节，环境变量优先。父模块关闭时忽略整节。子开关关闭时仅校验该节为映射和开关值，跳过驱动参数。修改配置后重启服务。

| gtnh.control 字段 | 环境变量 | 默认值与要求 |
| --- | --- | --- |
| `enabled` | `GTNH_CONTROL_ENABLED` | `false`，布尔规则同模块开关 |
| `driver` | `GTNH_CONTROL_DRIVER` | `docker`，目前唯一驱动 |
| `engine_url` | `GTNH_CONTROL_ENGINE_URL` | `unix:///var/run/docker.sock` 或 `https://主机:端口` |
| `container_name` | `GTNH_CONTROL_CONTAINER_NAME` | 开启时必填，已有容器的准确名称 |
| `cert_dir` | `GTNH_CONTROL_CERT_DIR` | 本地 socket 留空，HTTPS 使用绝对目录，内含 ca.pem、cert.pem、key.pem |
| `timeout` | `GTNH_CONTROL_TIMEOUT` | `120` 秒，正整数，重启两步共用一个时限 |

不使用 Docker CLI 的当前上下文选择目标。容器的镜像、启动命令、挂载和重启策略由部署者预先配置。Engine 不可达时应用仍可启动，调用生命周期接口时才报告错误。

## 日志环境变量

日志配置由进程环境变量提供，保持现有规则：

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `LOG_LEVEL` | `INFO` | 日志最低级别：DEBUG、INFO、WARNING、ERROR、CRITICAL，大小写不敏感。无效值使启动失败。 |
| `LOG_DIR` | 空 | 空值仅输出控制台；非空时同时写 default.log 和 error.log。相对路径按进程工作目录解析，支持用户目录 ~，目录必须可创建且可写。 |

`.env.example` 列出所有应用、GTNH、健康模块和日志环境变量，但应用不会自动读取 `.env`。可在启动前设置进程环境变量，或给 Docker 使用 `--env-file`。

不需要文件日志时，将 `LOG_DIR` 留空或移除该变量。Docker 工作目录为 `/app`，由非 root 用户运行，文件日志应使用可写的绝对路径和持久挂载，见 [logging.md](logging.md)。当前没有数据库或 Redis 配置。
