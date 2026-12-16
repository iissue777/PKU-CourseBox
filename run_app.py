"""PKU Course Sync 统一启动入口。

用法：
  python run_app.py                  # 默认启动 PyWebView 原生桌面窗口
  python run_app.py --web            # 启动本地服务并在系统默认浏览器打开界面
  python run_app.py --cli --cookie "JSESSIONID=..."  # 命令行静默增量同步模式
"""

from __future__ import annotations

import argparse
import json
import sys
import threading
import time
from pathlib import Path

DEFAULT_SERVER_PORT = 18765


def _read_configured_port(config_path: Path | None = None) -> int:
    """用标准库 json 快速读取配置端口，避免桌面冷启动时提前触发 pydantic 导入。"""
    path = config_path or (Path.home() / ".pku_course_sync" / "config.json")
    if path.is_file():
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            port = int(raw.get("server_port", DEFAULT_SERVER_PORT))
            if 1024 <= port <= 65535:
                return port
        except Exception:
            pass
    return DEFAULT_SERVER_PORT


async def _run_cli_sync(cookie_header: str, sync_courseware: bool, sync_videos: bool) -> int:
    import asyncio

    from pku_sync.server.api import AppRuntime

    rt = AppRuntime(desktop_mode=False)
    rt.http.set_cookie_header(cookie_header)
    auth_res = await rt.auth.verify_session()
    if not auth_res["authenticated"]:
        print(f"[错误] 会话校验失败：{auth_res['message']}")
        return 1

    print(f"[信息] 登录成功：{auth_res['username']}")
    courses = await rt.scheduler.bb_provider.fetch_courses()
    for c in courses:
        rt.db.upsert_course(c.course_id, c.name, c.term, c.url)
    print(f"[信息] 发现 {len(courses)} 门已选课程，开始增量同步...")

    summary = await rt.scheduler.scan_and_sync_courses(
        courses,
        sync_courseware=sync_courseware,
        sync_videos=sync_videos,
    )
    print(f"[信息] 已入队：课件 {summary['queued_files']} 份，视频 {summary['queued_videos']} 节")

    # 等待所有后台任务执行完毕
    if rt.scheduler._worker_tasks:
        await asyncio.gather(*list(rt.scheduler._worker_tasks))

    stats = rt.db.get_stats()
    print(
        f"[完成] 累计归档课件 {stats['courseware_count']} 份、视频 {stats['video_count']} 节，"
        f"保存目录：{rt.config_mgr.config.download_root}"
    )
    await rt.http.close()
    return 0


def _ensure_stdio_for_windowed() -> None:
    """PyInstaller --windowed 模式下 sys.stdout/stderr 为 None，重定向至日志文件防止库调用 isatty/write 崩溃。"""
    if sys.stdout is None or sys.stderr is None:
        log_dir = Path.home() / ".pku_course_sync"
        log_dir.mkdir(parents=True, exist_ok=True)
        log_fp = open(log_dir / "runtime.log", "a", encoding="utf-8")
        if sys.stdout is None:
            sys.stdout = log_fp
        if sys.stderr is None:
            sys.stderr = log_fp


def main() -> None:
    _ensure_stdio_for_windowed()
    parser = argparse.ArgumentParser(description="PKU Course Sync - 北大教学网课件与视频同步工具")
    parser.add_argument("--web", action="store_true", help="使用本地浏览器打开 Web 界面")
    parser.add_argument("--cli", action="store_true", help="命令行静默增量同步模式")
    parser.add_argument("--cookie", type=str, default="", help="CLI 模式下传入的教学网 Cookie 字符串")
    parser.add_argument("--no-courseware", action="store_true", help="CLI 模式跳过课件同步")
    parser.add_argument("--no-videos", action="store_true", help="CLI 模式跳过视频同步")
    parser.add_argument("--port", type=int, default=0, help="指定本地服务端口（默认读取配置）")
    parser.add_argument("--no-splash", action="store_true", help="禁用桌面模式启动过渡窗")
    args = parser.parse_args()

    if args.cli:
        import asyncio

        if not args.cookie:
            print("CLI 模式必须通过 --cookie 传入有效会话 Cookie。")
            raise SystemExit(2)
        code = asyncio.run(
            _run_cli_sync(
                args.cookie,
                sync_courseware=not args.no_courseware,
                sync_videos=not args.no_videos,
            )
        )
        raise SystemExit(code)

    port = args.port or _read_configured_port()

    if args.web:
        import webbrowser

        import uvicorn

        from pku_sync.server.api import AppRuntime, create_app

        rt = AppRuntime(desktop_mode=False)
        app = create_app(rt)
        url = f"http://127.0.0.1:{port}"

        def _open_browser() -> None:
            time.sleep(0.4)
            webbrowser.open(url)

        threading.Thread(target=_open_browser, daemon=True).start()
        print(f"PKU Course Sync WebUI 已启动：{url}")
        uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning", log_config=None)
        return

    # 默认：PyWebView 原生桌面窗口模式（第一时间弹出超轻量 Win32 启动窗）
    splash = None
    if not args.no_splash:
        from pku_sync.desktop.splash import show_splash

        splash = show_splash()

    from pku_sync.desktop.window import DesktopLauncher

    launcher = DesktopLauncher(port=port, splash=splash)
    launcher.run()


if __name__ == "__main__":
    main()
