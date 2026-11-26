# 配置

## 应用配置

`utils/config.py` 的 `load_config()` 读取项目根目录 `config.yaml`，返回嵌套字典。路径根据模块源码位置确定，不受当前工作目录影响。

```yaml
app:
  name: redstinger
  host: 127.0.0.1
  port: 8000
```

| 字段 | 初始值 | 说明 |
| --- | --- | --- |
| `app.name` | `redstinger` | 非空白字符串，用于 Flask 应用名称和 OpenAPI 标题。 |
| `app.host` | `127.0.0.1` | 不含空白的字符串，作为 `python src/app.py` 的监听主机地址。 |
| `app.port` | `8000` | 1 至 65535 的整数，作为 `python src/app.py` 的监听端口。 |

三个字段均必填；初始值来自仓库中的配置文件，不是文件缺失时的回退值。端口不可写为字符串或布尔值。使用安全 YAML 加载和 Marshmallow 校验，缺失文件、语法错误、无效字段或未知字段会抛出 `ConfigError` 并中止启动。

```python
from utils.config import load_config

settings = load_config()
app_name = settings["app"]["name"]
```

模块导入时不读取文件，每次调用 `load_config()` 重新读取；应用在启动时加载一次，修改配置后需要重启，不支持热更新或环境变量覆盖这三个字段。日志实例名仍为固定的 `redstinger`。

Docker 镜像包含 `/app/config.yaml`。容器使用 Gunicorn，监听地址由 Dockerfile 中的 `--bind 0.0.0.0:8000` 指定，因此 `app.host`、`app.port` 只控制本地 Python 启动入口，容器中的 `app.name` 仍会生效。

## 日志环境变量

日志配置由进程环境变量提供，`.env.example` 只是模板；应用不会自动读取 `.env` 文件。

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `LOG_LEVEL` | `INFO` | 日志最低级别：DEBUG、INFO、WARNING、ERROR、CRITICAL，大小写不敏感。无效值使启动失败。 |
| `LOG_DIR` | 空 | 空值仅输出控制台；非空时同时写 default.log 和 error.log。相对路径按进程工作目录解析，支持用户目录 ~，目录必须可创建且可写。 |

Windows PowerShell 示例：

```powershell
$env:LOG_LEVEL = "DEBUG"
$env:LOG_DIR = "logs"
uv run python src/app.py
```

不需要文件日志时，将 `LOG_DIR` 留空或移除该变量。Docker 的工作目录是 `/app`，由非 root 用户运行，启用文件日志应指定可写的绝对路径并挂载持久目录，见 [logging.md](logging.md)。

该项目目前没有数据库、Redis 或 GTNH 连接配置。
