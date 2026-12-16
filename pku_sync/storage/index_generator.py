"""自动为每门已同步课程生成 README.md 课件与教学视频索引清单。"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any


def _format_size(num_bytes: int) -> str:
    if num_bytes <= 0:
        return "-"
    units = ["B", "KB", "MB", "GB"]
    val = float(num_bytes)
    for u in units:
        if val < 1024 or u == units[-1]:
            return f"{val:.1f} {u}"
        val /= 1024
    return f"{num_bytes} B"


def generate_course_readme(
    course_dir: Path,
    course_name: str,
    term: str,
    items: list[dict[str, Any]],
) -> Path:
    """在课程目录生成或刷新 README.md 索引文件。"""
    course_dir.mkdir(parents=True, exist_ok=True)
    readme_path = course_dir / "README.md"

    courseware = [i for i in items if i.get("item_type") == "courseware"]
    videos = [i for i in items if i.get("item_type") == "video"]

    lines = [
        f"# {course_name}",
        "",
        f"> **学期**：{term}  ",
        f"> **最近同步**：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}  ",
        f"> **已同步统计**：课件 `{len(courseware)}` 份 · 教学视频 `{len(videos)}` 节",
        "",
        "---",
        "",
        "## 一、教学课件与资料",
        "",
    ]

    if courseware:
        lines.extend(
            [
                "| 栏目 / 路径 | 文件名 | 大小 | 更新时间 |",
                "| :--- | :--- | :---: | :---: |",
            ]
        )
        for item in courseware:
            rel_link = _safe_relative_link(course_dir, Path(item["local_path"]))
            section = item.get("section_path") or "-"
            title = item.get("title") or Path(item["local_path"]).name
            size_str = _format_size(int(item.get("file_size") or 0))
            updated = (item.get("updated_at") or "")[:19].replace("T", " ")
            lines.append(f"| {section} | [{title}]({rel_link}) | {size_str} | {updated} |")
    else:
        lines.append("_暂无已同步的课件资料。_")

    lines.extend(["", "## 二、教学视频回放", ""])

    if videos:
        lines.extend(
            [
                "| 栏目 / 课程节次 | 视频文件 | 音频 (MP3) | 大小 | 更新时间 |",
                "| :--- | :--- | :---: | :---: | :---: |",
            ]
        )
        for item in videos:
            local_str = (item.get("local_path") or "").strip()
            mp3_str = (item.get("mp3_path") or "").strip()
            section = item.get("section_path") or "教学视频"
            title = item.get("title") or (Path(local_str).name if local_str else Path(mp3_str).name)
            video_cell = f"[{title}]({_safe_relative_link(course_dir, Path(local_str))})" if local_str else "-"
            mp3_cell = f"[MP3]({_safe_relative_link(course_dir, Path(mp3_str))})" if mp3_str else "-"
            size_str = _format_size(int(item.get("file_size") or 0))
            updated = (item.get("updated_at") or "")[:19].replace("T", " ")
            lines.append(
                f"| {section} | {video_cell} | {mp3_cell} | {size_str} | {updated} |"
            )
    else:
        lines.append("_暂无已同步的教学视频。_")

    lines.extend(
        [
            "",
            "---",
            "_本索引由 PKU Course Sync 自动生成，所有课程资料版权归北京大学及授课教师所有，仅限个人离线学习使用。_",
            "",
        ]
    )

    readme_path.write_text("\n".join(lines), encoding="utf-8")
    return readme_path


def _safe_relative_link(base_dir: Path, target: Path) -> str:
    try:
        rel = target.resolve().relative_to(base_dir.resolve())
        return rel.as_posix().replace(" ", "%20")
    except Exception:
        return target.as_posix().replace(" ", "%20")
