# 配置

配置由进程环境变量提供，`.env.example` 只是模板；应用不会自动读取 `.env` 文件。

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
