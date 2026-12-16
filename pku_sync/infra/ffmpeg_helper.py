"""FFmpeg 自动探测、HLS 无损封装 (.mp4)、单文件完整 MP3 合成与多段拼接工具。"""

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
        first_line = (
            (proc.stdout or proc.stderr or "").splitlines()[0]
            if (proc.stdout or proc.stderr)
            else ""
        )
        res = {"available": proc.returncode == 0, "path": exe, "version": first_line}
        _FFMPEG_STATUS_CACHE[cache_key] = res
        return res
    except Exception as exc:
        return {"available": False, "path": exe, "version": str(exc)}


def _write_concat_list(files: list[Path], list_path: Path) -> None:
    lines = []
    for f in files:
        escaped = f.resolve().as_posix().replace("'", "'\\''")
        lines.append(f"file '{escaped}'")
    list_path.write_text("\n".join(lines), encoding="utf-8")


async def _run_ffmpeg_with_fallback(
    primary_cmd: list[str],
    fallback_cmd: list[str] | None = None,
    *,
    cwd: str | None = None,
    error_prefix: str = "FFmpeg 处理失败",
) -> None:
    proc = await asyncio.create_subprocess_exec(
        *primary_cmd,
        cwd=cwd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        creationflags=_NO_WINDOW,
    )
    _, stderr = await proc.communicate()
    if proc.returncode == 0:
        return

    if fallback_cmd is not None:
        proc2 = await asyncio.create_subprocess_exec(
            *fallback_cmd,
            cwd=cwd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            creationflags=_NO_WINDOW,
        )
        _, stderr2 = await proc2.communicate()
        if proc2.returncode == 0:
            return
        err_msg = (stderr2 or stderr).decode("utf-8", errors="ignore")[-800:]
        raise RuntimeError(f"{error_prefix}：{err_msg}")

    err_msg = stderr.decode("utf-8", errors="ignore")[-800:]
    raise RuntimeError(f"{error_prefix}：{err_msg}")


async def concat_ts_to_mp4(
    segment_files: list[Path],
    output_mp4: Path,
    ffmpeg_exe: str,
) -> Path:
    """使用 ffmpeg concat demuxer 将 TS 分片无损封装为单个完整 MP4（-c copy）。"""
    if not segment_files:
        raise ValueError("分片列表为空，无法封装视频")

    output_mp4.parent.mkdir(parents=True, exist_ok=True)
    concat_list_file = output_mp4.parent / f".{output_mp4.stem}_concat.txt"
    tmp_mp4 = output_mp4.parent / f"{output_mp4.stem}.part.mp4"
    _write_concat_list(segment_files, concat_list_file)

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
    cmd_fallback = [c for c in cmd if c not in ("-bsf:a", "aac_adtstoasc")]

    try:
        await _run_ffmpeg_with_fallback(cmd, cmd_fallback, error_prefix="FFmpeg 封装 MP4 失败")
        if output_mp4.exists():
            output_mp4.unlink()
        tmp_mp4.replace(output_mp4)
        return output_mp4
    finally:
        concat_list_file.unlink(missing_ok=True)
        tmp_mp4.unlink(missing_ok=True)


async def concat_ts_to_mp3(
    segment_files: list[Path],
    output_mp3: Path,
    ffmpeg_exe: str,
    bitrate: str = "128k",
) -> Path:
    """直接将 TS 分片一步合并转码为单个连续完整的 MP3 文件（无需先封装大体积 MP4）。"""
    if not segment_files:
        raise ValueError("分片列表为空，无法合成 MP3")

    output_mp3.parent.mkdir(parents=True, exist_ok=True)
    concat_list_file = output_mp3.parent / f".{output_mp3.stem}_mp3_concat.txt"
    tmp_mp3 = output_mp3.parent / f"{output_mp3.stem}.part.mp3"
    _write_concat_list(segment_files, concat_list_file)

    cmd = [
        ffmpeg_exe,
        "-y",
        "-fflags",
        "+genpts",
        "-f",
        "concat",
        "-safe",
        "0",
        "-i",
        str(concat_list_file),
        "-vn",
        "-af",
        "aresample=async=1:first_pts=0",
        "-acodec",
        "libmp3lame",
        "-ab",
        bitrate,
        str(tmp_mp3),
    ]
    cmd_fallback = [
        ffmpeg_exe,
        "-y",
        "-f",
        "concat",
        "-safe",
        "0",
        "-i",
        str(concat_list_file),
        "-vn",
        "-acodec",
        "libmp3lame",
        "-ab",
        bitrate,
        str(tmp_mp3),
    ]

    try:
        await _run_ffmpeg_with_fallback(cmd, cmd_fallback, error_prefix="FFmpeg 合成 MP3 失败")
        if output_mp3.exists():
            output_mp3.unlink()
        tmp_mp3.replace(output_mp3)
        return output_mp3
    finally:
        concat_list_file.unlink(missing_ok=True)
        tmp_mp3.unlink(missing_ok=True)


async def extract_mp3_from_local_m3u8(
    local_m3u8: Path,
    work_dir: Path,
    output_mp3: Path,
    ffmpeg_exe: str,
    bitrate: str = "128k",
) -> Path:
    """直接从本地解密 m3u8 + 分片一步合并输出为单个连续完整的 MP3（适用于 AES-128 HLS）。"""
    output_mp3.parent.mkdir(parents=True, exist_ok=True)
    tmp_mp3 = output_mp3.parent / f"{output_mp3.stem}.part.mp3"

    cmd = [
        ffmpeg_exe,
        "-y",
        "-fflags",
        "+genpts",
        "-allowed_extensions",
        "ALL",
        "-protocol_whitelist",
        "file,crypto",
        "-i",
        str(local_m3u8.resolve()),
        "-vn",
        "-af",
        "aresample=async=1:first_pts=0",
        "-acodec",
        "libmp3lame",
        "-ab",
        bitrate,
        str(tmp_mp3.resolve()),
    ]
    cmd_fallback = [
        ffmpeg_exe,
        "-y",
        "-allowed_extensions",
        "ALL",
        "-protocol_whitelist",
        "file,crypto",
        "-i",
        str(local_m3u8.resolve()),
        "-vn",
        "-acodec",
        "libmp3lame",
        "-ab",
        bitrate,
        str(tmp_mp3.resolve()),
    ]

    try:
        await _run_ffmpeg_with_fallback(
            cmd,
            cmd_fallback,
            cwd=str(work_dir),
            error_prefix="FFmpeg 解密合成 MP3 失败",
        )
        if output_mp3.exists():
            output_mp3.unlink()
        tmp_mp3.replace(output_mp3)
        return output_mp3
    finally:
        tmp_mp3.unlink(missing_ok=True)


async def extract_mp3_audio(
    input_video: Path,
    output_mp3: Path,
    ffmpeg_exe: str,
    bitrate: str = "128k",
) -> Path:
    """从 MP4 教学视频中提取单个连续完整的 MP3 音轨，方便喂给 AI 语音转写/笔记工具。"""
    output_mp3.parent.mkdir(parents=True, exist_ok=True)
    tmp_mp3 = output_mp3.parent / f"{output_mp3.stem}.part.mp3"

    cmd = [
        ffmpeg_exe,
        "-y",
        "-fflags",
        "+genpts",
        "-i",
        str(input_video),
        "-vn",
        "-af",
        "aresample=async=1:first_pts=0",
        "-acodec",
        "libmp3lame",
        "-ab",
        bitrate,
        str(tmp_mp3),
    ]
    cmd_fallback = [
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
        await _run_ffmpeg_with_fallback(cmd, cmd_fallback, error_prefix="FFmpeg 提取 MP3 失败")
        if output_mp3.exists():
            output_mp3.unlink()
        tmp_mp3.replace(output_mp3)
        return output_mp3
    finally:
        tmp_mp3.unlink(missing_ok=True)


async def concat_mp3_files(
    mp3_files: list[Path],
    output_mp3: Path,
    ffmpeg_exe: str,
    bitrate: str = "128k",
) -> Path:
    """将多段 MP3 文件合并为单个连续完整、时长准确的 MP3 文件。"""
    if not mp3_files:
        raise ValueError("MP3 文件列表为空，无法合并")
    if len(mp3_files) == 1:
        output_mp3.parent.mkdir(parents=True, exist_ok=True)
        if mp3_files[0].resolve() != output_mp3.resolve():
            shutil.copy2(mp3_files[0], output_mp3)
        return output_mp3

    output_mp3.parent.mkdir(parents=True, exist_ok=True)
    concat_list_file = output_mp3.parent / f".{output_mp3.stem}_merge_mp3.txt"
    tmp_mp3 = output_mp3.parent / f"{output_mp3.stem}.part.mp3"
    _write_concat_list(mp3_files, concat_list_file)

    cmd = [
        ffmpeg_exe,
        "-y",
        "-f",
        "concat",
        "-safe",
        "0",
        "-i",
        str(concat_list_file),
        "-vn",
        "-acodec",
        "libmp3lame",
        "-ab",
        bitrate,
        str(tmp_mp3),
    ]
    try:
        await _run_ffmpeg_with_fallback(cmd, error_prefix="FFmpeg 合并多段 MP3 失败")
        if output_mp3.exists():
            output_mp3.unlink()
        tmp_mp3.replace(output_mp3)
        return output_mp3
    finally:
        concat_list_file.unlink(missing_ok=True)
        tmp_mp3.unlink(missing_ok=True)


async def concat_mp4_files(
    mp4_files: list[Path],
    output_mp4: Path,
    ffmpeg_exe: str,
) -> Path:
    """将多段 MP4 文件无损拼接为单个完整 MP4 文件。"""
    if not mp4_files:
        raise ValueError("MP4 文件列表为空，无法合并")
    if len(mp4_files) == 1:
        output_mp4.parent.mkdir(parents=True, exist_ok=True)
        if mp4_files[0].resolve() != output_mp4.resolve():
            shutil.copy2(mp4_files[0], output_mp4)
        return output_mp4

    output_mp4.parent.mkdir(parents=True, exist_ok=True)
    concat_list_file = output_mp4.parent / f".{output_mp4.stem}_merge_mp4.txt"
    tmp_mp4 = output_mp4.parent / f"{output_mp4.stem}.part.mp4"
    _write_concat_list(mp4_files, concat_list_file)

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
        "-movflags",
        "+faststart",
        str(tmp_mp4),
    ]
    try:
        await _run_ffmpeg_with_fallback(cmd, error_prefix="FFmpeg 合并多段 MP4 失败")
        if output_mp4.exists():
            output_mp4.unlink()
        tmp_mp4.replace(output_mp4)
        return output_mp4
    finally:
        concat_list_file.unlink(missing_ok=True)
        tmp_mp4.unlink(missing_ok=True)
