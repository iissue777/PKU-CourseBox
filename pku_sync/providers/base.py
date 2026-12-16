"""教学网平台适配层的核心领域数据模型。"""

from __future__ import annotations

from pydantic import BaseModel, Field


class CourseInfo(BaseModel):
    course_id: str
    name: str
    term: str = "默认学期"
    url: str
    selected: bool = True
    last_synced_at: str | None = None


class CoursewareItem(BaseModel):
    """单份课件 / 作业附件元数据。"""

    item_key: str
    course_id: str
    course_name: str
    term: str
    title: str
    filename: str
    file_ext: str = ""  # 如 ".pdf" / ".pptx" / ".docx"
    file_category: str = "other"  # "pdf" | "ppt" | "word" | "other"
    section_path: list[str] = Field(default_factory=list)
    download_url: str
    referer_url: str = ""


class VideoItem(BaseModel):
    """单节教学视频回放元数据。"""

    item_key: str
    course_id: str
    course_name: str
    term: str
    title: str
    section_path: list[str] = Field(default_factory=lambda: ["教学视频"])
    stream_url: str = ""  # m3u8 地址、直链 MP4 URL，或 hqy_lazy 时的播放页 URL
    stream_type: str = "hls"  # "hqy_lazy" | "hls" | "direct"
    playback_page_url: str = ""
    referer_url: str = ""
    recorded_at: str = ""
    teacher: str = ""
    drm_protected: bool = False
    extra_streams: list[tuple[str, str]] = Field(default_factory=list)
