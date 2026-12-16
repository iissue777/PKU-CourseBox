"""超轻量原生 Win32 启动窗（Splash Screen）。

仅使用 Python 标准库 ctypes 调用 User32 / GDI32，零第三方依赖，
可在进程启动后约 20ms 内弹出燕园红风格卡片，在主 WebView2 窗口就绪后无缝关闭。
非 Windows 平台或任何异常均静默降级为空操作，绝不影响主流程。
"""

from __future__ import annotations

import os
import threading


class SplashHandle:
    """启动窗句柄，支持幂等、线程安全地关闭窗口。"""

    def __init__(self) -> None:
        self._hwnd: int = 0
        self._closed = threading.Event()
        self._ready = threading.Event()
        self._lock = threading.Lock()

    def _set_hwnd(self, hwnd: int) -> None:
        with self._lock:
            self._hwnd = hwnd
            already_closed = self._closed.is_set()
        self._ready.set()
        if already_closed and hwnd:
            self._post_close(hwnd)

    @staticmethod
    def _post_close(hwnd: int) -> None:
        if os.name != "nt" or not hwnd:
            return
        try:
            import ctypes
            from ctypes import wintypes

            user32 = ctypes.windll.user32
            user32.PostMessageW.argtypes = [
                wintypes.HWND,
                wintypes.UINT,
                wintypes.WPARAM,
                wintypes.LPARAM,
            ]
            user32.PostMessageW.restype = wintypes.BOOL
            WM_CLOSE = 0x0010
            user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
        except Exception:
            pass

    def close(self) -> None:
        """安全关闭启动窗（可从任意线程多次调用）。"""
        with self._lock:
            if self._closed.is_set():
                return
            self._closed.set()
            hwnd = self._hwnd
        if hwnd:
            self._post_close(hwnd)


def _run_win32_splash(handle: SplashHandle, title: str, subtitle: str) -> None:
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        gdi32 = ctypes.windll.gdi32
        kernel32 = ctypes.windll.kernel32

        # 显式声明 64 位安全的签名，防止指针截断
        LRESULT = ctypes.c_ssize_t
        WNDPROC = ctypes.WINFUNCTYPE(
            LRESULT,
            wintypes.HWND,
            wintypes.UINT,
            wintypes.WPARAM,
            wintypes.LPARAM,
        )

        class WNDCLASSEXW(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.UINT),
                ("style", wintypes.UINT),
                ("lpfnWndProc", WNDPROC),
                ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int),
                ("hInstance", wintypes.HINSTANCE),
                ("hIcon", wintypes.HICON),
                ("hCursor", wintypes.HANDLE),
                ("hbrBackground", wintypes.HBRUSH),
                ("lpszMenuName", wintypes.LPCWSTR),
                ("lpszClassName", wintypes.LPCWSTR),
                ("hIconSm", wintypes.HICON),
            ]

        class PAINTSTRUCT(ctypes.Structure):
            _fields_ = [
                ("hdc", wintypes.HDC),
                ("fErase", wintypes.BOOL),
                ("rcPaint", wintypes.RECT),
                ("fRestore", wintypes.BOOL),
                ("fIncUpdate", wintypes.BOOL),
                ("rgbReserved", ctypes.c_byte * 32),
            ]

        user32.DefWindowProcW.argtypes = [
            wintypes.HWND,
            wintypes.UINT,
            wintypes.WPARAM,
            wintypes.LPARAM,
        ]
        user32.DefWindowProcW.restype = LRESULT
        user32.RegisterClassExW.argtypes = [ctypes.POINTER(WNDCLASSEXW)]
        user32.RegisterClassExW.restype = wintypes.ATOM
        user32.CreateWindowExW.argtypes = [
            wintypes.DWORD,
            wintypes.LPCWSTR,
            wintypes.LPCWSTR,
            wintypes.DWORD,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.HWND,
            wintypes.HMENU,
            wintypes.HINSTANCE,
            wintypes.LPVOID,
        ]
        user32.CreateWindowExW.restype = wintypes.HWND
        user32.BeginPaint.argtypes = [wintypes.HWND, ctypes.POINTER(PAINTSTRUCT)]
        user32.BeginPaint.restype = wintypes.HDC
        user32.EndPaint.argtypes = [wintypes.HWND, ctypes.POINTER(PAINTSTRUCT)]
        user32.EndPaint.restype = wintypes.BOOL
        user32.FillRect.argtypes = [wintypes.HDC, ctypes.POINTER(wintypes.RECT), wintypes.HBRUSH]
        user32.FillRect.restype = ctypes.c_int
        user32.FrameRect.argtypes = [wintypes.HDC, ctypes.POINTER(wintypes.RECT), wintypes.HBRUSH]
        user32.FrameRect.restype = ctypes.c_int
        user32.DrawTextW.argtypes = [
            wintypes.HDC,
            wintypes.LPCWSTR,
            ctypes.c_int,
            ctypes.POINTER(wintypes.RECT),
            wintypes.UINT,
        ]
        user32.DrawTextW.restype = ctypes.c_int
        user32.GetMessageW.argtypes = [
            ctypes.POINTER(wintypes.MSG),
            wintypes.HWND,
            wintypes.UINT,
            wintypes.UINT,
        ]
        user32.GetMessageW.restype = wintypes.BOOL
        user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
        user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
        user32.DispatchMessageW.restype = LRESULT
        user32.DestroyWindow.argtypes = [wintypes.HWND]
        user32.DestroyWindow.restype = wintypes.BOOL
        user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.UpdateWindow.argtypes = [wintypes.HWND]
        user32.LoadCursorW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR]
        user32.LoadCursorW.restype = wintypes.HANDLE
        kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        kernel32.GetModuleHandleW.restype = wintypes.HMODULE

        gdi32.CreateSolidBrush.argtypes = [wintypes.COLORREF]
        gdi32.CreateSolidBrush.restype = wintypes.HBRUSH
        gdi32.CreateFontW.argtypes = [
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.LPCWSTR,
        ]
        gdi32.CreateFontW.restype = wintypes.HFONT
        gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
        gdi32.SelectObject.restype = wintypes.HGDIOBJ
        gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
        gdi32.SetBkMode.argtypes = [wintypes.HDC, ctypes.c_int]
        gdi32.SetTextColor.argtypes = [wintypes.HDC, wintypes.COLORREF]

        # 颜色定义（Win32 COLORREF 为 0x00BBGGRR）
        COLOR_BG = 0x00F2F5F6        # #F6F5F2 暖灰纸感
        COLOR_PKU_RED = 0x0014009B   # #9B0014 燕园红
        COLOR_BORDER = 0x00D8DDD8    # 浅灰描边
        COLOR_TEXT = 0x0024201E      # 深墨文字
        COLOR_SUBTEXT = 0x006E6862   # 次级灰文字

        bg_brush = gdi32.CreateSolidBrush(COLOR_BG)
        red_brush = gdi32.CreateSolidBrush(COLOR_PKU_RED)
        border_brush = gdi32.CreateSolidBrush(COLOR_BORDER)

        font_title = gdi32.CreateFontW(
            -22, 0, 0, 0, 700, 0, 0, 0, 1, 0, 0, 5, 0, "Microsoft YaHei UI"
        )
        font_sub = gdi32.CreateFontW(
            -13, 0, 0, 0, 400, 0, 0, 0, 1, 0, 0, 5, 0, "Microsoft YaHei UI"
        )

        width, height = 380, 152
        WM_PAINT = 0x000F
        WM_CLOSE = 0x0010
        WM_DESTROY = 0x0002
        DT_CENTER = 0x0001
        DT_VCENTER = 0x0004
        DT_SINGLELINE = 0x0020
        TRANSPARENT = 1

        def wnd_proc(hwnd, msg, wparam, lparam):
            if msg == WM_PAINT:
                ps = PAINTSTRUCT()
                hdc = user32.BeginPaint(hwnd, ctypes.byref(ps))
                try:
                    full_rc = wintypes.RECT(0, 0, width, height)
                    user32.FillRect(hdc, ctypes.byref(full_rc), bg_brush)

                    # 顶部燕园红装饰条
                    bar_rc = wintypes.RECT(0, 0, width, 6)
                    user32.FillRect(hdc, ctypes.byref(bar_rc), red_brush)

                    # 细腻外框
                    user32.FrameRect(hdc, ctypes.byref(full_rc), border_brush)

                    gdi32.SetBkMode(hdc, TRANSPARENT)

                    # 主标题
                    old_font = gdi32.SelectObject(hdc, font_title)
                    gdi32.SetTextColor(hdc, COLOR_TEXT)
                    title_rc = wintypes.RECT(20, 38, width - 20, 78)
                    user32.DrawTextW(
                        hdc, title, -1, ctypes.byref(title_rc),
                        DT_CENTER | DT_VCENTER | DT_SINGLELINE,
                    )

                    # 副标题
                    gdi32.SelectObject(hdc, font_sub)
                    gdi32.SetTextColor(hdc, COLOR_SUBTEXT)
                    sub_rc = wintypes.RECT(20, 86, width - 20, 118)
                    user32.DrawTextW(
                        hdc, subtitle, -1, ctypes.byref(sub_rc),
                        DT_CENTER | DT_VCENTER | DT_SINGLELINE,
                    )
                    gdi32.SelectObject(hdc, old_font)
                finally:
                    user32.EndPaint(hwnd, ctypes.byref(ps))
                return 0
            if msg == WM_CLOSE:
                user32.DestroyWindow(hwnd)
                return 0
            if msg == WM_DESTROY:
                user32.PostQuitMessage(0)
                return 0
            return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

        wnd_proc_cb = WNDPROC(wnd_proc)
        hinstance = kernel32.GetModuleHandleW(None)
        class_name = f"PKUCourseBoxSplash_{os.getpid()}"

        wc = WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
        wc.style = 0x0002 | 0x0001  # CS_HREDRAW | CS_VREDRAW
        wc.lpfnWndProc = wnd_proc_cb
        wc.hInstance = hinstance
        wc.hCursor = user32.LoadCursorW(None, ctypes.cast(32512, wintypes.LPCWSTR))
        wc.hbrBackground = bg_brush
        wc.lpszClassName = class_name

        user32.RegisterClassExW(ctypes.byref(wc))

        screen_w = user32.GetSystemMetrics(0)
        screen_h = user32.GetSystemMetrics(1)
        pos_x = max(0, (screen_w - width) // 2)
        pos_y = max(0, (screen_h - height) // 2)

        WS_POPUP = 0x80000000
        WS_VISIBLE = 0x10000000
        WS_EX_TOPMOST = 0x00000008
        WS_EX_TOOLWINDOW = 0x00000080

        hwnd = user32.CreateWindowExW(
            WS_EX_TOPMOST | WS_EX_TOOLWINDOW,
            class_name,
            title,
            WS_POPUP | WS_VISIBLE,
            pos_x,
            pos_y,
            width,
            height,
            None,
            None,
            hinstance,
            None,
        )
        handle._set_hwnd(int(hwnd or 0))
        if not hwnd:
            return

        user32.ShowWindow(hwnd, 5)  # SW_SHOW
        user32.UpdateWindow(hwnd)

        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

        gdi32.DeleteObject(bg_brush)
        gdi32.DeleteObject(red_brush)
        gdi32.DeleteObject(border_brush)
        gdi32.DeleteObject(font_title)
        gdi32.DeleteObject(font_sub)
    except Exception:
        handle._ready.set()


def show_splash(
    title: str = "燕园课匣 · PKU-CourseBox",
    subtitle: str = "正在快速启动本地服务与界面…",
) -> SplashHandle:
    """在后台线程瞬时弹出轻量启动窗，立即返回关闭句柄。"""
    handle = SplashHandle()
    if os.name != "nt":
        return handle
    t = threading.Thread(
        target=_run_win32_splash,
        args=(handle, title, subtitle),
        name="pku-splash",
        daemon=True,
    )
    t.start()
    return handle
