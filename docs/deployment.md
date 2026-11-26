# Linux / NAS 部署

## 构建与运行

在项目根目录执行，Dockerfile 位于 `docker/`，构建上下文必须是项目根目录：

```sh
docker build -f docker/Dockerfile -t redstinger:local .
docker run -d --name redstinger --restart unless-stopped -p 8000:8000 redstinger:local
```

访问 `http://<NAS地址>:8000/health`，预期 HTTP 200，业务码 `0`，`data.status` 为 `ok`。OpenAPI 文档位于 `/openapi.json`。镜像已包含 `/app/config.yaml`，用于应用名称及本地入口的主机、端口配置；容器监听仍由 Gunicorn 的 `--bind` 决定。默认无需额外挂载或外部服务；日志配置支持 `LOG_LEVEL` 和 `LOG_DIR`，见 [配置说明](configuration.md)。默认控制台输出，启用文件日志时的目录权限和挂载方式见 [日志说明](logging.md)。

基础镜像使用 Docker Hub 官方 `docker.io/library/python:3.13-slim`。通过 `python -m pip install --no-cache-dir uv==0.12.19` 安装固定版本 uv，再读取 `uv.lock` 安装生产依赖；不安装 pytest、Ruff。Linux 环境自动安装 Gunicorn，Windows 本地开发无需 Gunicorn。构建会新建 Linux 虚拟环境，不复制本机 `.venv`。

`.dockerignore` 使用白名单，仅允许 Dockerfile、依赖声明、README、config.yaml 与源代码进入构建上下文，并排除源码中的缓存、环境文件和日志。镜像只复制运行所需源码、应用配置与项目元数据。

容器以 UID 10001 的非 root 用户运行，Gunicorn 加载 `app:create_app()` 并监听 `0.0.0.0:8000`。访问日志和错误日志输出到标准输出/错误。Flask 内置开发服务器只用于本地开发。

容器内置健康检查，每 30 秒调用本机 `/health`，超时 5 秒，连续失败 3 次标记为 unhealthy，启动宽限期 10 秒。该检查只验证 HTTP 服务存活；Docker 的 unhealthy 状态不会自行触发重启。

## 检查与停止

```sh
docker logs redstinger
docker inspect --format '{{.State.Health.Status}}' redstinger
docker stop redstinger
docker rm redstinger
```

停止时 Docker 将信号发送给 Gunicorn；容器不保存业务数据。当前检查范围不包含真实 GTNH 或 Redis，后续模块接入时需要增加相应配置、数据持久化与隔离验收方案。

## 验证范围

已在 Windows 本地使用 Python 3.13 验证 Flask 接口、OpenAPI、统一响应和应用入口。未在本机执行 Docker 或 WSL，也未构建、运行该镜像；以上容器命令需由用户在 Linux/NAS 上验证。基础 Python 镜像使用可更新的 3.13 标签，依赖由锁文件固定；若要求镜像逐位可复现，需要另外固定镜像 digest。

构建只拉取 Docker Hub 的 Python 镜像，不依赖 uv 镜像或 GHCR；安装 uv 和项目依赖仍需访问 Python 包索引。安装方式参考 [uv 官方 PyPI 安装说明](https://docs.astral.sh/uv/getting-started/installation/#pypi)。
