"""Windows 路径安全清洗、Content-Disposition 文件名解码与长路径保护。"""

from __future__ import annotations

import os
import re
from pathlib import Path
from urllib.parse import unquote, urlparse

# 常见 MIME Type 到文件扩展名映射
_CONTENT_TYPE_EXT_MAP = {
    "application/pdf": ".pdf",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": ".pptx",
    "application/vnd.ms-powerpoint": ".ppt",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
    "application/msword": ".doc",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": ".xlsx",
    "application/vnd.ms-excel": ".xls",
    "application/zip": ".zip",
    "application/x-zip-compressed": ".zip",
    "application/x-rar-compressed": ".rar",
    "application/x-7z-compressed": ".7z",
    "text/plain": ".txt",
    "text/markdown": ".md",
    "text/csv": ".csv",
    "video/mp4": ".mp4",
    "audio/mpeg": ".mp3",
    "image/png": ".png",
    "image/jpeg": ".jpg",
}

_KNOWN_EXT_RE = re.compile(
    r"\.(pdf|pptx?|docx?|xlsx?|zip|rar|7z|gz|tar|txt|md|csv|mp4|mp3|wav|png|jpe?g|ipynb|py|c|cpp|m)$",
    re.IGNORECASE,
)

# Windows 禁止用于文件名的字符
_ILLEGAL_CHARS_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_WHITESPACE_RE = re.compile(r"\s+")
_WINDOWS_RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def sanitize_name(name: str, max_length: int = 120, fallback: str = "未命名") -> str:
    """将任意标题或文件名清洗为跨平台（尤其 Windows）安全的单段名称。"""
    if not name:
        return fallback

    cleaned = _ILLEGAL_CHARS_RE.sub("_", name)
    cleaned = _WHITESPACE_RE.sub(" ", cleaned).strip(" .")
    if not cleaned:
        cleaned = fallback

    # 避免 Windows 保留设备名
    stem, dot, ext = cleaned.partition(".")
    if stem.upper() in _WINDOWS_RESERVED_NAMES:
        cleaned = f"_{cleaned}"

    if len(cleaned) > max_length:
        if "." in cleaned and not cleaned.endswith("."):
            base, ext_part = os.path.splitext(cleaned)
            if len(ext_part) <= 15:
                allowed = max(1, max_length - len(ext_part))
                cleaned = base[:allowed].rstrip(" .") + ext_part
            else:
                cleaned = cleaned[:max_length].rstrip(" .")
        else:
            cleaned = cleaned[:max_length].rstrip(" .")

    return cleaned or fallback


def parse_content_disposition(header_value: str | None) -> str | None:
    """解析 HTTP Content-Disposition 响应头中的真实文件名（兼容 RFC 5987 与传统格式）。"""
    if not header_value:
        return None

    # 优先匹配 RFC 5987: filename*=UTF-8''...
    match_ext = re.search(
        r"filename\*\s*=\s*(?:UTF-8|utf-8)''([^;]+)",
        header_value,
        flags=re.IGNORECASE,
    )
    if match_ext:
        return unquote(match_ext.group(1).strip().strip('"'))

    # 兼容普通 filename="..." 或 filename=...
    match_plain = re.search(
        r'filename\s*=\s*"([^"]+)"|filename\s*=\s*([^;]+)',
        header_value,
        flags=re.IGNORECASE,
    )
    if match_plain:
        raw = (match_plain.group(1) or match_plain.group(2) or "").strip()
        decoded = unquote(raw)
        # 尝试修复 latin-1 误解码的 UTF-8/GBK 中文
        try:
            latin_bytes = decoded.encode("latin-1")
            for enc in ("utf-8", "gbk"):
                try:
                    return latin_bytes.decode(enc)
                except UnicodeDecodeError:
                    continue
        except UnicodeEncodeError:
            pass
        return decoded

    return None


def infer_file_extension(
    *,
    final_url: str = "",
    content_type: str = "",
    first_bytes: bytes = b"",
) -> str:
    """按优先级推断文件真实后缀：最终重定向 URL -> HTTP Content-Type -> 文件头魔数。"""
    if final_url:
        path = unquote(urlparse(final_url).path)
        m = _KNOWN_EXT_RE.search(path)
        if m:
            return "." + m.group(1).lower()

    if content_type:
        mime = content_type.split(";", 1)[0].strip().lower()
        if mime in _CONTENT_TYPE_EXT_MAP:
            return _CONTENT_TYPE_EXT_MAP[mime]

    if first_bytes:
        if first_bytes.startswith(b"%PDF-"):
            return ".pdf"
        if first_bytes.startswith(b"PK\x03\x04"):
            # Office OpenXML (pptx/docx/xlsx) 均为 zip 容器，默认给 .pptx/.zip
            if b"ppt/" in first_bytes:
                return ".pptx"
            if b"word/" in first_bytes:
                return ".docx"
            if b"xl/" in first_bytes:
                return ".xlsx"
            return ".zip"
        if first_bytes.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
            return ".ppt"
        if len(first_bytes) >= 8 and first_bytes[4:8] == b"ftyp":
            return ".mp4"
        if first_bytes.startswith(b"\x89PNG"):
            return ".png"
        if first_bytes.startswith(b"\xff\xd8\xff"):
            return ".jpg"

    return ""


def clean_course_folder_name(course_name: str) -> str:
    """去除北大 Blackboard 课程名前缀编号（如 26271-00086-...-00-1: ）与尾部重复学期。"""
    name = (course_name or "").strip()
    # 去掉形如 "26271-00086-00431133-230****131-00-1: " 的前缀
    name = re.sub(r"^[0-9A-Za-z_*()-]+:\s*", "", name)
    # 去掉尾部 "(26-27学年第1学期)" 等已由上级目录体现的学期标注
    name = re.sub(r"[（(]\d{2,4}[-–]\d{2,4}学年第[123一二三]学期[)）]\s*$", "", name)
    return sanitize_name(name.strip() or course_name, max_length=60, fallback="未命名课程")


def build_course_path(
    root_dir: str | Path,
    term: str,
    course_name: str,
    section_path: list[str],
    filename: str | None = None,
) -> Path:
    """构建规范化的课程归档路径：根目录 / 学期 / 课程名 / 栏目与子目录 / 文件名。"""
    parts = [
        sanitize_name(term or "默认学期", max_length=40, fallback="默认学期"),
        clean_course_folder_name(course_name),
    ]
    for seg in section_path:
        if seg and seg.strip():
            parts.append(sanitize_name(seg, max_length=50))

    target = Path(root_dir).joinpath(*parts)
    if filename:
        target = target / sanitize_name(filename, max_length=120)

    return target


def to_long_path(path: Path) -> Path:
    """在 Windows 下对超过 240 字符的绝对路径自动添加 \\\\?\\ 前缀防止写入报错。"""
    abs_path = path.resolve()
    if os.name == "nt":
        path_str = str(abs_path)
        if len(path_str) >= 240 and not path_str.startswith("\\\\?\\"):
            return Path(f"\\\\?\\{path_str}")
    return abs_path
