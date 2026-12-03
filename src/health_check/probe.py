"""容器健康探针，使用与服务端相同的主机和端口配置。"""

from http.client import HTTPConnection

from utils.config import load_config


def check_health() -> None:
    """探测 /api/v1/health，失败时抛出异常，使容器健康检查返回非零退出码。"""
    settings = load_config()["app"]
    host = {"0.0.0.0": "127.0.0.1", "::": "::1"}.get(settings["host"], settings["host"])
    connection = HTTPConnection(host, settings["port"], timeout=3)
    try:
        connection.request("GET", "/api/v1/health")
        response = connection.getresponse()
        if response.status != 200:
            raise RuntimeError(f"健康检查失败：HTTP {response.status}")
    finally:
        connection.close()


if __name__ == "__main__":
    check_health()
