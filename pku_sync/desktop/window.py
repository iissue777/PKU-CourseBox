"""启动 PyWebView 桌面主窗口，并提供内置 IAAA 登录窗口自动提取 Cookie 的能力。"""

from __future__ import annotations

import socket
import threading
import time
from urllib.parse import urlparse

import httpx
import uvicorn
import webview

from pku_sync.providers.iaaa_auth import LOGIN_ENTRY_URL
from pku_sync.server.api import AppRuntime, create_app


def _pick_available_port(preferred_port: int) -> int:
    """优先使用配置端口；若被占用则自动分配一个空闲本地端口。"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        if s.connect_ex(("127.0.0.1", preferred_port)) != 0:
            return preferred_port
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class DesktopLauncher:
    """管理本地 FastAPI 服务线程与 PyWebView 主/登录窗口。"""

    def __init__(self, port: int = 18765) -> None:
        self.port = _pick_available_port(port)
        self.base_url = f"http://127.0.0.1:{self.port}"
        self._login_window = None
        self._login_lock = threading.Lock()
        self.runtime = AppRuntime(
            desktop_mode=True,
            login_window_trigger=self.open_iaaa_login_window,
        )
        self.app = create_app(self.runtime)

    def _start_server(self) -> None:
        config = uvicorn.Config(
            self.app,
            host="127.0.0.1",
            port=self.port,
            log_level="warning",
            log_config=None,
        )
        server = uvicorn.Server(config)
        server.run()

    def open_iaaa_login_window(self) -> None:
        """打开独立的内置 WebView 窗口让用户完成北大 IAAA 登录并自动提取会话 Cookie。"""
        with self._login_lock:
            if self._login_window is not None:
                return
            self._login_window = webview.create_window(
                title="登录北京大学教学网（IAAA 统一身份认证）",
                url=LOGIN_ENTRY_URL,
                width=520,
                height=680,
                resizable=True,
            )

            def _watch_login(win) -> None:
                try:
                    while True:
                        time.sleep(0.8)
                        try:
                            current_url = win.get_current_url() or ""
                        except Exception:
                            break
                        parsed = urlparse(current_url)
                        # 登录完成并跳转回 course.pku.edu.cn 门户页
                        if (
                            parsed.netloc.lower() == "course.pku.edu.cn"
                            and "/webapps/portal/" in parsed.path
                        ):
                            cookies_dict = self._extract_cookies_from_window(win)
                            if cookies_dict:
                                try:
                                    with httpx.Client(trust_env=False, timeout=10.0) as client:
                                        client.post(
                                            f"{self.base_url}/api/auth/cookie",
                                            json={"cookies": cookies_dict},
                                        )
                                except Exception:
                                    pass
                                try:
                                    win.destroy()
                                except Exception:
                                    pass
                                break
                finally:
                    with self._login_lock:
                        self._login_window = None

            threading.Thread(
                target=_watch_login, args=(self._login_window,), daemon=True
            ).start()

    @staticmethod
    def _extract_cookies_from_window(win) -> dict[str, str]:
        """兼容 PyWebView get_cookies() 返回的 SimpleCookie 列表，提取键值字典。"""
        result: dict[str, str] = {}
        try:
            raw_cookies = win.get_cookies() or []
            for item in raw_cookies:
                if hasattr(item, "items"):
                    for name, morsel in item.items():
                        val = getattr(morsel, "value", str(morsel))
                        result[str(name)] = str(val)
        except Exception:
            pass
        return result

    def run(self) -> None:
        server_thread = threading.Thread(target=self._start_server, daemon=True)
        server_thread.start()

        # 等待本地 FastAPI 服务就绪（用纯 socket 探活，避免每次触发 /api/status）
        for _ in range(80):
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                if s.connect_ex(("127.0.0.1", self.port)) == 0:
                    break
            time.sleep(0.05)

        webview.create_window(
            title="燕园课匣 · PKU-CourseBox",
            url=self.base_url,
            width=1200,
            height=800,
            min_size=(960, 640),
        )
        webview.start(debug=False)
