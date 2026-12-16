"""HLS (.m3u8) 与直链教学视频下载器：支持并发分片、DRM 检测跳过、FFmpeg 无损封装与 MP3 提取。"""

from __future__ import annotations

import asyncio
import os
import re
import shutil
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urljoin

import httpx

from pku_sync.engine.file_downloader import TaskCancelledError
from pku_sync.infra.ffmpeg_helper import (
    concat_mp3_files,
    concat_mp4_files,
    concat_ts_to_mp3,
    concat_ts_to_mp4,
    extract_mp3_audio,
    extract_mp3_from_local_m3u8,
    resolve_ffmpeg_executable,
)
from pku_sync.infra.http_client import PkuHttpClient
from pku_sync.providers.base import VideoItem
from pku_sync.storage.db import SyncDatabase
from pku_sync.storage.path_sanitizer import build_course_path, sanitize_name, to_long_path

if TYPE_CHECKING:
    from pku_sync.providers.video_hqy import HqyVideoProvider

_NO_WINDOW = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
VideoProgressCallback = Callable[[int, int, str], None]


class DrmProtectedError(RuntimeError):
    """检测到受 DRM/加密保护的视频流，按合规策略自动跳过。"""


def parse_m3u8_manifest(content: str, base_url: str) -> dict[str, object]:
    """解析 m3u8 文本：识别主播放列表、普通分片列表、标准 HLS AES-128（含 key URI）与 DRM 标记。"""
    lines = [ln.strip() for ln in content.splitlines() if ln.strip()]
    variants: list[tuple[int, str]] = []
    segments: list[str] = []
    encrypted = False
    aes128_standard = False
    key_uris: dict[str, str] = {}  # raw_uri_in_tag -> absolute_url

    pending_bandwidth: int | None = None
    for line in lines:
        if line.startswith("#EXT-X-KEY"):
            upper = line.upper()
            if "METHOD=NONE" in upper:
                continue
            if "METHOD=AES-128" in upper and "KEYFORMAT=" not in upper:
                aes128_standard = True
                uri_m = re.search(r'URI="([^"]+)"', line, flags=re.IGNORECASE)
                if uri_m:
                    raw_u = uri_m.group(1)
                    key_uris[raw_u] = urljoin(base_url, raw_u)
            else:
                # SAMPLE-AES / FairPlay / Widevine 等 DRM 加密
                encrypted = True
        elif line.startswith("#EXT-X-STREAM-INF"):
            bw_match = re.search(r"BANDWIDTH=(\d+)", line, flags=re.IGNORECASE)
            pending_bandwidth = int(bw_match.group(1)) if bw_match else 0
        elif line.startswith("#"):
            continue
        else:
            abs_url = urljoin(base_url, line)
            if pending_bandwidth is not None:
                variants.append((pending_bandwidth, abs_url))
                pending_bandwidth = None
            else:
                segments.append(abs_url)

    return {
        "is_master": bool(variants),
        "variants": sorted(variants, key=lambda x: x[0], reverse=True),
        "segments": segments,
        "encrypted": encrypted,
        "aes128_standard": aes128_standard,
        "key_uris": key_uris,
    }


def rewrite_local_m3u8(
    original_content: str,
    local_seg_names: list[str],
    key_filename_map: dict[str, str],
) -> str:
    """将原始 m3u8 改写为指向本地分片与本地 key 文件的离线 m3u8，供 FFmpeg 本地极速封装。"""
    out_lines: list[str] = []
    seg_idx = 0
    for raw_line in original_content.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("#EXT-X-KEY"):
            new_line = line
            for orig_uri, local_key_name in key_filename_map.items():
                new_line = new_line.replace(f'URI="{orig_uri}"', f'URI="{local_key_name}"')
            out_lines.append(new_line)
        elif line.startswith("#"):
            out_lines.append(line)
        else:
            if seg_idx < len(local_seg_names):
                out_lines.append(local_seg_names[seg_idx])
                seg_idx += 1
    return "\n".join(out_lines) + "\n"


class VideoDownloader:
    """教学视频回放下载器（支持 HLS 分片并发 + FFmpeg 混流 + 可选 MP3 提取）。"""

    def __init__(self, http: PkuHttpClient, db: SyncDatabase) -> None:
        self.http = http
        self.db = db

    async def download(
        self,
        item: VideoItem,
        *,
        download_root: str | Path,
        segment_concurrency: int = 6,
        skip_existing: bool = True,
        extract_mp3: bool = False,
        video_mode: str | None = None,
        custom_ffmpeg: str = "",
        video_provider: HqyVideoProvider | None = None,
        on_progress: VideoProgressCallback | None = None,
        pause_event: asyncio.Event | None = None,
        cancel_event: asyncio.Event | None = None,
    ) -> dict[str, object]:
        if item.drm_protected:
            raise DrmProtectedError("该视频受版权加密保护，已按合规策略跳过。")

        mode = (
            video_mode
            if video_mode in ("mp4_only", "mp3_only", "both")
            else ("both" if extract_mp3 else "mp4_only")
        )
        need_mp4 = mode in ("mp4_only", "both")
        need_mp3 = mode in ("mp3_only", "both")

        safe_title = sanitize_name(item.title, max_length=100, fallback="教学视频")
        if not safe_title.lower().endswith(".mp4"):
            safe_title += ".mp4"

        target_mp4 = build_course_path(
            download_root,
            item.term,
            item.course_name,
            item.section_path or ["教学视频"],
            safe_title,
        )
        target_mp3 = target_mp4.with_suffix(".mp3")

        existing = self.db.get_synced_item(item.item_key)
        existing_mp4 = (
            Path(existing["local_path"])
            if (existing and existing.get("local_path"))
            else None
        )
        existing_mp3 = (
            Path(existing["mp3_path"])
            if (existing and existing.get("mp3_path"))
            else None
        )
        has_mp4 = bool(
            existing
            and existing.get("status") == "completed"
            and existing_mp4
            and existing_mp4.is_file()
            and existing_mp4.stat().st_size > 0
        )
        has_mp3 = bool(
            existing
            and existing.get("status") == "completed"
            and existing_mp3
            and existing_mp3.is_file()
            and existing_mp3.stat().st_size > 0
        )

        if skip_existing:
            if (not need_mp4 or has_mp4) and (not need_mp3 or has_mp3):
                if on_progress:
                    on_progress(100, 100, "已存在，增量跳过")
                return {
                    "status": "skipped",
                    "local_path": str(existing_mp4) if has_mp4 else "",
                    "mp3_path": str(existing_mp3) if has_mp3 else None,
                    "file_size": int(existing.get("file_size") or 0) if existing else 0,
                }

            # 若本地已有完整 MP4 且当前仅缺 MP3，零流量直接从本地 MP4 提取单个完整 MP3
            if has_mp4 and existing_mp4 and need_mp3 and not has_mp3:
                ffmpeg_exe = resolve_ffmpeg_executable(custom_ffmpeg)
                if not ffmpeg_exe:
                    raise RuntimeError("未检测到可用 FFmpeg，无法提取 MP3 音频。")
                if on_progress:
                    on_progress(90, 100, "本地已有 MP4，正在合成单个完整 MP3...")
                out_mp3 = existing_mp4.with_suffix(".mp3")
                await extract_mp3_audio(existing_mp4, out_mp3, ffmpeg_exe)
                final_size = existing_mp4.stat().st_size + out_mp3.stat().st_size
                self.db.upsert_synced_item(
                    item_key=item.item_key,
                    course_id=item.course_id,
                    item_type="video",
                    title=item.title,
                    section_path=" / ".join(item.section_path or ["教学视频"]),
                    source_url=item.stream_url,
                    local_path=str(existing_mp4),
                    mp3_path=str(out_mp3),
                    file_size=final_size,
                    status="completed",
                )
                if on_progress:
                    on_progress(100, 100, "MP3 合成完成")
                return {
                    "status": "completed",
                    "local_path": str(existing_mp4),
                    "mp3_path": str(out_mp3),
                    "file_size": final_size,
                }

        target_mp4.parent.mkdir(parents=True, exist_ok=True)

        # 若为北大教学网懒加载回放条目，下载前动态解析出真实 m3u8 / mp4 地址（含多段回放）
        if item.stream_type == "hqy_lazy":
            if video_provider is None:
                raise RuntimeError("缺少回放地址解析器，无法解析该课堂实录")
            if on_progress:
                on_progress(1, 100, "正在解析智云课堂真实视频地址...")
            item = await video_provider.resolve_video_stream(item)

        all_streams: list[tuple[str, str]] = [
            (item.stream_type, item.stream_url),
            *list(item.extra_streams or []),
        ]
        needs_ffmpeg = (
            need_mp3
            or len(all_streams) > 1
            or any(st != "direct" for st, _ in all_streams)
        )
        ffmpeg_exe = resolve_ffmpeg_executable(custom_ffmpeg) if needs_ffmpeg else None
        if needs_ffmpeg and not ffmpeg_exe:
            raise RuntimeError("未检测到可用 FFmpeg，无法封装视频或合成 MP3。请在设置中指定 ffmpeg 路径。")

        if len(all_streams) == 1:
            await self._download_single_stream(
                item=item,
                target_mp4=target_mp4,
                target_mp3=target_mp3,
                mode=mode,
                ffmpeg_exe=ffmpeg_exe,
                segment_concurrency=segment_concurrency,
                on_progress=on_progress,
                pause_event=pause_event,
                cancel_event=cancel_event,
            )
        else:
            assert ffmpeg_exe is not None
            await self._download_multi_streams(
                item=item,
                streams=all_streams,
                target_mp4=target_mp4,
                target_mp3=target_mp3,
                mode=mode,
                ffmpeg_exe=ffmpeg_exe,
                segment_concurrency=segment_concurrency,
                on_progress=on_progress,
                pause_event=pause_event,
                cancel_event=cancel_event,
            )

        saved_mp4 = str(target_mp4) if need_mp4 else (str(existing_mp4) if has_mp4 else "")
        saved_mp3 = str(target_mp3) if need_mp3 else (str(existing_mp3) if has_mp3 else None)
        final_size = 0
        if saved_mp4 and to_long_path(Path(saved_mp4)).exists():
            final_size += to_long_path(Path(saved_mp4)).stat().st_size
        if saved_mp3 and to_long_path(Path(saved_mp3)).exists():
            final_size += to_long_path(Path(saved_mp3)).stat().st_size

        self.db.upsert_synced_item(
            item_key=item.item_key,
            course_id=item.course_id,
            item_type="video",
            title=item.title,
            section_path=" / ".join(item.section_path or ["教学视频"]),
            source_url=item.stream_url,
            local_path=saved_mp4,
            mp3_path=saved_mp3,
            file_size=final_size,
            status="completed",
        )
        if on_progress:
            done_msg = (
                "MP3 合成完成"
                if mode == "mp3_only"
                else ("MP4 与 MP3 均已完成" if mode == "both" else "视频封装完成")
            )
            on_progress(100, 100, done_msg)

        return {
            "status": "completed",
            "local_path": saved_mp4,
            "mp3_path": saved_mp3,
            "file_size": final_size,
        }

    async def _download_single_stream(
        self,
        *,
        item: VideoItem,
        target_mp4: Path,
        target_mp3: Path,
        mode: str,
        ffmpeg_exe: str | None,
        segment_concurrency: int,
        on_progress: VideoProgressCallback | None,
        pause_event: asyncio.Event | None,
        cancel_event: asyncio.Event | None,
    ) -> None:
        if mode == "mp3_only":
            assert ffmpeg_exe is not None
            if item.stream_type == "direct":
                tmp_mp4 = target_mp4.parent / f".tmp_audio_{item.item_key[:12]}.mp4"
                try:
                    await self._download_direct_mp4(
                        item,
                        tmp_mp4,
                        on_progress=on_progress,
                        pause_event=pause_event,
                        cancel_event=cancel_event,
                    )
                    if on_progress:
                        on_progress(95, 100, "正在合成单个完整 MP3...")
                    await extract_mp3_audio(tmp_mp4, target_mp3, ffmpeg_exe)
                finally:
                    to_long_path(tmp_mp4).unlink(missing_ok=True)
            else:
                await self._download_hls_video(
                    item,
                    target_mp4,
                    ffmpeg_exe=ffmpeg_exe,
                    segment_concurrency=segment_concurrency,
                    on_progress=on_progress,
                    pause_event=pause_event,
                    cancel_event=cancel_event,
                    output_mp3_only=target_mp3,
                )
            return

        # mp4_only 或 both：先产出单个完整 MP4
        if item.stream_type == "direct":
            await self._download_direct_mp4(
                item,
                target_mp4,
                on_progress=on_progress,
                pause_event=pause_event,
                cancel_event=cancel_event,
            )
        else:
            assert ffmpeg_exe is not None
            await self._download_hls_video(
                item,
                target_mp4,
                ffmpeg_exe=ffmpeg_exe,
                segment_concurrency=segment_concurrency,
                on_progress=on_progress,
                pause_event=pause_event,
                cancel_event=cancel_event,
            )

        if mode == "both":
            assert ffmpeg_exe is not None
            if on_progress:
                on_progress(95, 100, "正在合成单个完整 MP3 音轨...")
            await extract_mp3_audio(target_mp4, target_mp3, ffmpeg_exe)

    async def _download_multi_streams(
        self,
        *,
        item: VideoItem,
        streams: list[tuple[str, str]],
        target_mp4: Path,
        target_mp3: Path,
        mode: str,
        ffmpeg_exe: str,
        segment_concurrency: int,
        on_progress: VideoProgressCallback | None,
        pause_event: asyncio.Event | None,
        cancel_event: asyncio.Event | None,
    ) -> None:
        """当一节课包含多段回放流时，全部拉取后自动合并为唯一 1 个 MP4 和/或 唯一 1 个 MP3。"""
        total_parts = len(streams)
        multi_dir = target_mp4.parent / f".multi_tmp_{item.item_key[:12]}"
        multi_dir.mkdir(parents=True, exist_ok=True)
        part_mp4s: list[Path] = []
        part_mp3s: list[Path] = []

        try:
            for idx, (st_type, st_url) in enumerate(streams, start=1):
                sub_item = item.model_copy(
                    update={
                        "item_key": f"{item.item_key}_p{idx}",
                        "stream_type": st_type,
                        "stream_url": st_url,
                        "extra_streams": [],
                    }
                )

                def _make_sub_progress(part_idx: int) -> VideoProgressCallback | None:
                    if not on_progress:
                        return None

                    def _cb(pct: int, _tot: int, msg: str) -> None:
                        base = int((part_idx - 1) * 90 / total_parts)
                        span = int(90 / total_parts)
                        overall = min(92, base + int(pct * span / 100))
                        on_progress(overall, 100, f"第 {part_idx}/{total_parts} 段 · {msg}")

                    return _cb

                part_mp4 = multi_dir / f"part_{idx:03d}.mp4"
                part_mp3 = multi_dir / f"part_{idx:03d}.mp3"

                if mode == "mp3_only":
                    await self._download_single_stream(
                        item=sub_item,
                        target_mp4=part_mp4,
                        target_mp3=part_mp3,
                        mode="mp3_only",
                        ffmpeg_exe=ffmpeg_exe,
                        segment_concurrency=segment_concurrency,
                        on_progress=_make_sub_progress(idx),
                        pause_event=pause_event,
                        cancel_event=cancel_event,
                    )
                    part_mp3s.append(part_mp3)
                else:
                    await self._download_single_stream(
                        item=sub_item,
                        target_mp4=part_mp4,
                        target_mp3=part_mp3,
                        mode="mp4_only",
                        ffmpeg_exe=ffmpeg_exe,
                        segment_concurrency=segment_concurrency,
                        on_progress=_make_sub_progress(idx),
                        pause_event=pause_event,
                        cancel_event=cancel_event,
                    )
                    part_mp4s.append(part_mp4)

            if mode == "mp3_only":
                if on_progress:
                    on_progress(95, 100, f"正在将 {total_parts} 段音频合并为单个完整 MP3...")
                await concat_mp3_files(part_mp3s, target_mp3, ffmpeg_exe)
            else:
                if on_progress:
                    on_progress(93, 100, f"正在将 {total_parts} 段视频合并为单个完整 MP4...")
                await concat_mp4_files(part_mp4s, target_mp4, ffmpeg_exe)
                if mode == "both":
                    if on_progress:
                        on_progress(96, 100, "正在合成单个完整 MP3 音轨...")
                    await extract_mp3_audio(target_mp4, target_mp3, ffmpeg_exe)
        finally:
            shutil.rmtree(multi_dir, ignore_errors=True)

    async def _download_direct_mp4(
        self,
        item: VideoItem,
        target_mp4: Path,
        *,
        on_progress: VideoProgressCallback | None,
        pause_event: asyncio.Event | None,
        cancel_event: asyncio.Event | None,
    ) -> None:
        headers = {"Referer": item.referer_url} if item.referer_url else {}
        part_path = to_long_path(target_mp4.with_suffix(".mp4.part"))
        final_long = to_long_path(target_mp4)

        # 1) 探测文件总大小与是否支持 Range 分块并发（优先直连校园网，绕过代理限速）
        total_size = 0
        accept_ranges = False
        use_direct_client = True

        async def _probe(trust_env: bool) -> tuple[int, bool]:
            async with httpx.AsyncClient(
                headers={**self.http._ensure_client().headers, **headers},
                cookies=self.http.get_cookies(),
                follow_redirects=True,
                trust_env=trust_env,
                timeout=httpx.Timeout(15.0, connect=8.0),
            ) as probe_client:
                # 直接用 Range: bytes=0-0 实测是否真正返回 206 Partial Content
                r = await probe_client.get(
                    item.stream_url, headers={**headers, "Range": "bytes=0-0"}
                )
                if r.status_code == 206:
                    cr = r.headers.get("content-range") or ""
                    m = re.search(r"/(\d+)$", cr)
                    if m:
                        return int(m.group(1)), True
                size = int(r.headers.get("content-length") or 0)
                return size, False

        try:
            total_size, accept_ranges = await _probe(trust_env=False)
        except Exception:
            use_direct_client = False
            try:
                total_size, accept_ranges = await _probe(trust_env=True)
            except Exception:
                total_size, accept_ranges = 0, False

        # 2) 若文件 > 8MB 且实测返回 206，启用 4 线程分块并行下载；若遇限流自动回退单流
        chunk_size_bytes = 8 * 1024 * 1024  # 每块 8MB
        if accept_ranges and total_size >= 8 * 1024 * 1024:
            try:
                await self._download_direct_mp4_parallel(
                    item=item,
                    target_mp4=target_mp4,
                    total_size=total_size,
                    chunk_size=chunk_size_bytes,
                    concurrency=4,
                    trust_env=not use_direct_client,
                    headers=headers,
                    on_progress=on_progress,
                    pause_event=pause_event,
                    cancel_event=cancel_event,
                )
                return
            except TaskCancelledError:
                raise
            except Exception:
                if on_progress:
                    on_progress(5, 100, "分块并发受限，自动切换为稳定单流直连下载...")

        # 3) 回退：单流断点续传（512KB 大缓冲 + 实时网速显示）
        existing = part_path.stat().st_size if part_path.exists() else 0
        if existing > 0:
            headers["Range"] = f"bytes={existing}-"

        t_start = time.monotonic()
        last_report = 0.0
        async with httpx.AsyncClient(
            headers=dict(self.http._ensure_client().headers),
            cookies=self.http.get_cookies(),
            follow_redirects=True,
            trust_env=not use_direct_client,
            timeout=httpx.Timeout(60.0, connect=15.0),
        ) as dl_client:
            async with dl_client.stream("GET", item.stream_url, headers=headers) as resp:
                self.http._check_session_valid(resp)
                resp.raise_for_status()
                mode = "ab" if existing > 0 and resp.status_code == 206 else "wb"
                done = existing if mode == "ab" else 0
                total = done + int(resp.headers.get("content-length") or 0)

                with open(part_path, mode) as fp:
                    async for chunk in resp.aiter_bytes(chunk_size=524288):
                        if cancel_event and cancel_event.is_set():
                            raise TaskCancelledError("任务已取消")
                        if pause_event:
                            while not pause_event.is_set():
                                if cancel_event and cancel_event.is_set():
                                    raise TaskCancelledError("任务已取消")
                                await asyncio.sleep(0.2)
                        fp.write(chunk)
                        done += len(chunk)
                        now = time.monotonic()
                        if on_progress and (now - last_report >= 0.3 or done == total):
                            last_report = now
                            elapsed = max(0.1, now - t_start)
                            speed_mb = (done - existing) / elapsed / (1024 * 1024)
                            done_mb = done / (1024 * 1024)
                            total_mb = total / (1024 * 1024) if total > 0 else 0
                            pct = int(done * 95 / total) if total > 0 else 0
                            on_progress(
                                pct,
                                100,
                                f"下载中 {done_mb:.1f}/{total_mb:.1f} MB · {speed_mb:.1f} MB/s",
                            )

        if final_long.exists():
            final_long.unlink()
        part_path.replace(final_long)

    async def _download_direct_mp4_parallel(
        self,
        *,
        item: VideoItem,
        target_mp4: Path,
        total_size: int,
        chunk_size: int,
        concurrency: int,
        trust_env: bool,
        headers: dict[str, str],
        on_progress: VideoProgressCallback | None,
        pause_event: asyncio.Event | None,
        cancel_event: asyncio.Event | None,
    ) -> None:
        """8 线程 HTTP Range 分块并行下载 MP4，每块独立文件支持断点续传，最后顺序拼接。"""
        temp_dir = target_mp4.parent / f".mp4_chunks_{item.item_key[:12]}"
        temp_dir.mkdir(parents=True, exist_ok=True)

        ranges: list[tuple[int, int, int, Path]] = []
        offset = 0
        idx = 0
        while offset < total_size:
            end = min(total_size - 1, offset + chunk_size - 1)
            ranges.append((idx, offset, end, temp_dir / f"{idx:05d}.chunk"))
            offset = end + 1
            idx += 1

        already_done = sum(
            p.stat().st_size
            for _, s, e, p in ranges
            if p.exists() and p.stat().st_size == (e - s + 1)
        )
        downloaded_bytes = already_done
        bytes_lock = asyncio.Lock()
        t_start = time.monotonic()
        last_report = 0.0
        sem = asyncio.Semaphore(concurrency)

        async with httpx.AsyncClient(
            headers={**dict(self.http._ensure_client().headers), **headers},
            cookies=self.http.get_cookies(),
            follow_redirects=True,
            trust_env=trust_env,
            limits=httpx.Limits(
                max_connections=concurrency + 4,
                max_keepalive_connections=concurrency,
            ),
            timeout=httpx.Timeout(60.0, connect=15.0),
        ) as client:

            async def _fetch_chunk(start: int, end: int, chunk_path: Path) -> None:
                nonlocal downloaded_bytes, last_report
                expected_len = end - start + 1
                if chunk_path.exists() and chunk_path.stat().st_size == expected_len:
                    return

                async with sem:
                    for attempt in range(3):
                        if cancel_event and cancel_event.is_set():
                            raise TaskCancelledError("任务已取消")
                        if pause_event:
                            while not pause_event.is_set():
                                if cancel_event and cancel_event.is_set():
                                    raise TaskCancelledError("任务已取消")
                                await asyncio.sleep(0.2)
                        try:
                            tmp_chunk = chunk_path.with_suffix(".part")
                            chunk_written = 0
                            async with client.stream(
                                "GET",
                                item.stream_url,
                                headers={"Range": f"bytes={start}-{end}"},
                            ) as resp:
                                resp.raise_for_status()
                                if resp.status_code != 206:
                                    raise RuntimeError(
                                        f"服务器未返回 206 分块响应 (HTTP {resp.status_code})"
                                    )
                                with open(tmp_chunk, "wb") as fp:
                                    async for data in resp.aiter_bytes(chunk_size=262144):
                                        if cancel_event and cancel_event.is_set():
                                            raise TaskCancelledError("任务已取消")
                                        fp.write(data)
                                        chunk_written += len(data)
                                        async with bytes_lock:
                                            downloaded_bytes += len(data)
                                            now = time.monotonic()
                                            if on_progress and now - last_report >= 0.3:
                                                last_report = now
                                                elapsed = max(0.1, now - t_start)
                                                speed_mb = (
                                                    (downloaded_bytes - already_done)
                                                    / elapsed
                                                    / (1024 * 1024)
                                                )
                                                done_mb = downloaded_bytes / (1024 * 1024)
                                                tot_mb = total_size / (1024 * 1024)
                                                pct = min(
                                                    94, int(downloaded_bytes * 94 / total_size)
                                                )
                                                on_progress(
                                                    pct,
                                                    100,
                                                    f"4线程高速下载 {done_mb:.1f}/{tot_mb:.1f} MB · {speed_mb:.1f} MB/s",
                                                )
                            if chunk_written != expected_len:
                                raise RuntimeError(
                                    f"分块长度不匹配 ({chunk_written} != {expected_len})"
                                )
                            tmp_chunk.replace(chunk_path)
                            return
                        except TaskCancelledError:
                            raise
                        except Exception:
                            if attempt == 2:
                                raise
                            await asyncio.sleep(0.5 * (attempt + 1))

            await asyncio.gather(*(_fetch_chunk(s, e, p) for _, s, e, p in ranges))

        if on_progress:
            on_progress(96, 100, "正在合并视频文件...")

        part_final = to_long_path(target_mp4.with_suffix(".mp4.part"))
        final_long = to_long_path(target_mp4)
        with open(part_final, "wb") as out_fp:
            for _, _, _, chunk_path in ranges:
                with open(chunk_path, "rb") as in_fp:
                    shutil.copyfileobj(in_fp, out_fp, length=4 * 1024 * 1024)

        if final_long.exists():
            final_long.unlink()
        part_final.replace(final_long)
        shutil.rmtree(temp_dir, ignore_errors=True)

    async def _download_hls_video(
        self,
        item: VideoItem,
        target_mp4: Path,
        *,
        ffmpeg_exe: str,
        segment_concurrency: int,
        on_progress: VideoProgressCallback | None,
        pause_event: asyncio.Event | None,
        cancel_event: asyncio.Event | None,
        output_mp3_only: Path | None = None,
    ) -> None:
        headers = {"Referer": item.referer_url} if item.referer_url else {}
        if on_progress:
            on_progress(1, 100, "解析 m3u8 播放列表...")

        manifest_url = item.stream_url
        resp = await self.http.get(manifest_url, headers=headers)
        parsed = parse_m3u8_manifest(resp.text, str(resp.url))

        if parsed["is_master"]:
            # 选择最高画质变体流
            variants: list[tuple[int, str]] = parsed["variants"]  # type: ignore[assignment]
            manifest_url = variants[0][1]
            resp = await self.http.get(manifest_url, headers=headers)
            parsed = parse_m3u8_manifest(resp.text, str(resp.url))

        if parsed["encrypted"]:
            raise DrmProtectedError("该 HLS 视频流已启用 DRM 版权保护，按合规策略自动跳过。")

        segments: list[str] = parsed["segments"]  # type: ignore[assignment]
        if not segments:
            raise RuntimeError("未能从 m3u8 播放列表中解析出视频分片。")

        manifest_text = resp.text
        temp_dir = target_mp4.parent / f".hls_tmp_{item.item_key[:12]}"
        temp_dir.mkdir(parents=True, exist_ok=True)
        seg_files = [temp_dir / f"{idx:06d}.ts" for idx in range(len(segments))]

        # 若为标准 HLS AES-128，先拉取 16 字节 key 文件到本地
        key_filename_map: dict[str, str] = {}
        key_uris: dict[str, str] = parsed.get("key_uris") or {}  # type: ignore[assignment]
        if parsed["aes128_standard"] and key_uris:
            for k_idx, (raw_u, abs_u) in enumerate(key_uris.items()):
                key_name = f"key_{k_idx}.bin"
                key_resp = await self.http.get(
                    abs_u, headers=headers, check_session=False, rate_limit=False
                )
                (temp_dir / key_name).write_bytes(key_resp.content)
                key_filename_map[raw_u] = key_name

        sem = asyncio.Semaphore(max(1, segment_concurrency))
        completed_count = sum(1 for p in seg_files if p.exists() and p.stat().st_size > 0)
        total_segs = len(segments)
        bytes_downloaded = 0
        t_start = time.monotonic()
        last_report = 0.0
        count_lock = asyncio.Lock()

        async def _fetch_segment(idx: int, seg_url: str, seg_path: Path) -> None:
            nonlocal completed_count, bytes_downloaded, last_report
            if seg_path.exists() and seg_path.stat().st_size > 0:
                return

            async with sem:
                for attempt in range(3):
                    if cancel_event and cancel_event.is_set():
                        raise TaskCancelledError("任务已取消")
                    if pause_event:
                        while not pause_event.is_set():
                            if cancel_event and cancel_event.is_set():
                                raise TaskCancelledError("任务已取消")
                            await asyncio.sleep(0.2)
                    try:
                        seg_resp = await self.http.get(
                            seg_url,
                            headers=headers,
                            check_session=False,
                            rate_limit=False,
                        )
                        tmp_seg = seg_path.with_suffix(".ts.part")
                        tmp_seg.write_bytes(seg_resp.content)
                        tmp_seg.replace(seg_path)
                        async with count_lock:
                            completed_count += 1
                            bytes_downloaded += len(seg_resp.content)
                            now = time.monotonic()
                            if on_progress and (
                                now - last_report >= 0.25 or completed_count == total_segs
                            ):
                                last_report = now
                                elapsed = max(0.1, now - t_start)
                                speed_mb = bytes_downloaded / elapsed / (1024 * 1024)
                                pct = max(2, int(completed_count * 90 / total_segs))
                                on_progress(
                                    pct,
                                    100,
                                    f"并发拉取分片 {completed_count}/{total_segs} · {speed_mb:.1f} MB/s",
                                )
                        return
                    except TaskCancelledError:
                        raise
                    except Exception:
                        if attempt == 2:
                            raise
                        await asyncio.sleep(0.5 * (attempt + 1))

        try:
            await asyncio.gather(
                *(
                    _fetch_segment(i, url, path)
                    for i, (url, path) in enumerate(zip(segments, seg_files))
                )
            )
            if output_mp3_only is not None:
                if on_progress:
                    on_progress(92, 100, "FFmpeg 正在将所有分片合并为单个完整 MP3...")
                if parsed["aes128_standard"] and key_filename_map:
                    local_m3u8 = temp_dir / "local.m3u8"
                    local_m3u8.write_text(
                        rewrite_local_m3u8(
                            manifest_text,
                            [p.name for p in seg_files],
                            key_filename_map,
                        ),
                        encoding="utf-8",
                    )
                    await extract_mp3_from_local_m3u8(
                        local_m3u8, temp_dir, output_mp3_only, ffmpeg_exe
                    )
                else:
                    await concat_ts_to_mp3(seg_files, output_mp3_only, ffmpeg_exe)
                shutil.rmtree(temp_dir, ignore_errors=True)
                return

            if on_progress:
                on_progress(92, 100, "FFmpeg 本地极速封装 MP4 中...")

            if parsed["aes128_standard"] and key_filename_map:
                # 改写本地 m3u8，FFmpeg 纯本地磁盘 2 秒完成封装
                local_m3u8 = temp_dir / "local.m3u8"
                local_m3u8.write_text(
                    rewrite_local_m3u8(
                        manifest_text,
                        [p.name for p in seg_files],
                        key_filename_map,
                    ),
                    encoding="utf-8",
                )
                tmp_mp4 = target_mp4.parent / f"{target_mp4.stem}.part.mp4"
                cmd = [
                    ffmpeg_exe,
                    "-y",
                    "-allowed_extensions",
                    "ALL",
                    "-protocol_whitelist",
                    "file,crypto",
                    "-i",
                    str(local_m3u8.resolve()),
                    "-c",
                    "copy",
                    "-bsf:a",
                    "aac_adtstoasc",
                    "-movflags",
                    "+faststart",
                    str(tmp_mp4.resolve()),
                ]
                proc = await asyncio.create_subprocess_exec(
                    *cmd,
                    cwd=str(temp_dir),
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    creationflags=_NO_WINDOW,
                )
                _, stderr = await proc.communicate()
                if proc.returncode != 0:
                    # 回退去掉 aac_adtstoasc
                    cmd_fb = [c for c in cmd if c not in ("-bsf:a", "aac_adtstoasc")]
                    proc2 = await asyncio.create_subprocess_exec(
                        *cmd_fb,
                        cwd=str(temp_dir),
                        stdout=asyncio.subprocess.PIPE,
                        stderr=asyncio.subprocess.PIPE,
                        creationflags=_NO_WINDOW,
                    )
                    _, stderr2 = await proc2.communicate()
                    if proc2.returncode != 0:
                        tmp_mp4.unlink(missing_ok=True)
                        err = (stderr2 or stderr).decode("utf-8", errors="ignore")[-600:]
                        raise RuntimeError(f"FFmpeg 本地封装 MP4 失败：{err}")
                final_long = to_long_path(target_mp4)
                if final_long.exists():
                    final_long.unlink()
                tmp_mp4.replace(final_long)
            else:
                await concat_ts_to_mp4(seg_files, target_mp4, ffmpeg_exe)

            shutil.rmtree(temp_dir, ignore_errors=True)
        except TaskCancelledError:
            raise
        except Exception:
            # 保留已完成分片，方便下次断点续传
            raise
