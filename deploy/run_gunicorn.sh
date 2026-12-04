#!/bin/sh
set -eu

PROJECT_ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
cd "${PROJECT_ROOT}"
export PYTHONPATH="${PROJECT_ROOT}/src${PYTHONPATH:+:${PYTHONPATH}}"

# 依赖由 uv sync 预先安装，启动时不修改生产虚拟环境。
exec uv run --locked --no-sync gunicorn \
    --config "${PROJECT_ROOT}/deploy/gunicorn.conf.py" \
    --access-logfile - \
    --error-logfile - \
    'app:create_app()'
