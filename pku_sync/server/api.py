"""FastAPI 后端服务：REST API、WebSocket 实时状态广播与前端静态托管。"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from pku_sync import __version__
from pku_sync.config import ConfigManager
from pku_sync.engine.scheduler import SyncScheduler
from pku_sync.infra.ffmpeg_helper import check_ffmpeg_status
from pku_sync.infra.http_client import PkuHttpClient, SessionExpiredError
from pku_sync.providers.base import CourseInfo
from pku_sync.providers.iaaa_auth import IaaaAuthProvider
from pku_sync.storage.db import SyncDatabase


def _resolve_web_dir() -> Path:
    """兼容源码运行与 PyInstaller 打包后的前端静态目录定位。"""
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS) / "web"  # type: ignore[attr-defined]
    return Path(__file__).resolve().parents[2] / "web"


class CookiePayload(BaseModel):
    cookie_header: str | None = None
    cookies: dict[str, str] | None = None


class SelectCoursePayload(BaseModel):
    selected: bool


class SyncStartPayload(BaseModel):
    course_ids: list[str] | None = None
    sync_courseware: bool = True
    sync_videos: bool = True
    video_download_mode: str | None = None


class DownloadItemsPayload(BaseModel):
    item_keys: list[str]
    video_download_mode: str | None = None


class ConfigUpdatePayload(BaseModel):
    download_root: str | None = None
    max_file_concurrency: int | None = None
    max_video_concurrency: int | None = None
    hls_segment_concurrency: int | None = None
    request_interval_ms: int | None = None
    video_download_mode: str | None = None
    extract_mp3: bool | None = None
    generate_readme_index: bool | None = None
    skip_existing: bool | None = None
    ffmpeg_path: str | None = None


class AppRuntime:
    """聚合应用全部运行时组件。"""

    def __init__(
        self,
        config_path: Path | None = None,
        db_path: Path | None = None,
        desktop_mode: bool = False,
        login_window_trigger: Callable[[], None] | None = None,
    ) -> None:
        self.config_mgr = ConfigManager(config_path)
        self.db = SyncDatabase(db_path)
        self.http = PkuHttpClient(
            request_interval_ms=self.config_mgr.config.request_interval_ms
        )
        self.auth = IaaaAuthProvider(self.http)
        self.scheduler = SyncScheduler(self.config_mgr, self.db, self.http)
        self.desktop_mode = desktop_mode
        self.login_window_trigger = login_window_trigger


def create_app(runtime: AppRuntime | None = None) -> FastAPI:
    rt = runtime or AppRuntime()
    app = FastAPI(title="PKU Course Sync", version=__version__)
    app.state.runtime = rt

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.get("/api/status")
    async def get_status() -> dict[str, Any]:
        return {
            "version": __version__,
            "desktop_mode": rt.desktop_mode,
            "authenticated": rt.auth.authenticated,
            "username": rt.auth.username,
            "ffmpeg": check_ffmpeg_status(rt.config_mgr.config.ffmpeg_path),
            "stats": rt.db.get_stats(),
            "queue_paused": rt.scheduler.is_paused(),
        }

    @app.post("/api/auth/open-login")
    async def open_login_window() -> dict[str, Any]:
        if rt.login_window_trigger is not None:
            rt.login_window_trigger()
            return {"ok": True, "mode": "webview", "message": "已唤起内置 IAAA 登录窗口"}
        return {
            "ok": False,
            "mode": "manual",
            "message": "当前为浏览器模式，请使用手动粘贴 Cookie 登录，或以桌面窗口模式启动。",
        }

    @app.post("/api/auth/cookie")
    async def set_auth_cookie(payload: CookiePayload) -> dict[str, Any]:
        if payload.cookies:
            rt.http.set_cookies(payload.cookies)
        elif payload.cookie_header:
            rt.http.set_cookie_header(payload.cookie_header)
        else:
            raise HTTPException(status_code=400, detail="请提供有效的 Cookie 内容")

        result = await rt.auth.verify_session()
        if result["authenticated"]:
            rt.scheduler.log("info", f"登录校验成功，当前用户：{result['username']}")
            if rt.scheduler.is_paused():
                rt.scheduler.resume_all()
        else:
            rt.scheduler.log("warn", f"Cookie 校验未通过：{result['message']}")
        return result

    @app.post("/api/auth/verify")
    async def verify_auth() -> dict[str, Any]:
        return await rt.auth.verify_session()

    @app.post("/api/auth/logout")
    async def logout() -> dict[str, Any]:
        rt.auth.logout()
        rt.scheduler.log("info", "已退出当前教学网会话")
        return {"ok": True}

    @app.get("/api/courses")
    async def list_courses() -> dict[str, Any]:
        return {"courses": rt.db.list_courses()}

    @app.post("/api/courses/refresh")
    async def refresh_courses() -> dict[str, Any]:
        if not rt.http.has_cookies():
            raise HTTPException(status_code=401, detail="请先登录北京大学教学网")
        try:
            courses = await rt.scheduler.bb_provider.fetch_courses()
        except SessionExpiredError as exc:
            rt.auth.authenticated = False
            raise HTTPException(status_code=401, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"拉取课程列表失败：{exc}") from exc

        for c in courses:
            rt.db.upsert_course(c.course_id, c.name, c.term, c.url)
        rt.scheduler.log("info", f"已从教学网刷新 {len(courses)} 门课程")
        return {"count": len(courses), "courses": rt.db.list_courses()}

    @app.post("/api/courses/{course_id}/select")
    async def select_course(course_id: str, payload: SelectCoursePayload) -> dict[str, Any]:
        rt.db.set_course_selected(course_id, payload.selected)
        return {"ok": True, "course_id": course_id, "selected": payload.selected}

    def _get_course_or_404(course_id: str) -> CourseInfo:
        for r in rt.db.list_courses():
            if r["course_id"] == course_id:
                return CourseInfo(
                    course_id=r["course_id"],
                    name=r["name"],
                    term=r["term"],
                    url=r["url"],
                    selected=bool(r.get("selected")),
                    last_synced_at=r.get("last_synced_at"),
                )
        raise HTTPException(status_code=404, detail="未找到对应课程，请先刷新课程列表")

    @app.get("/api/courses/{course_id}/resources")
    async def get_course_resources(course_id: str) -> dict[str, Any]:
        _get_course_or_404(course_id)
        return rt.scheduler.get_cached_course_resources(course_id)

    @app.post("/api/courses/{course_id}/scan")
    async def scan_course_resources(course_id: str) -> dict[str, Any]:
        if not rt.http.has_cookies():
            raise HTTPException(status_code=401, detail="请先登录北京大学教学网")
        course = _get_course_or_404(course_id)
        try:
            return await rt.scheduler.scan_course_resources(course)
        except SessionExpiredError as exc:
            rt.auth.authenticated = False
            raise HTTPException(status_code=401, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"扫描课程资源失败：{exc}") from exc

    @app.post("/api/courses/{course_id}/download-items")
    async def download_course_items(
        course_id: str, payload: DownloadItemsPayload
    ) -> dict[str, Any]:
        if not rt.http.has_cookies():
            raise HTTPException(status_code=401, detail="请先登录北京大学教学网")
        if not payload.item_keys:
            raise HTTPException(status_code=400, detail="请至少选择一个课件或视频")
        course = _get_course_or_404(course_id)
        summary = await rt.scheduler.enqueue_selected_items(
            course,
            payload.item_keys,
            video_mode=payload.video_download_mode,
        )
        return {"ok": True, **summary}

    @app.post("/api/sync/start")
    async def start_sync(payload: SyncStartPayload) -> dict[str, Any]:
        if not rt.http.has_cookies():
            raise HTTPException(status_code=401, detail="请先登录北京大学教学网")

        all_courses = rt.db.list_courses()
        if payload.course_ids:
            id_set = set(payload.course_ids)
            selected_rows = [c for c in all_courses if c["course_id"] in id_set]
        else:
            selected_rows = [c for c in all_courses if c.get("selected")]

        if not selected_rows:
            raise HTTPException(status_code=400, detail="请先勾选至少一门需要同步的课程")

        courses = [
            CourseInfo(
                course_id=r["course_id"],
                name=r["name"],
                term=r["term"],
                url=r["url"],
                selected=bool(r.get("selected")),
            )
            for r in selected_rows
        ]
        summary = await rt.scheduler.scan_and_sync_courses(
            courses,
            sync_courseware=payload.sync_courseware,
            sync_videos=payload.sync_videos,
            video_mode=payload.video_download_mode,
        )
        return {"ok": True, **summary}

    @app.get("/api/tasks")
    async def get_tasks() -> dict[str, Any]:
        return {
            "tasks": rt.scheduler.list_tasks(),
            "paused": rt.scheduler.is_paused(),
        }

    @app.post("/api/tasks/pause")
    async def pause_tasks() -> dict[str, Any]:
        rt.scheduler.pause_all()
        return {"ok": True}

    @app.post("/api/tasks/resume")
    async def resume_tasks() -> dict[str, Any]:
        rt.scheduler.resume_all()
        return {"ok": True}

    @app.post("/api/tasks/retry-failed")
    async def retry_failed() -> dict[str, Any]:
        cnt = await rt.scheduler.retry_failed()
        return {"ok": True, "retried": cnt}

    @app.post("/api/tasks/clear-finished")
    async def clear_finished() -> dict[str, Any]:
        cnt = rt.scheduler.clear_finished()
        return {"ok": True, "cleared": cnt}

    @app.post("/api/tasks/{task_id}/cancel")
    async def cancel_task(task_id: str) -> dict[str, Any]:
        ok = rt.scheduler.cancel_task(task_id)
        return {"ok": ok}

    @app.get("/api/logs")
    async def get_logs() -> dict[str, Any]:
        return {"logs": rt.scheduler.get_logs()}

    @app.get("/api/config")
    async def get_config() -> dict[str, Any]:
        return rt.config_mgr.config.model_dump()

    @app.put("/api/config")
    async def update_config(payload: ConfigUpdatePayload) -> dict[str, Any]:
        updated = rt.config_mgr.update(payload.model_dump(exclude_none=True))
        rt.http.rate_limiter.set_interval_ms(updated.request_interval_ms)
        rt.scheduler.log("info", "已保存最新应用配置")
        return updated.model_dump()

    @app.post("/api/system/open-folder")
    async def open_download_folder() -> dict[str, Any]:
        target = Path(rt.config_mgr.config.download_root)
        target.mkdir(parents=True, exist_ok=True)
        try:
            if os.name == "nt":
                os.startfile(str(target))  # type: ignore[attr-defined]
            elif sys.platform == "darwin":
                subprocess.Popen(["open", str(target)])
            else:
                subprocess.Popen(["xdg-open", str(target)])
            return {"ok": True, "path": str(target)}
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"打开目录失败：{exc}") from exc

    @app.websocket("/ws")
    async def websocket_endpoint(ws: WebSocket) -> None:
        await ws.accept()
        q = rt.scheduler.subscribe()
        try:
            while True:
                event = await q.get()
                await ws.send_json(event)
        except WebSocketDisconnect:
            pass
        except asyncio.CancelledError:
            pass
        finally:
            rt.scheduler.unsubscribe(q)

    # 托管前端静态文件
    web_dir = _resolve_web_dir()
    if web_dir.exists():
        app.mount("/static", StaticFiles(directory=str(web_dir)), name="static")

        @app.get("/")
        async def serve_index() -> FileResponse:
            return FileResponse(str(web_dir / "index.html"))

    return app
