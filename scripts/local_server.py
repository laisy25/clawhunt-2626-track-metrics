"""起一个真 uvicorn（127.0.0.1 随机空闲端口）并把 app 挂上去，供演示与基准脚本复用。

注意：脚本自身打本地回环一律 `hf.trust_env=False`——机器上若有 HTTP_PROXY/NO_PROXY 配置，
httpx 会去走代理，回环请求就被吞掉。这是本机验证踩过的坑，这里写死。
"""

from __future__ import annotations

import socket
import threading
import time

import httpx
import uvicorn


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class LocalServer:
    def __init__(self, app, *, host: str = "127.0.0.1") -> None:
        self.port = free_port()
        self.base_url = f"http://{host}:{self.port}"
        self._config = uvicorn.Config(app, host=host, port=self.port, log_level="warning")
        self._server = uvicorn.Server(self._config)
        self._thread = threading.Thread(target=self._server.run, daemon=True)

    def __enter__(self) -> "LocalServer":
        self._thread.start()
        deadline = time.time() + 20
        while time.time() < deadline:
            try:
                with httpx.Client(trust_env=False, timeout=2.0) as client:
                    if client.get(f"{self.base_url}/healthz").status_code == 200:
                        return self
            except Exception:
                time.sleep(0.15)
        raise RuntimeError("uvicorn 未能在 20s 内起来")

    def __exit__(self, *exc_info) -> None:
        self._server.should_exit = True
        self._thread.join(timeout=10)

    def client(self, timeout: float = 30.0) -> httpx.Client:
        return httpx.Client(base_url=self.base_url, trust_env=False, timeout=timeout)
