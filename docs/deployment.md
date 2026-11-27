# Linux / NAS 部署

## 构建与运行

在项目根目录执行，Dockerfile 位于 `docker/`，构建上下文必须是项目根目录：

```sh
docker build -f docker/Dockerfile -t redstinger:local .
docker run -d --name redstinger --restart unless-stopped -p 8000:8000 redstinger:local
```

默认访问 `http://<NAS地址>:8000/health`，预期 HTTP 200，业务码 `0`，`data.status` 为 `ok`。OpenAPI 文档位于 `/openapi.json`。

配置优先级是环境变量 > `/app/config.yaml`。镜像仅将仓库的 `config.example.yaml` 复制为默认配置，不包含开发机真实 `config.yaml`；默认预设 `APP_HOST=0.0.0.0`。自定义名称和端口可改用下面的启动命令：

```sh
docker run -d --name redstinger --restart unless-stopped \
  -e APP_NAME=redstinger-nas -e APP_PORT=9000 \
  -p 9000:9000 redstinger:local
```

Gunicorn 和健康探针都通过同一个加载器读取 `APP_HOST`、`APP_PORT`，不再固定端口。修改容器端口后必须同步调整 `-p` 右侧的容器端口；Dockerfile 的 `EXPOSE 8000` 仅描述默认端口。若更改主机地址，请保持它能接收所需的容器外连接。

也可用 Docker 的 `--env-file` 读取自行准备的环境文件，变量见 `.env.example`；应用本身不自动读取 `.env`。文件配置可用只读挂载覆盖 `/app/config.yaml`，环境变量仍优先。日志配置和挂载见 [配置说明](configuration.md) 与 [日志说明](logging.md)。

## 使用代理构建

先编辑 `scripts/build.sh` 顶部的 `PROXY_HOST` 常量，填写完整代理地址（协议、主机、端口），例如 `http://192.168.1.10:7890`。该地址仅为格式示例，须替换为构建环境能够访问的实际代理；默认留空，未填写时脚本会提示并退出。

```sh
sh scripts/build.sh
```

脚本自动定位项目根目录，以 `docker/Dockerfile` 构建 `redstinger:local`，通过 `--build-arg` 传入 `http_proxy`、`https_proxy`、`HTTP_PROXY`、`HTTPS_PROXY`。HTTP 和 HTTPS 流量共用 `PROXY_HOST`，构建失败时保留 Docker 的退出码。

这些是 Docker 预定义的代理参数，无需在 Dockerfile 中追加 ARG 或 ENV；它们用于构建步骤中的网络访问。拉取基础镜像使用的 Docker daemon/BuildKit 代理需要在构建主机另行配置，不能仅靠这些参数解决。参见 [Docker 构建代理参数](https://docs.docker.com/build/building/variables/#proxy-arguments)。

代理地址必须能从构建网络访问；常规桥接网络中 `127.0.0.1` 指向构建容器自身，不是 NAS 主机。脚本不改动 Docker 网络模式。

## 镜像与运行约定

基础镜像来自 Docker Hub 官方 `docker.io/library/python:3.13-slim`。通过 `python -m pip install --no-cache-dir uv==0.12.19` 安装固定版本 uv，再读取 `uv.lock` 安装生产依赖，不安装 pytest、Ruff。构建时新建 Linux 虚拟环境，不复制本机 `.venv`。

`.dockerignore` 仅放行 Dockerfile、Gunicorn 配置、依赖声明、README、config.example.yaml 和源码，并排除源码中的缓存、环境文件和日志。真实 `config.yaml` 不进入构建上下文。

容器以 UID 10001 的非 root 用户运行，工作目录为 `/app`，`PYTHONPATH=/app/src` 让 Gunicorn 配置、应用和健康探针共享源码导入路径。Gunicorn 使用 `/app/gunicorn.conf.py` 加载绑定配置，通过 `app:create_app()` 创建应用，默认监听 `0.0.0.0:8000`。访问和错误日志输出到标准输出/错误；Flask 内置开发服务器仅用于本地开发。

健康检查每 30 秒调用配置主机和端口的 `/health`；通配地址 `0.0.0.0`、`::` 分别转为 `127.0.0.1`、`::1`。HTTP 请求超时为 3 秒，Docker 检查超时为 5 秒，连续失败 3 次标记 unhealthy，启动宽限期 10 秒。检查只验证 HTTP 服务存活，unhealthy 状态不会自行触发 Docker 重启。

## 检查与停止

```sh
docker logs redstinger
docker inspect --format '{{.State.Health.Status}}' redstinger
docker stop redstinger
docker rm redstinger
```

停止时 Docker 将信号发送给 Gunicorn；容器不保存业务数据。后续接入 GTNH 或 Redis 时补充持久化及隔离验收方案。

## 验证范围

代理构建脚本已通过 Windows Git 自带 sh 的语法检查及替身命令验证，覆盖未填写代理时退出、含空格路径、代理参数和失败退出码传递；验证未调用真实 Docker。

已通过 Windows 本地测试验证配置合并、Gunicorn 绑定配置计算、健康探针参数及原有 Flask 接口。未在本机执行 Docker、WSL 或 Linux Gunicorn；镜像构建及实际端口映射需要在 Linux/NAS 验证。

基础 Python 镜像使用可更新的 3.13 标签；若要求镜像逐位可复现，需要额外固定镜像 digest。构建只拉取 Docker Hub 的 Python 镜像，安装 uv 和依赖仍需访问 Python 包索引。安装方式参考 [uv 官方 PyPI 安装说明](https://docs.astral.sh/uv/getting-started/installation/#pypi)。
