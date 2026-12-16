"""全局任务调度器：并发控制、暂停/继续/取消、Session 过期自动暂停与实时进度推送。"""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from pku_sync.config import ConfigManager
from pku_sync.engine.file_downloader import FileDownloader, TaskCancelledError
from pku_sync.engine.hls_downloader import DrmProtectedError, VideoDownloader
from pku_sync.infra.http_client import PkuHttpClient, SessionExpiredError
from pku_sync.providers.base import CourseInfo, CoursewareItem, VideoItem
from pku_sync.providers.blackboard import BlackboardCoursewareProvider
from pku_sync.providers.video_hqy import HqyVideoProvider
from pku_sync.storage.db import SyncDatabase
from pku_sync.storage.index_generator import generate_course_readme
from pku_sync.storage.path_sanitizer import build_course_path


@dataclass
class DownloadTaskRecord:
    task_id: str
    item_key: str
    course_id: str
    course_name: str
    term: str
    item_type: str  # "courseware" | "video"
    title: str
    section_path: str
    status: str = "queued"  # queued | running | paused | completed | skipped | failed | cancelled
    progress: int = 0  # 0..100
    done_bytes: int = 0
    total_bytes: int = 0
    message: str = "等待中"
    local_path: str = ""
    mp3_path: str = ""
    video_mode: str = ""  # "mp4_only" | "mp3_only" | "both"
    payload: CoursewareItem | VideoItem | None = field(default=None, repr=False)
    updated_at: str = field(default_factory=lambda: datetime.now().strftime("%H:%M:%S"))

    def to_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "item_key": self.item_key,
            "course_id": self.course_id,
            "course_name": self.course_name,
            "term": self.term,
            "item_type": self.item_type,
            "title": self.title,
            "section_path": self.section_path,
            "status": self.status,
            "progress": self.progress,
            "done_bytes": self.done_bytes,
            "total_bytes": self.total_bytes,
            "message": self.message,
            "local_path": self.local_path,
            "mp3_path": self.mp3_path,
            "video_mode": self.video_mode,
            "updated_at": self.updated_at,
        }


class SyncScheduler:
    """核心任务调度与事件广播器。"""

    def __init__(
        self,
        config_mgr: ConfigManager,
        db: SyncDatabase,
        http: PkuHttpClient,
    ) -> None:
        self.config_mgr = config_mgr
        self.db = db
        self.http = http

        self.bb_provider = BlackboardCoursewareProvider(http)
        self.video_provider = HqyVideoProvider(http)
        self.file_dl = FileDownloader(http, db)
        self.video_dl = VideoDownloader(http, db)

        self.tasks: dict[str, DownloadTaskRecord] = {}
        self._pause_event = asyncio.Event()
        self._pause_event.set()
        self._cancel_events: dict[str, asyncio.Event] = {}
        self._subscribers: set[asyncio.Queue[dict[str, Any]]] = set()
        self._worker_tasks: set[asyncio.Task[Any]] = set()
        self._logs: list[dict[str, str]] = []
        self._session_expired_flag = False
        self._scanned_courseware: dict[str, list[CoursewareItem]] = {}
        self._scanned_videos: dict[str, list[VideoItem]] = {}
        self._item_index: dict[str, tuple[str, CoursewareItem | VideoItem]] = {}

    def subscribe(self) -> asyncio.Queue[dict[str, Any]]:
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=200)
        self._subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue[dict[str, Any]]) -> None:
        self._subscribers.discard(q)

    def _emit(self, event_type: str, data: Any) -> None:
        payload = {"type": event_type, "data": data}
        dead: list[asyncio.Queue[dict[str, Any]]] = []
        for q in self._subscribers:
            try:
                q.put_nowait(payload)
            except asyncio.QueueFull:
                try:
                    q.get_nowait()
                    q.put_nowait(payload)
                except Exception:
                    dead.append(q)
        for q in dead:
            self._subscribers.discard(q)

    def log(self, level: str, message: str) -> None:
        entry = {
            "time": datetime.now().strftime("%H:%M:%S"),
            "level": level,
            "message": message,
        }
        self._logs.append(entry)
        if len(self._logs) > 300:
            self._logs = self._logs[-300:]
        try:
            log_file = self.config_mgr.config_path.parent / "sync.log"
            with open(log_file, "a", encoding="utf-8") as fp:
                fp.write(f"[{entry['time']}] [{level.upper()}] {message}\n")
        except Exception:
            pass
        self._emit("log", entry)

    def get_logs(self) -> list[dict[str, str]]:
        return list(self._logs)

    def list_tasks(self) -> list[dict[str, Any]]:
        return [t.to_dict() for t in self.tasks.values()]

    def is_paused(self) -> bool:
        return not self._pause_event.is_set()

    def pause_all(self, reason: str = "用户暂停") -> None:
        self._pause_event.clear()
        for t in self.tasks.values():
            if t.status == "running":
                t.status = "paused"
                t.message = reason
                self._emit("task_update", t.to_dict())
        self.log("warn", f"队列已暂停：{reason}")
        self._emit("queue_state", {"paused": True, "session_expired": self._session_expired_flag})

    def resume_all(self) -> None:
        self._session_expired_flag = False
        self._pause_event.set()
        for t in self.tasks.values():
            if t.status == "paused":
                t.status = "running"
                t.message = "继续下载中"
                self._emit("task_update", t.to_dict())
        self.log("info", "队列已恢复运行")
        self._emit("queue_state", {"paused": False, "session_expired": False})

    def cancel_task(self, task_id: str) -> bool:
        ev = self._cancel_events.get(task_id)
        if ev:
            ev.set()
        rec = self.tasks.get(task_id)
        if rec and rec.status in ("queued", "running", "paused"):
            rec.status = "cancelled"
            rec.message = "已取消"
            self._emit("task_update", rec.to_dict())
            return True
        return False

    def clear_finished(self) -> int:
        to_remove = [
            tid
            for tid, rec in self.tasks.items()
            if rec.status in ("completed", "skipped", "cancelled")
        ]
        for tid in to_remove:
            self.tasks.pop(tid, None)
            self._cancel_events.pop(tid, None)
        self._emit("tasks_reset", self.list_tasks())
        return len(to_remove)

    async def scan_and_sync_courses(
        self,
        courses: list[CourseInfo],
        *,
        sync_courseware: bool = True,
        sync_videos: bool = True,
        video_mode: str | None = None,
    ) -> dict[str, int]:
        """扫描所选课程并派发课件与视频下载任务。"""
        queued_files = 0
        queued_videos = 0
        effective_mode = (
            video_mode
            if video_mode in ("mp4_only", "mp3_only", "both")
            else self.config_mgr.config.video_download_mode
        )

        self.log(
            "info",
            f"开始扫描 {len(courses)} 门课程（课件={sync_courseware}，视频={sync_videos}，视频模式={effective_mode}）...",
        )

        new_records: list[DownloadTaskRecord] = []
        for course in courses:
            try:
                content_menus, video_menus = await self.bb_provider.fetch_course_menus(course)
                self.log(
                    "info",
                    f"[{course.name}] 发现课件栏目 {len(content_menus)} 个，视频栏目 {len(video_menus)} 个",
                )

                if sync_courseware and content_menus:
                    cw_items = await self.bb_provider.fetch_courseware(course)
                    for item in cw_items:
                        rec = self._enqueue_item(item, "courseware")
                        if rec:
                            new_records.append(rec)
                            queued_files += 1

                if sync_videos:
                    v_items = await self.video_provider.fetch_course_videos(course, video_menus)
                    for v in v_items:
                        rec = self._enqueue_item(v, "video", video_mode=effective_mode)
                        if rec:
                            new_records.append(rec)
                            queued_videos += 1

            except SessionExpiredError as exc:
                self._handle_session_expired(str(exc))
                break
            except Exception as exc:
                self.log("error", f"扫描课程 [{course.name}] 失败：{exc}")

        if new_records:
            worker = asyncio.create_task(self._run_batch(new_records, courses))
            self._worker_tasks.add(worker)
            worker.add_done_callback(self._worker_tasks.discard)
        else:
            self.log("info", "扫描完成，未发现需要新增排队的资源。")

        return {"queued_files": queued_files, "queued_videos": queued_videos}

    async def retry_failed(self) -> int:
        """重试当前队列中所有失败的任务。"""
        failed_records = [
            r for r in self.tasks.values() if r.status == "failed" and r.payload is not None
        ]
        if not failed_records:
            return 0
        for rec in failed_records:
            rec.status = "queued"
            rec.progress = 0
            rec.message = "等待重试"
            self._cancel_events[rec.task_id] = asyncio.Event()
            self._emit("task_update", rec.to_dict())

        courses_map: dict[str, CourseInfo] = {}
        for r in failed_records:
            if r.course_id not in courses_map:
                courses_map[r.course_id] = CourseInfo(
                    course_id=r.course_id, name=r.course_name, term=r.term, url=""
                )

        worker = asyncio.create_task(
            self._run_batch(failed_records, list(courses_map.values()))
        )
        self._worker_tasks.add(worker)
        worker.add_done_callback(self._worker_tasks.discard)
        return len(failed_records)

    def _enqueue_item(
        self,
        item: CoursewareItem | VideoItem,
        item_type: str,
        *,
        video_mode: str = "",
    ) -> DownloadTaskRecord | None:
        # 避免同一 item_key 重复入队
        for existing in self.tasks.values():
            if existing.item_key == item.item_key and existing.status in (
                "queued",
                "running",
                "paused",
            ):
                return None

        task_id = uuid.uuid4().hex[:12]
        rec = DownloadTaskRecord(
            task_id=task_id,
            item_key=item.item_key,
            course_id=item.course_id,
            course_name=item.course_name,
            term=item.term,
            item_type=item_type,
            title=item.title,
            section_path=" / ".join(item.section_path),
            video_mode=video_mode if item_type == "video" else "",
            payload=item,
        )
        self.tasks[task_id] = rec
        self._cancel_events[task_id] = asyncio.Event()
        self._emit("task_update", rec.to_dict())
        return rec

    async def _run_batch(
        self,
        records: list[DownloadTaskRecord],
        courses: list[CourseInfo],
    ) -> None:
        cfg = self.config_mgr.config
        file_sem = asyncio.Semaphore(cfg.max_file_concurrency)
        video_sem = asyncio.Semaphore(cfg.max_video_concurrency)

        async def _execute_one(rec: DownloadTaskRecord) -> None:
            sem = file_sem if rec.item_type == "courseware" else video_sem
            cancel_ev = self._cancel_events.get(rec.task_id)

            async with sem:
                await self._pause_event.wait()
                if cancel_ev and cancel_ev.is_set():
                    rec.status = "cancelled"
                    rec.message = "已取消"
                    self._emit("task_update", rec.to_dict())
                    return

                rec.status = "running"
                rec.message = "开始下载"
                rec.updated_at = datetime.now().strftime("%H:%M:%S")
                self._emit("task_update", rec.to_dict())

                try:
                    if rec.item_type == "courseware" and isinstance(rec.payload, CoursewareItem):
                        def _on_file_prog(done: int, total: int, msg: str) -> None:
                            rec.done_bytes = done
                            rec.total_bytes = total
                            rec.progress = int(done * 100 / total) if total > 0 else 0
                            rec.message = msg
                            rec.updated_at = datetime.now().strftime("%H:%M:%S")
                            self._emit("task_update", rec.to_dict())

                        res = await self.file_dl.download(
                            rec.payload,
                            download_root=cfg.download_root,
                            skip_existing=cfg.skip_existing,
                            on_progress=_on_file_prog,
                            pause_event=self._pause_event,
                            cancel_event=cancel_ev,
                        )
                        rec.status = str(res["status"])
                        rec.progress = 100
                        rec.local_path = str(res.get("local_path") or "")
                        rec.message = "增量跳过" if rec.status == "skipped" else "下载完成"

                    elif rec.item_type == "video" and isinstance(rec.payload, VideoItem):
                        def _on_vid_prog(pct: int, _total: int, msg: str) -> None:
                            rec.progress = min(100, max(0, pct))
                            rec.message = msg
                            rec.updated_at = datetime.now().strftime("%H:%M:%S")
                            self._emit("task_update", rec.to_dict())

                        mode = (
                            rec.video_mode
                            if rec.video_mode in ("mp4_only", "mp3_only", "both")
                            else cfg.video_download_mode
                        )
                        res = await self.video_dl.download(
                            rec.payload,
                            download_root=cfg.download_root,
                            segment_concurrency=cfg.hls_segment_concurrency,
                            skip_existing=cfg.skip_existing,
                            extract_mp3=cfg.extract_mp3,
                            video_mode=mode,
                            custom_ffmpeg=cfg.ffmpeg_path,
                            video_provider=self.video_provider,
                            on_progress=_on_vid_prog,
                            pause_event=self._pause_event,
                            cancel_event=cancel_ev,
                        )
                        rec.status = str(res["status"])
                        rec.progress = 100
                        rec.local_path = str(res.get("local_path") or "")
                        rec.mp3_path = str(res.get("mp3_path") or "")
                        if rec.status == "skipped":
                            rec.message = "增量跳过"
                        elif mode == "mp3_only":
                            rec.message = "单个完整 MP3 合成完成"
                        elif mode == "both":
                            rec.message = "MP4 与单个完整 MP3 均已完成"
                        else:
                            rec.message = "视频封装完成"

                except TaskCancelledError:
                    rec.status = "cancelled"
                    rec.message = "已取消"
                except DrmProtectedError as exc:
                    rec.status = "skipped"
                    rec.message = str(exc)
                    self.log("warn", f"[{rec.title}] {exc}")
                except SessionExpiredError as exc:
                    rec.status = "paused"
                    rec.message = "会话已过期，等待重新登录"
                    self._handle_session_expired(str(exc))
                except Exception as exc:
                    rec.status = "failed"
                    rec.message = f"失败：{exc}"
                    self.log("error", f"[{rec.title}] 下载失败：{exc}")
                finally:
                    rec.updated_at = datetime.now().strftime("%H:%M:%S")
                    self._emit("task_update", rec.to_dict())

        await asyncio.gather(*(_execute_one(r) for r in records))

        # 为涉及的课程生成/刷新 README.md 索引
        if cfg.generate_readme_index:
            for course in courses:
                items = self.db.list_course_items(course.course_id)
                if items:
                    course_dir = build_course_path(
                        cfg.download_root, course.term, course.name, []
                    )
                    generate_course_readme(course_dir, course.name, course.term, items)
                    self.db.mark_course_synced(course.course_id)

        self.log("info", "本批次同步任务执行完毕。")
        self._emit("stats_update", self.db.get_stats())

    async def scan_course_resources(self, course: CourseInfo) -> dict[str, Any]:
        """扫描单门课程的全部课件与视频回放列表，并附带本地是否已下载状态。"""
        self.log("info", f"正在扫描课程 [{course.name}] 的课件与教学视频...")
        content_menus, video_menus = await self.bb_provider.fetch_course_menus(course)

        cw_items: list[CoursewareItem] = []
        if content_menus:
            cw_items = await self.bb_provider.fetch_courseware(course)

        v_items = await self.video_provider.fetch_course_videos(course, video_menus)

        self._scanned_courseware[course.course_id] = cw_items
        self._scanned_videos[course.course_id] = v_items
        for item in cw_items:
            self._item_index[item.item_key] = ("courseware", item)
        for v in v_items:
            self._item_index[v.item_key] = ("video", v)

        self.log(
            "info",
            f"[{course.name}] 扫描完成：课件 {len(cw_items)} 份，视频 {len(v_items)} 节",
        )
        return self.get_cached_course_resources(course.course_id)

    def get_cached_course_resources(self, course_id: str) -> dict[str, Any]:
        """返回已扫描缓存的课程资源列表，并实时附加本地同步状态。"""
        cw_list = []
        for item in self._scanned_courseware.get(course_id, []):
            rec = self.db.get_synced_item(item.item_key)
            downloaded = self.db.is_up_to_date(item.item_key)
            cw_list.append(
                {
                    **item.model_dump(),
                    "downloaded": downloaded,
                    "local_path": rec["local_path"] if (downloaded and rec) else "",
                }
            )

        from pathlib import Path

        v_list = []
        for v in self._scanned_videos.get(course_id, []):
            rec = self.db.get_synced_item(v.item_key)
            local_str = (rec.get("local_path") or "").strip() if rec else ""
            mp3_str = (rec.get("mp3_path") or "").strip() if rec else ""
            has_mp4 = bool(
                rec
                and rec.get("status") == "completed"
                and local_str
                and Path(local_str).is_file()
                and Path(local_str).stat().st_size > 0
            )
            has_mp3 = bool(
                rec
                and rec.get("status") == "completed"
                and mp3_str
                and Path(mp3_str).is_file()
                and Path(mp3_str).stat().st_size > 0
            )
            downloaded = has_mp4 or has_mp3
            v_list.append(
                {
                    **v.model_dump(),
                    "downloaded": downloaded,
                    "has_mp4": has_mp4,
                    "has_mp3": has_mp3,
                    "local_path": local_str if has_mp4 else "",
                    "mp3_path": mp3_str if has_mp3 else "",
                }
            )

        return {
            "course_id": course_id,
            "scanned": course_id in self._scanned_courseware or course_id in self._scanned_videos,
            "courseware": cw_list,
            "videos": v_list,
        }

    async def enqueue_selected_items(
        self,
        course: CourseInfo,
        item_keys: list[str],
        *,
        video_mode: str | None = None,
    ) -> dict[str, int]:
        """将用户勾选的指定课件或视频（单选或批量多选）加入下载队列。"""
        new_records: list[DownloadTaskRecord] = []
        queued_files = 0
        queued_videos = 0
        effective_mode = (
            video_mode
            if video_mode in ("mp4_only", "mp3_only", "both")
            else self.config_mgr.config.video_download_mode
        )

        for key in item_keys:
            entry = self._item_index.get(key)
            if not entry:
                continue
            item_type, payload = entry
            rec = self._enqueue_item(
                payload,
                item_type,
                video_mode=effective_mode if item_type == "video" else "",
            )
            if rec:
                new_records.append(rec)
                if item_type == "courseware":
                    queued_files += 1
                else:
                    queued_videos += 1

        if new_records:
            self.log(
                "info",
                f"[{course.name}] 已加入指定下载队列：课件 {queued_files} 份，视频 {queued_videos} 节",
            )
            worker = asyncio.create_task(self._run_batch(new_records, [course]))
            self._worker_tasks.add(worker)
            worker.add_done_callback(self._worker_tasks.discard)

        return {"queued_files": queued_files, "queued_videos": queued_videos}

    def _handle_session_expired(self, message: str) -> None:
        self._session_expired_flag = True
        self.pause_all(reason="会话已过期，请重新登录")
        self._emit("session_expired", {"message": message})
