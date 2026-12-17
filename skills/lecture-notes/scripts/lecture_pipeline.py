#!/usr/bin/env python3
"""
课堂录音本地处理工具（配合 transcribe.py 使用）

子命令：
  scan            扫描目录，自动发现并配对音频 / 视频 / 配套课件
  chunk           将长音频原始转写稿按指定时长（默认 25 分钟）无损分块，便于分段对照课件精修
  merge           将精修后的各个分块无损合并为完整的精修逐字稿
  find-highlights 扫描原始转写稿，按重点与视觉指代词初筛视频抽帧时间戳
  extract-frames  使用内置 ffmpeg 从视频按时间戳批量抽取关键帧
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import imageio_ffmpeg

AUDIO_EXTS = {".mp3", ".m4a", ".wav", ".flac", ".ogg", ".aac"}
VIDEO_EXTS = {".mp4", ".mkv", ".webm", ".mov"}
SLIDE_EXTS = {".pdf", ".pptx", ".ppt", ".docx", ".doc", ".md"}

PARA_RE = re.compile(r"^\*\*\[(\d{2}):(\d{2}):(\d{2})\s*-\s*(\d{2}):(\d{2}):(\d{2})\]\*\*\s*(.*)$")


def parse_hms(h: str, m: str, s: str) -> int:
    return int(h) * 3600 + int(m) * 60 + int(s)


def format_hms(seconds: int) -> str:
    seconds = max(0, seconds)
    return f"{seconds // 3600:02d}:{(seconds % 3600) // 60:02d}:{seconds % 60:02d}"


def cmd_scan(args: argparse.Namespace) -> int:
    root = Path(args.directory).expanduser().resolve()
    if not root.exists():
        print(f"错误: 目录不存在 {root}", file=sys.stderr)
        return 1

    audios: List[Path] = []
    videos: Dict[str, Path] = {}
    slides: List[Path] = []

    for p in sorted(root.rglob("*")):
        if not p.is_file():
            continue
        # 跳过隐藏目录、虚拟环境、模型目录与常见缓存
        parts_lower = {part.lower() for part in p.parts}
        if parts_lower & {".git", ".venv", "__pycache__", "models", "node_modules", "dist", "build"}:
            continue
        ext = p.suffix.lower()
        if ext in AUDIO_EXTS:
            audios.append(p)
        elif ext in VIDEO_EXTS:
            videos[str(p.with_suffix("")).lower()] = p
        elif ext in SLIDE_EXTS:
            # 跳过常见的项目说明文件
            if p.name.lower() in {"readme.md", "handoff.md", "license.md"}:
                continue
            slides.append(p)

    items = []
    for a in audios:
        key = str(a.with_suffix("")).lower()
        matched_video = videos.get(key)
        # 同目录或父目录下的候选课件
        nearby_slides = [
            str(s)
            for s in slides
            if s.parent == a.parent or s.parent == a.parent.parent or a.parent == s.parent.parent
        ]
        items.append(
            {
                "audio": str(a),
                "size_mb": round(a.stat().st_size / 1024 / 1024, 2),
                "matched_video": str(matched_video) if matched_video else None,
                "video_size_mb": round(matched_video.stat().st_size / 1024 / 1024, 2) if matched_video else None,
                "nearby_slides": nearby_slides[:10],
            }
        )

    payload = {
        "scanned_root": str(root),
        "audio_count": len(items),
        "all_slides_count": len(slides),
        "items": items,
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


def cmd_chunk(args: argparse.Namespace) -> int:
    raw_path = Path(args.raw_md).expanduser().resolve()
    if not raw_path.is_file():
        print(f"错误: 找不到原始转写稿 {raw_path}", file=sys.stderr)
        return 1

    out_dir = Path(args.out_dir).expanduser().resolve() if args.out_dir else raw_path.parent / f"{raw_path.stem}_chunks"
    out_dir.mkdir(parents=True, exist_ok=True)

    lines = raw_path.read_text(encoding="utf-8").splitlines()
    paragraphs: List[Tuple[int, int, str]] = []
    header_lines: List[str] = []
    in_body = False

    for line in lines:
        m = PARA_RE.match(line.strip())
        if m:
            in_body = True
            start_s = parse_hms(m.group(1), m.group(2), m.group(3))
            end_s = parse_hms(m.group(4), m.group(5), m.group(6))
            paragraphs.append((start_s, end_s, line.strip()))
        elif not in_body:
            header_lines.append(line)
        elif line.strip():
            # 非时间戳正文行（兜底保留）
            if paragraphs:
                s0, e0, prev = paragraphs[-1]
                paragraphs[-1] = (s0, e0, prev + "\n" + line)
            else:
                paragraphs.append((0, 0, line))

    if not paragraphs:
        print("错误: 未在原始转写稿中解析到有效段落", file=sys.stderr)
        return 1

    chunk_sec = max(1, args.minutes) * 60
    chunks: List[List[Tuple[int, int, str]]] = []
    cur_chunk: List[Tuple[int, int, str]] = []
    cur_start: Optional[int] = None

    for item in paragraphs:
        start_s, end_s, _ = item
        if cur_start is None:
            cur_start = start_s
        if cur_chunk and (end_s - cur_start) > chunk_sec:
            chunks.append(cur_chunk)
            cur_chunk = [item]
            cur_start = start_s
        else:
            cur_chunk.append(item)
    if cur_chunk:
        chunks.append(cur_chunk)

    manifest = []
    for idx, ch in enumerate(chunks, start=1):
        c_start = ch[0][0]
        c_end = ch[-1][1]
        part_path = out_dir / f"part_{idx:02d}.md"
        body = "\n\n".join(text for _, _, text in ch) + "\n"
        part_header = (
            f"<!-- chunk {idx}/{len(chunks)} | {format_hms(c_start)} - {format_hms(c_end)} | "
            f"paragraphs={len(ch)} -->\n\n"
        )
        part_path.write_text(part_header + body, encoding="utf-8")
        manifest.append(
            {
                "part": idx,
                "path": str(part_path),
                "start": format_hms(c_start),
                "end": format_hms(c_end),
                "paragraphs": len(ch),
                "chars": len(body),
            }
        )

    meta = {
        "source": str(raw_path),
        "out_dir": str(out_dir),
        "total_chunks": len(chunks),
        "total_paragraphs": len(paragraphs),
        "header": "\n".join(header_lines).strip(),
        "chunks": manifest,
    }
    (out_dir / "manifest.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(meta, ensure_ascii=False, indent=2))
    return 0


def cmd_merge(args: argparse.Namespace) -> int:
    chunks_dir = Path(args.chunks_dir).expanduser().resolve()
    if not chunks_dir.is_dir():
        print(f"错误: 分块目录不存在 {chunks_dir}", file=sys.stderr)
        return 1

    pattern = args.pattern or "part_*_refined.md"
    files = sorted(chunks_dir.glob(pattern))
    if not files:
        files = sorted(chunks_dir.glob("part_*.md"))
    if not files:
        print(f"错误: 在 {chunks_dir} 中未找到可合并的分块文件", file=sys.stderr)
        return 1

    out_path = Path(args.out).expanduser().resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)

    parts_text: List[str] = []
    for fp in files:
        text = fp.read_text(encoding="utf-8").strip()
        # 去除内部 chunk 注释行
        text = re.sub(r"^<!--\s*chunk\b.*?-->\s*", "", text, flags=re.DOTALL).strip()
        if text:
            parts_text.append(text)

    header = [f"# {args.title}"]
    if args.subject:
        header.append(f"- **课程**：{args.subject}")
    if args.source_audio:
        header.append(f"- **原始录音**：`{Path(args.source_audio).name}`")
    if args.slides:
        header.append(f"- **对照课件**：`{args.slides}`")
        header.append(f"- **合并分段**：共 {len(parts_text)} 段（本地离线转写 + 结合课件精修）")
    else:
        header.append(f"- **合并分段**：共 {len(parts_text)} 段（本地离线转写，未经课件对照，仅做纠错）")
    header.append("")
    header.append("---")
    header.append("")
    header.append("")

    final_content = "\n".join(header) + "\n\n".join(parts_text) + "\n"
    out_path.write_text(final_content, encoding="utf-8")
    print(
        json.dumps(
            {
                "merged_file": str(out_path),
                "parts_merged": len(parts_text),
                "total_chars": len(final_content),
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def parse_time_arg(val: str) -> float:
    """将 HH:MM:SS / MM:SS / 秒数字符串解析为秒数。"""
    s = val.strip()
    if re.fullmatch(r"\d+(?:\.\d+)?", s):
        return float(s)
    parts = s.split(":")
    if len(parts) == 3:
        return int(parts[0]) * 3600 + int(parts[1]) * 60 + float(parts[2])
    if len(parts) == 2:
        return int(parts[0]) * 60 + float(parts[1])
    raise ValueError(f"无法解析时间格式: {val}")


HIGHLIGHT_HIGH_RE = re.compile(
    r"(必考|考点|考试|简答题|填空题|选择题|背下来|重点|标红|红字|画出来|记下来|一定要记|特别注意|特别强调)"
)
HIGHLIGHT_MID_RE = re.compile(
    r"(看图|这张图|右边这张|左边这张|下面这张表|表格|黑板|板书|公式|推导|图示|标识|警示牌|PPT|幻灯片|屏幕|看一下)"
)


def cmd_find_highlights(args: argparse.Namespace) -> int:
    raw_path = Path(args.raw_md).expanduser().resolve()
    if not raw_path.is_file():
        print(f"错误: 找不到原始转写稿 {raw_path}", file=sys.stderr)
        return 1

    start_limit = parse_time_arg(args.start_time) if args.start_time else 0.0
    lines = raw_path.read_text(encoding="utf-8").splitlines()

    candidates: List[Dict[str, object]] = []
    for line in lines:
        m = PARA_RE.match(line.strip())
        if not m:
            continue
        start_s = parse_hms(m.group(1), m.group(2), m.group(3))
        end_s = parse_hms(m.group(4), m.group(5), m.group(6))
        if end_s < start_limit:
            continue
        body = m.group(7).strip()
        high_hits = HIGHLIGHT_HIGH_RE.findall(body)
        mid_hits = HIGHLIGHT_MID_RE.findall(body)
        if not high_hits and not mid_hits:
            continue
        score = len(high_hits) * 3 + len(mid_hits) * 1
        # 去重保持顺序
        matched_keywords = list(dict.fromkeys(high_hits + mid_hits))
        ts_sec = min(start_s + max(2, (end_s - start_s) // 2), end_s)
        if ts_sec < start_limit:
            ts_sec = int(start_limit)
        candidates.append(
            {
                "timestamp_sec": ts_sec,
                "timestamp_hms": format_hms(ts_sec),
                "para_start": format_hms(start_s),
                "para_end": format_hms(end_s),
                "score": score,
                "matched_keywords": matched_keywords,
                "excerpt": body[:80],
            }
        )

    # 相近时间戳去重（--min-gap 窗口内保留得分更高者）
    deduped: List[Dict[str, object]] = []
    for item in candidates:
        ts = int(item["timestamp_sec"])
        if deduped and (ts - int(deduped[-1]["timestamp_sec"])) < args.min_gap:
            if int(item["score"]) > int(deduped[-1]["score"]):
                deduped[-1] = item
        else:
            deduped.append(item)

    # 若超过上限，按得分降序保留 top-K，再按时间升序输出
    if len(deduped) > args.max_frames:
        deduped = sorted(deduped, key=lambda x: (-int(x["score"]), int(x["timestamp_sec"])))[: args.max_frames]
        deduped = sorted(deduped, key=lambda x: int(x["timestamp_sec"]))

    payload = {
        "source": str(raw_path),
        "start_time": format_hms(int(start_limit)),
        "total_candidates": len(candidates),
        "selected_count": len(deduped),
        "highlights": deduped,
    }
    out_text = json.dumps(payload, ensure_ascii=False, indent=2)
    if args.out_json:
        out_json_path = Path(args.out_json).expanduser().resolve()
        out_json_path.parent.mkdir(parents=True, exist_ok=True)
        out_json_path.write_text(out_text, encoding="utf-8")
    print(out_text)
    return 0


def cmd_extract_frames(args: argparse.Namespace) -> int:
    mp4_path = Path(args.mp4_path).expanduser().resolve()
    if not mp4_path.is_file():
        print(f"错误: 找不到 MP4 文件 {mp4_path}", file=sys.stderr)
        return 1

    out_dir = Path(args.out_dir).expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    targets: List[Tuple[float, str, str]] = []
    if args.highlights_json:
        hj = json.loads(Path(args.highlights_json).expanduser().resolve().read_text(encoding="utf-8"))
        for item in hj.get("highlights", []):
            targets.append((float(item["timestamp_sec"]), str(item["timestamp_hms"]), str(item.get("excerpt", ""))))

    if args.timestamps:
        for raw_ts in args.timestamps.split(","):
            raw_ts = raw_ts.strip()
            if not raw_ts:
                continue
            sec = parse_time_arg(raw_ts)
            targets.append((sec, format_hms(int(sec)), ""))

    if not targets:
        print("错误: 请提供 --highlights-json 或 --timestamps", file=sys.stderr)
        return 1

    ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()
    frames_out: List[Dict[str, object]] = []

    for idx, (ts_sec, ts_hms, excerpt) in enumerate(targets, start=1):
        seek_sec = max(0.0, ts_sec + args.offset)
        safe_hms = format_hms(int(seek_sec)).replace(":", "-")
        jpg_path = out_dir / f"frame_{idx:02d}_{safe_hms}.jpg"
        cmd = [
            ffmpeg_exe,
            "-y",
            "-nostdin",
            "-ss",
            f"{seek_sec:.2f}",
            "-i",
            str(mp4_path),
            "-frames:v",
            "1",
            "-q:v",
            str(args.quality),
            "-loglevel",
            "error",
            str(jpg_path),
        ]
        proc = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="ignore")
        if proc.returncode != 0 or not jpg_path.is_file():
            print(f"警告: 抽帧失败 @ {ts_hms}: {proc.stderr.strip()}", file=sys.stderr)
            continue
        frames_out.append(
            {
                "index": idx,
                "timestamp_hms": format_hms(int(seek_sec)),
                "image_path": str(jpg_path),
                "size_kb": round(jpg_path.stat().st_size / 1024, 1),
                "excerpt": excerpt,
            }
        )

    print(
        json.dumps(
            {
                "mp4": str(mp4_path),
                "out_dir": str(out_dir),
                "extracted_count": len(frames_out),
                "frames": frames_out,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="课堂录音本地处理工具（扫描 / 分块 / 合并 / 抽帧）")
    sub = parser.add_subparsers(dest="command", required=True)

    p_scan = sub.add_parser("scan", help="扫描目录并配对 MP3 / MP4 / 课件")
    p_scan.add_argument("directory", help="要扫描的目录路径")
    p_scan.set_defaults(func=cmd_scan)

    p_chunk = sub.add_parser("chunk", help="按时长切分原始转写稿")
    p_chunk.add_argument("raw_md", help="transcribe.py 生成的原始 .md 路径")
    p_chunk.add_argument("--minutes", type=int, default=25, help="每块目标时长（分钟，默认 25）")
    p_chunk.add_argument("--out-dir", help="分块输出目录")
    p_chunk.set_defaults(func=cmd_chunk)

    p_merge = sub.add_parser("merge", help="合并精修后的分段为完整精修逐字稿")
    p_merge.add_argument("chunks_dir", help="包含精修分块的目录")
    p_merge.add_argument("--out", required=True, help="合并后的输出 .md 路径")
    p_merge.add_argument("--title", required=True, help="文档主标题")
    p_merge.add_argument("--subject", default="", help="课程名称")
    p_merge.add_argument("--source-audio", default="", help="源音频文件名或路径")
    p_merge.add_argument("--slides", default="", help="对照课件文件名说明")
    p_merge.add_argument("--pattern", default="part_*_refined.md", help="分块匹配模式（默认 part_*_refined.md）")
    p_merge.set_defaults(func=cmd_merge)

    p_hi = sub.add_parser("find-highlights", help="按重点与视觉指代词初筛视频抽帧时间戳")
    p_hi.add_argument("raw_md", help="transcribe.py 生成的原始 .md 路径")
    p_hi.add_argument("--start-time", default="0", help="跳过此时间之前的片段（支持 HH:MM:SS 或秒数）")
    p_hi.add_argument("--min-gap", type=int, default=25, help="相近命中时间戳合并去重窗口（秒，默认 25）")
    p_hi.add_argument("--max-frames", type=int, default=15, help="最多初筛候选帧数（默认 15）")
    p_hi.add_argument("--out-json", help="输出候选时间戳 JSON 文件路径")
    p_hi.set_defaults(func=cmd_find_highlights)

    p_ex = sub.add_parser("extract-frames", help="使用内置 ffmpeg 从 MP4 按时间戳抽取关键帧")
    p_ex.add_argument("mp4_path", help="本地 MP4 文件路径")
    p_ex.add_argument("--highlights-json", help="find-highlights 生成的 JSON 文件路径")
    p_ex.add_argument("--timestamps", help="手动指定逗号分隔的时间戳（如 01:20:10,01:35:00）")
    p_ex.add_argument("--out-dir", required=True, help="关键帧输出目录")
    p_ex.add_argument("--offset", type=float, default=0.0, help="统一偏移秒数（默认 0.0）")
    p_ex.add_argument("--quality", type=int, default=3, help="JPEG 质量 2..10（默认 3）")
    p_ex.set_defaults(func=cmd_extract_frames)

    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
