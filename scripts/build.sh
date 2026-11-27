#!/bin/sh
set -eu

# 填写构建环境可访问的代理完整地址，包含协议和端口。
# 例如：http://192.168.1.10:7890；HTTP 和 HTTPS 请求共用该代理。
readonly PROXY_HOST=""

if [ -z "${PROXY_HOST}" ]; then
    printf '%s\n' '请先填写 scripts/build.sh 中的 PROXY_HOST（包含协议和端口）。' >&2
    exit 1
fi

PROJECT_ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)

exec docker build \
    --file "${PROJECT_ROOT}/docker/Dockerfile" \
    --tag redstinger:local \
    --build-arg "http_proxy=${PROXY_HOST}" \
    --build-arg "https_proxy=${PROXY_HOST}" \
    --build-arg "HTTP_PROXY=${PROXY_HOST}" \
    --build-arg "HTTPS_PROXY=${PROXY_HOST}" \
    "${PROJECT_ROOT}"
