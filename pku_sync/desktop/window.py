"""启动 PyWebView 桌面主窗口，并提供内置 IAAA 登录窗口自动提取 Cookie 的能力。"""

from __future__ import annotations

import socket
import threading
import time
from typing import TYPE_CHECKING
from urllib.parse import urlparse

if TYPE_CHECKING:
    from pku_sync.desktop.splash import SplashHandle


def _pick_available_port(preferred_port: int) -> int:
    """优先使用配置端口；若被占用则自动分配一个空闲本地端口。

    使用 socket.bind() 直接探测，避免 Windows 上 connect_ex() 触发 2000ms TCP SYN 超时。
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            try:
                s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            except OSError:
                pass
        try:
            s.bind(("127.0.0.1", preferred_port))
            return preferred_port
        except OSError:
            pass

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class DesktopLauncher:
    """管理本地 FastAPI 服务线程与 PyWebView 主/登录窗口（并行冷启动）。"""

    def __init__(
        self,
        port: int = 18765,
        splash: SplashHandle | None = None,
    ) -> None:
        self.port = _pick_available_port(port)
        self.base_url = f"http://127.0.0.1:{self.port}"
        self._splash = splash
        self._login_window = None
        self._login_lock = threading.Lock()
        self._server_ready = threading.Event()
        self._server_error: BaseException | None = None
        self.runtime = None
        self.app = None

    def _start_server(self) -> None:
        try:
            import uvicorn

            from pku_sync.infra.ffmpeg_helper import check_ffmpeg_status
            from pku_sync.server.api import AppRuntime, create_app

            self.runtime = AppRuntime(
                desktop_mode=True,
                login_window_trigger=self.open_iaaa_login_window,
            )
            self.app = create_app(self.runtime)

            ready_event = self._server_ready
            ffmpeg_path = self.runtime.config_mgr.config.ffmpeg_path

            class _ReadyNotifyServer(uvicorn.Server):
                async def startup(self, sockets=None) -> None:  # type: ignore[override]
                    await super().startup(sockets=sockets)
                    ready_event.set()
                    # 服务监听就绪后立即在后台预热 FFmpeg 缓存，避免首屏 /api/status 同步卡顿
                    threading.Thread(
                        target=check_ffmpeg_status,
                        args=(ffmpeg_path,),
                        name="pku-ffmpeg-warmup",
                        daemon=True,
                    ).start()

            config = uvicorn.Config(
                self.app,
                host="127.0.0.1",
                port=self.port,
                log_level="warning",
                log_config=None,
            )
            server = _ReadyNotifyServer(config)
            server.run()
        except BaseException as exc:
            self._server_error = exc
            self._server_ready.set()

    def open_iaaa_login_window(self) -> None:
        """打开独立的内置 WebView 窗口让用户完成北大 IAAA 登录并自动提取会话 Cookie。"""
        import httpx
        import webview

        from pku_sync.providers.iaaa_auth import LOGIN_ENTRY_URL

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

    def _close_splash(self) -> None:
        if self._splash is not None:
            self._splash.close()

    def run(self) -> None:
        # 1. 立即启动后台服务线程（与主线程 PyWebView/CLR 初始化完全并行）
        server_thread = threading.Thread(
            target=self._start_server,
            name="pku-uvicorn",
            daemon=True,
        )
        server_thread.start()

        try:
            # 2. 主线程并行加载 PyWebView 与底层 EdgeChromium/WinForms
            import importlib
            import webview

            guilib = importlib.import_module("webview.guilib")
            guilib.initialize("edgechromium")

            # 3. 此时后台 FastAPI 通常已就绪，wait() 几乎零等待
            self._server_ready.wait(timeout=15.0)
            if self._server_error is not None:
                raise self._server_error

            main_win = webview.create_window(
                title="燕园课匣 · PKU-CourseBox",
                url=self.base_url,
                width=1200,
                height=800,
                min_size=(960, 640),
            )
            # 主窗口展示或页面加载完成后无缝关闭启动窗
            main_win.events.shown += self._close_splash
            main_win.events.loaded += self._close_splash
            webview.start(debug=False, gui="edgechromium")
        finally:
            self._close_splash()
