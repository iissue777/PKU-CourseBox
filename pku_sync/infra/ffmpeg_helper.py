"""FFmpeg 自动探测、HLS 无损封装 (.mp4) 与 MP3 音轨提取工具。"""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
from pathlib import Path

_NO_WINDOW = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
_FFMPEG_STATUS_CACHE: dict[str, dict[str, str | bool | None]] = {}


def resolve_ffmpeg_executable(custom_path: str = "") -> str | None:
    """按优先级查找可用的 ffmpeg 可执行文件：自定义路径 -> 系统 PATH -> imageio-ffmpeg 内置版。"""
    if custom_path and Path(custom_path).is_file():
        return str(Path(custom_path))

    system_ffmpeg = shutil.which("ffmpeg")
    if system_ffmpeg:
        return system_ffmpeg

    try:
        import imageio_ffmpeg

        bundled = imageio_ffmpeg.get_ffmpeg_exe()
        if bundled and Path(bundled).is_file():
            return bundled
    except Exception:
        pass

    return None


def check_ffmpeg_status(custom_path: str = "") -> dict[str, str | bool | None]:
    """返回当前 FFmpeg 可用性与版本信息（带内存缓存，且隐藏 Windows 控制台窗口）。"""
    cache_key = custom_path.strip()
    if cache_key in _FFMPEG_STATUS_CACHE:
        return _FFMPEG_STATUS_CACHE[cache_key]

    exe = resolve_ffmpeg_executable(custom_path)
    if not exe:
        res: dict[str, str | bool | None] = {"available": False, "path": None, "version": None}
        _FFMPEG_STATUS_CACHE[cache_key] = res
        return res
    try:
        proc = subprocess.run(
            [exe, "-version"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
            creationflags=_NO_WINDOW,
        )
        first_line = (proc.stdout or proc.stderr or "").splitlines()[0] if (proc.stdout or proc.stderr) else ""
        res = {"available": proc.returncode == 0, "path": exe, "version": first_line}
        _FFMPEG_STATUS_CACHE[cache_key] = res
        return res
    except Exception as exc:
        return {"available": False, "path": exe, "version": str(exc)}


async def concat_ts_to_mp4(
    segment_files: list[Path],
    output_mp4: Path,
    ffmpeg_exe: str,
) -> Path:
    """使用 ffmpeg concat demuxer 将 TS 分片无损封装为 MP4（-c copy，速度极快）。"""
    if not segment_files:
        raise ValueError("分片列表为空，无法封装视频")

    output_mp4.parent.mkdir(parents=True, exist_ok=True)
    concat_list_file = output_mp4.parent / f".{output_mp4.stem}_concat.txt"
    tmp_mp4 = output_mp4.parent / f"{output_mp4.stem}.part.mp4"

    lines = []
    for seg in segment_files:
        escaped = seg.resolve().as_posix().replace("'", "'\\''")
        lines.append(f"file '{escaped}'")
    concat_list_file.write_text("\n".join(lines), encoding="utf-8")

    cmd = [
        ffmpeg_exe,
        "-y",
        "-f",
        "concat",
        "-safe",
        "0",
        "-i",
        str(concat_list_file),
        "-c",
        "copy",
        "-bsf:a",
        "aac_adtstoasc",
        "-movflags",
        "+faststart",
        str(tmp_mp4),
    ]

    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            creationflags=_NO_WINDOW,
        )
        _, stderr = await proc.communicate()
        if proc.returncode != 0:
            # 某些音轨无需 aac_adtstoasc，回退一次普通 -c copy
            cmd_fallback = [
                ffmpeg_exe,
                "-y",
                "-f",
                "concat",
                "-safe",
                "0",
                "-i",
                str(concat_list_file),
                "-c",
                "copy",
                "-movflags",
                "+faststart",
                str(tmp_mp4),
            ]
            proc2 = await asyncio.create_subprocess_exec(
                *cmd_fallback,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                creationflags=_NO_WINDOW,
            )
            _, stderr2 = await proc2.communicate()
            if proc2.returncode != 0:
                err_msg = (stderr2 or stderr).decode("utf-8", errors="ignore")[-800:]
                raise RuntimeError(f"FFmpeg 封装 MP4 失败：{err_msg}")

        if output_mp4.exists():
            output_mp4.unlink()
        tmp_mp4.replace(output_mp4)
        return output_mp4
    finally:
        if concat_list_file.exists():
            concat_list_file.unlink(missing_ok=True)
        if tmp_mp4.exists():
            tmp_mp4.unlink(missing_ok=True)


async def extract_mp3_audio(
    input_video: Path,
    output_mp3: Path,
    ffmpeg_exe: str,
    bitrate: str = "128k",
) -> Path:
    """从 MP4 教学视频中提取轻量 MP3 音轨，方便喂给 AI 语音转写/笔记工具。"""
    output_mp3.parent.mkdir(parents=True, exist_ok=True)
    tmp_mp3 = output_mp3.parent / f"{output_mp3.stem}.part.mp3"

    cmd = [
        ffmpeg_exe,
        "-y",
        "-i",
        str(input_video),
        "-vn",
        "-acodec",
        "libmp3lame",
        "-ab",
        bitrate,
        str(tmp_mp3),
    ]

    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            creationflags=_NO_WINDOW,
        )
        _, stderr = await proc.communicate()
        if proc.returncode != 0:
            err_msg = stderr.decode("utf-8", errors="ignore")[-600:]
            raise RuntimeError(f"FFmpeg 提取 MP3 失败：{err_msg}")

        if output_mp3.exists():
            output_mp3.unlink()
        tmp_mp3.replace(output_mp3)
        return output_mp3
    finally:
        if tmp_mp3.exists():
            tmp_mp3.unlink(missing_ok=True)
