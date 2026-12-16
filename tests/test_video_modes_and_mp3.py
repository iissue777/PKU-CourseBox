import json
import subprocess
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from pku_sync.config import ConfigManager
from pku_sync.engine.hls_downloader import VideoDownloader
from pku_sync.infra.ffmpeg_helper import (
    concat_mp3_files,
    concat_ts_to_mp3,
    extract_mp3_audio,
    resolve_ffmpeg_executable,
)
from pku_sync.infra.http_client import PkuHttpClient
from pku_sync.providers.base import VideoItem
from pku_sync.providers.video_hqy import HqyVideoProvider
from pku_sync.server.api import AppRuntime, create_app
from pku_sync.storage.db import SyncDatabase
from pku_sync.storage.index_generator import generate_course_readme


def _make_sample_ts(ffmpeg_exe: str, out_path: Path, freq: int = 440, duration: float = 0.8) -> None:
    """用内置 FFmpeg 生成一段真实的带音频 MPEG-TS 分片用于合并测试。"""
    cmd = [
        ffmpeg_exe,
        "-y",
        "-f",
        "lavfi",
        "-i",
        f"sine=frequency={freq}:duration={duration}",
        "-f",
        "lavfi",
        "-i",
        f"color=c=black:s=160x120:d={duration}",
        "-shortest",
        "-c:v",
        "mpeg2video",
        "-c:a",
        "aac",
        "-f",
        "mpegts",
        str(out_path),
    ]
    proc = subprocess.run(cmd, capture_output=True, check=False)
    assert proc.returncode == 0, proc.stderr.decode("utf-8", errors="ignore")


def _make_sample_mp4(ffmpeg_exe: str, out_path: Path, freq: int = 440, duration: float = 0.8) -> None:
    cmd = [
        ffmpeg_exe,
        "-y",
        "-f",
        "lavfi",
        "-i",
        f"sine=frequency={freq}:duration={duration}",
        "-f",
        "lavfi",
        "-i",
        f"color=c=black:s=160x120:d={duration}",
        "-shortest",
        "-c:v",
        "mpeg4",
        "-c:a",
        "aac",
        str(out_path),
    ]
    proc = subprocess.run(cmd, capture_output=True, check=False)
    assert proc.returncode == 0, proc.stderr.decode("utf-8", errors="ignore")


def test_parse_sub_info_all_streams_handles_multi_part() -> None:
    payload = json.dumps(
        {
            "list": [
                {
                    "sub_content": json.dumps(
                        {
                            "save_playback": {
                                "is_m3u8": "yes",
                                "contents": "https://resourcese.pku.edu.cn/play/part1/playlist.m3u8",
                            }
                        }
                    )
                },
                {
                    "sub_content": json.dumps(
                        {
                            "save_playback": {
                                "is_m3u8": "yes",
                                "contents": "https://resourcese.pku.edu.cn/play/part2/playlist.m3u8",
                            }
                        }
                    )
                },
            ]
        }
    )
    streams = HqyVideoProvider.parse_sub_info_all_streams(payload)
    assert streams == [
        ("hls", "https://resourcese.pku.edu.cn/play/part1/playlist.m3u8"),
        ("hls", "https://resourcese.pku.edu.cn/play/part2/playlist.m3u8"),
    ]
    assert HqyVideoProvider.parse_sub_info_json(payload) == streams[0]


def test_config_and_api_video_download_modes(tmp_path: Path) -> None:
    cfg_path = tmp_path / "config.json"
    # 模拟旧版配置仅有 extract_mp3=True
    cfg_path.write_text(json.dumps({"extract_mp3": True}), encoding="utf-8")
    mgr = ConfigManager(cfg_path)
    assert mgr.config.video_download_mode == "both"
    assert mgr.config.extract_mp3 is True

    rt = AppRuntime(config_path=cfg_path, db_path=tmp_path / "state.db")
    app = create_app(rt)
    client = TestClient(app)

    r1 = client.put("/api/config", json={"video_download_mode": "mp3_only"})
    assert r1.status_code == 200
    assert r1.json()["video_download_mode"] == "mp3_only"
    assert r1.json()["extract_mp3"] is True

    r2 = client.put("/api/config", json={"video_download_mode": "mp4_only"})
    assert r2.status_code == 200
    assert r2.json()["video_download_mode"] == "mp4_only"
    assert r2.json()["extract_mp3"] is False

    r3 = client.put("/api/config", json={"video_download_mode": "both"})
    assert r3.status_code == 200
    assert r3.json()["video_download_mode"] == "both"
    assert r3.json()["extract_mp3"] is True


@pytest.mark.asyncio
async def test_concat_ts_and_mp3_produces_single_merged_mp3(tmp_path: Path) -> None:
    ffmpeg_exe = resolve_ffmpeg_executable()
    assert ffmpeg_exe is not None

    seg1 = tmp_path / "000000.ts"
    seg2 = tmp_path / "000001.ts"
    _make_sample_ts(ffmpeg_exe, seg1, freq=440, duration=0.8)
    _make_sample_ts(ffmpeg_exe, seg2, freq=660, duration=0.8)

    merged_mp3 = tmp_path / "lecture_merged.mp3"
    await concat_ts_to_mp3([seg1, seg2], merged_mp3, ffmpeg_exe)
    assert merged_mp3.is_file()
    assert merged_mp3.stat().st_size > 5000
    # 不留任何 .part 或 concat 临时文件
    assert not list(tmp_path.glob("*.part.mp3"))
    assert not list(tmp_path.glob("*_concat.txt"))

    # 验证多段 MP3 合并为唯一 1 个 MP3
    mp3_a = tmp_path / "part_a.mp3"
    mp3_b = tmp_path / "part_b.mp3"
    await concat_ts_to_mp3([seg1], mp3_a, ffmpeg_exe)
    await concat_ts_to_mp3([seg2], mp3_b, ffmpeg_exe)

    single_mp3 = tmp_path / "all_in_one.mp3"
    await concat_mp3_files([mp3_a, mp3_b], single_mp3, ffmpeg_exe)
    assert single_mp3.is_file()
    assert single_mp3.stat().st_size > mp3_a.stat().st_size


@pytest.mark.asyncio
async def test_video_downloader_three_modes_and_local_mp3_upgrade(tmp_path: Path) -> None:
    ffmpeg_exe = resolve_ffmpeg_executable()
    assert ffmpeg_exe is not None

    sample_mp4 = tmp_path / "source.mp4"
    _make_sample_mp4(ffmpeg_exe, sample_mp4, freq=520, duration=0.8)

    db = SyncDatabase(tmp_path / "state.db")
    http = PkuHttpClient()
    dl = VideoDownloader(http, db)

    async def _fake_direct_mp4(item, target_mp4: Path, **_kwargs) -> None:
        target_mp4.parent.mkdir(parents=True, exist_ok=True)
        target_mp4.write_bytes(sample_mp4.read_bytes())

    dl._download_direct_mp4 = AsyncMock(side_effect=_fake_direct_mp4)  # type: ignore[method-assign]

    # 1) 仅下载 MP3：只留 1 个 MP3，不留 MP4 与临时文件
    item_mp3 = VideoItem(
        item_key="vid_mode_mp3",
        course_id="_c1",
        course_name="普通物理",
        term="2026秋",
        title="第1讲 仅音频测试",
        stream_url="https://example.com/v1.mp4",
        stream_type="direct",
    )
    res_mp3 = await dl.download(
        item_mp3,
        download_root=tmp_path / "dl",
        video_mode="mp3_only",
    )
    assert res_mp3["status"] == "completed"
    assert res_mp3["local_path"] == ""
    assert res_mp3["mp3_path"]
    mp3_file = Path(str(res_mp3["mp3_path"]))
    assert mp3_file.is_file() and mp3_file.stat().st_size > 1000
    assert not mp3_file.with_suffix(".mp4").exists()
    assert db.is_up_to_date("vid_mode_mp3") is True

    # 验证纯 MP3 记录生成 README 索引不报错
    readme = generate_course_readme(
        tmp_path / "dl" / "2026秋" / "普通物理",
        "普通物理",
        "2026秋",
        db.list_course_items("_c1"),
    )
    assert "[MP3](" in readme.read_text(encoding="utf-8")

    # 2) 仅下载 MP4 -> 再切到全部下载时，零网络流量本地补提单个 MP3
    dl._download_direct_mp4.reset_mock()
    item_upgrade = VideoItem(
        item_key="vid_mode_upgrade",
        course_id="_c1",
        course_name="普通物理",
        term="2026秋",
        title="第2讲 先视频后补MP3",
        stream_url="https://example.com/v2.mp4",
        stream_type="direct",
    )
    res_mp4 = await dl.download(
        item_upgrade,
        download_root=tmp_path / "dl",
        video_mode="mp4_only",
    )
    assert res_mp4["status"] == "completed"
    assert Path(str(res_mp4["local_path"])).is_file()
    assert res_mp4["mp3_path"] is None
    assert dl._download_direct_mp4.await_count == 1

    # 切换到 both，应零网络下载，直接本地提取 MP3
    res_both = await dl.download(
        item_upgrade,
        download_root=tmp_path / "dl",
        video_mode="both",
    )
    assert res_both["status"] == "completed"
    assert dl._download_direct_mp4.await_count == 1  # 未再次发起网络下载
    assert Path(str(res_both["local_path"])).is_file()
    assert Path(str(res_both["mp3_path"])).is_file()

    # 再次 both 应直接增量跳过
    res_skip = await dl.download(
        item_upgrade,
        download_root=tmp_path / "dl",
        video_mode="both",
    )
    assert res_skip["status"] == "skipped"

    # 3) 多段流 mp3_only：自动合并为唯一 1 个完整 MP3，无多段残留
    dl._download_direct_mp4.reset_mock()
    item_multi = VideoItem(
        item_key="vid_multi_mp3",
        course_id="_c1",
        course_name="普通物理",
        term="2026秋",
        title="第3讲 多段合单MP3",
        stream_url="https://example.com/part1.mp4",
        stream_type="direct",
        extra_streams=[("direct", "https://example.com/part2.mp4")],
    )
    res_multi = await dl.download(
        item_multi,
        download_root=tmp_path / "dl",
        video_mode="mp3_only",
    )
    assert res_multi["status"] == "completed"
    assert dl._download_direct_mp4.await_count == 2
    out_multi_mp3 = Path(str(res_multi["mp3_path"]))
    assert out_multi_mp3.is_file()
    assert not out_multi_mp3.with_suffix(".mp4").exists()
    # 确认同目录下关于“第3讲 多段合单MP3”只有唯一 1 个 mp3 文件，没有任何分段临时目录
    video_dir = out_multi_mp3.parent
    assert len(list(video_dir.glob("*第3讲*"))) == 1
    assert not list(video_dir.glob(".multi_tmp_*"))

    await http.close()
