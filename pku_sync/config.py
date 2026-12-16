"""应用配置模型与本地 JSON 持久化管理。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

APP_DATA_DIR = Path.home() / ".pku_course_sync"
DEFAULT_DOWNLOAD_DIR = Path.home() / "Documents" / "PKU_Courses"

VideoDownloadMode = Literal["mp4_only", "mp3_only", "both"]


class AppConfig(BaseModel):
    """用户可配置的运行参数。"""

    download_root: str = Field(
        default=str(DEFAULT_DOWNLOAD_DIR),
        description="本地课程归档根目录",
    )
    max_file_concurrency: int = Field(
        default=4,
        ge=1,
        le=12,
        description="普通课件最大并发下载数",
    )
    max_video_concurrency: int = Field(
        default=1,
        ge=1,
        le=4,
        description="视频任务最大并发数",
    )
    hls_segment_concurrency: int = Field(
        default=6,
        ge=1,
        le=16,
        description="单个 HLS 视频分片并发数",
    )
    request_interval_ms: int = Field(
        default=250,
        ge=50,
        le=5000,
        description="礼貌限速：请求最小间隔（毫秒）",
    )
    video_download_mode: VideoDownloadMode = Field(
        default="mp4_only",
        description="教学视频下载模式：mp4_only（仅下载MP4）、mp3_only（仅下载MP3）、both（全部下载）",
    )
    extract_mp3: bool = Field(
        default=False,
        description="兼容旧字段：是否在下载视频时产出 MP3 音轨",
    )
    generate_readme_index: bool = Field(
        default=False,
        description="同步完成后自动在课程目录生成 README.md 索引（默认关闭，仅保留文件）",
    )
    skip_existing: bool = Field(
        default=True,
        description="开启增量同步（跳过已下载且未变更的文件）",
    )
    ffmpeg_path: str = Field(
        default="",
        description="自定义 ffmpeg 可执行文件路径（留空则自动探测系统或内置版本）",
    )
    server_port: int = Field(
        default=18765,
        ge=1024,
        le=65535,
        description="本地 FastAPI 服务端口",
    )


class ConfigManager:
    """负责加载与保存本地配置文件。"""

    def __init__(self, config_path: Path | None = None) -> None:
        self.config_path = config_path or (APP_DATA_DIR / "config.json")
        self.config_path.parent.mkdir(parents=True, exist_ok=True)
        self._config = self._load()

    def _load(self) -> AppConfig:
        if self.config_path.exists():
            try:
                raw = json.loads(self.config_path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    if "video_download_mode" not in raw:
                        raw["video_download_mode"] = (
                            "both" if raw.get("extract_mp3") else "mp4_only"
                        )
                    else:
                        raw["extract_mp3"] = raw["video_download_mode"] in ("mp3_only", "both")
                return AppConfig.model_validate(raw)
            except Exception:
                pass
        cfg = AppConfig()
        self.save(cfg)
        return cfg

    @property
    def config(self) -> AppConfig:
        return self._config

    def save(self, new_config: AppConfig) -> AppConfig:
        self._config = new_config
        self.config_path.parent.mkdir(parents=True, exist_ok=True)
        self.config_path.write_text(
            json.dumps(new_config.model_dump(), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return self._config

    def update(self, patch: dict) -> AppConfig:
        merged = self._config.model_dump()
        clean_patch = {k: v for k, v in patch.items() if v is not None}
        merged.update(clean_patch)

        # 保持 video_download_mode 与旧字段 extract_mp3 双向同步兼容
        if "video_download_mode" in clean_patch:
            merged["extract_mp3"] = merged["video_download_mode"] in ("mp3_only", "both")
        elif "extract_mp3" in clean_patch:
            merged["video_download_mode"] = "both" if merged["extract_mp3"] else "mp4_only"

        return self.save(AppConfig.model_validate(merged))
