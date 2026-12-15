"""普通课件下载器：支持增量跳过、HTTP Range 断点续传与 .part 原子写入。"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from pathlib import Path

from pku_sync.infra.http_client import PkuHttpClient
from pku_sync.providers.base import CoursewareItem
from pku_sync.storage.db import SyncDatabase
from pku_sync.storage.path_sanitizer import (
    build_course_path,
    infer_file_extension,
    parse_content_disposition,
    sanitize_name,
    to_long_path,
)

ProgressCallback = Callable[[int, int, str], None]


class TaskCancelledError(Exception):
    """任务被用户主动取消。"""


class FileDownloader:
    """带断点续传与增量跳过能力的课件下载器。"""

    def __init__(self, http: PkuHttpClient, db: SyncDatabase) -> None:
        self.http = http
        self.db = db

    async def download(
        self,
        item: CoursewareItem,
        *,
        download_root: str | Path,
        skip_existing: bool = True,
        on_progress: ProgressCallback | None = None,
        pause_event: asyncio.Event | None = None,
        cancel_event: asyncio.Event | None = None,
    ) -> dict[str, object]:
        """下载单份课件，返回结果字典（status: completed | skipped）。"""
        if skip_existing and self.db.is_up_to_date(item.item_key):
            existing = self.db.get_synced_item(item.item_key)
            if on_progress and existing:
                size = int(existing.get("file_size") or 0)
                on_progress(size, size, "已存在，增量跳过")
            return {
                "status": "skipped",
                "local_path": existing["local_path"] if existing else "",
                "file_size": int(existing.get("file_size") or 0) if existing else 0,
            }

        headers: dict[str, str] = {}
        if item.referer_url:
            headers["Referer"] = item.referer_url

        # 预构造默认路径（若响应头返回更准确的 Content-Disposition 文件名再更新）
        target_path = build_course_path(
            download_root,
            item.term,
            item.course_name,
            item.section_path,
            item.filename,
        )
        target_path.parent.mkdir(parents=True, exist_ok=True)
        part_path = to_long_path(target_path.with_suffix(target_path.suffix + ".part"))

        existing_bytes = part_path.stat().st_size if part_path.exists() else 0
        if existing_bytes > 0:
            headers["Range"] = f"bytes={existing_bytes}-"

        await self.http.rate_limiter.acquire()
        async with self.http.stream("GET", item.download_url, headers=headers) as resp:
            self.http._check_session_valid(resp)

            # 服务器不支持 Range（返回 200 而非 206）则重新从 0 写入
            if resp.status_code == 200 and existing_bytes > 0:
                existing_bytes = 0
            elif resp.status_code == 416:
                # 416 Range Not Satisfiable，清理旧 .part 重下
                part_path.unlink(missing_ok=True)
                existing_bytes = 0
                headers.pop("Range", None)
                return await self.download(
                    item,
                    download_root=download_root,
                    skip_existing=skip_existing,
                    on_progress=on_progress,
                    pause_event=pause_event,
                    cancel_event=cancel_event,
                )

            resp.raise_for_status()

            # 解析响应头中的真实文件名，或按重定向 URL / Content-Type 自动补齐后缀
            cd_name = parse_content_disposition(resp.headers.get("content-disposition"))
            if cd_name:
                real_name = sanitize_name(cd_name)
                new_target = target_path.parent / real_name
                if new_target != target_path:
                    target_path = new_target
                    new_part = to_long_path(target_path.with_suffix(target_path.suffix + ".part"))
                    if existing_bytes == 0:
                        part_path = new_part

            if not target_path.suffix:
                inferred_ext = infer_file_extension(
                    final_url=str(resp.url),
                    content_type=resp.headers.get("content-type") or "",
                )
                if inferred_ext:
                    target_path = target_path.with_name(target_path.name + inferred_ext)
                    if existing_bytes == 0:
                        part_path = to_long_path(
                            target_path.with_suffix(target_path.suffix + ".part")
                        )

            content_length = int(resp.headers.get("content-length") or 0)
            total_bytes = existing_bytes + content_length if content_length > 0 else 0
            etag = (resp.headers.get("etag") or "").strip('"')

            # 如果最终文件已存在且大小一致，直接跳过
            final_long = to_long_path(target_path)
            if (
                skip_existing
                and final_long.exists()
                and total_bytes > 0
                and final_long.stat().st_size == total_bytes
            ):
                self.db.upsert_synced_item(
                    item_key=item.item_key,
                    course_id=item.course_id,
                    item_type="courseware",
                    title=item.title,
                    section_path=" / ".join(item.section_path),
                    source_url=item.download_url,
                    local_path=str(target_path),
                    file_size=total_bytes,
                    etag=etag,
                    status="completed",
                )
                if on_progress:
                    on_progress(total_bytes, total_bytes, "本地已一致，增量跳过")
                return {
                    "status": "skipped",
                    "local_path": str(target_path),
                    "file_size": total_bytes,
                }

            mode = "ab" if existing_bytes > 0 and resp.status_code == 206 else "wb"
            downloaded = existing_bytes if mode == "ab" else 0
            first_chunk_sample = b""
            t_start = time.monotonic()
            last_report = 0.0

            with open(part_path, mode) as fp:
                async for chunk in resp.aiter_bytes(chunk_size=262144):
                    if cancel_event and cancel_event.is_set():
                        raise TaskCancelledError("任务已取消")
                    if pause_event:
                        while not pause_event.is_set():
                            if cancel_event and cancel_event.is_set():
                                raise TaskCancelledError("任务已取消")
                            await asyncio.sleep(0.2)

                    if not first_chunk_sample:
                        first_chunk_sample = chunk[:1024]
                    fp.write(chunk)
                    downloaded += len(chunk)
                    now = time.monotonic()
                    if on_progress and (now - last_report >= 0.25 or downloaded == total_bytes):
                        last_report = now
                        elapsed = max(0.05, now - t_start)
                        speed_mb = (downloaded - existing_bytes) / elapsed / (1024 * 1024)
                        on_progress(downloaded, total_bytes, f"下载中 · {speed_mb:.1f} MB/s")

        # 若仍无后缀，根据文件内容魔数补齐（例如 %PDF- -> .pdf）
        if not target_path.suffix and first_chunk_sample:
            magic_ext = infer_file_extension(first_bytes=first_chunk_sample)
            if magic_ext:
                target_path = target_path.with_name(target_path.name + magic_ext)
                final_long = to_long_path(target_path)

        if final_long.exists():
            final_long.unlink()
        part_path.replace(final_long)
        final_size = final_long.stat().st_size

        self.db.upsert_synced_item(
            item_key=item.item_key,
            course_id=item.course_id,
            item_type="courseware",
            title=item.title,
            section_path=" / ".join(item.section_path),
            source_url=item.download_url,
            local_path=str(target_path),
            file_size=final_size,
            etag=etag,
            status="completed",
        )
        if on_progress:
            on_progress(final_size, final_size, "已完成")

        return {
            "status": "completed",
            "local_path": str(target_path),
            "file_size": final_size,
        }
