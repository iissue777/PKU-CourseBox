#!/usr/bin/env python3
"""
课堂音视频云端归档辅助工具（个人使用，配合网盘与 NotebookLM 上传）

子命令：
  pack      将音频（及同讲次视频，如有）打包为 .zip 供上传网盘
  finalize  仅在确认上传成功后执行：移动音频到归档目录、删除本地视频与临时文件
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import zipfile
from pathlib import Path
from typing import List


def cmd_pack(args: argparse.Namespace) -> int:
    mp3_path = Path(args.audio).expanduser().resolve() if args.audio else None
    mp4_path = Path(args.video).expanduser().resolve() if args.video else None

    files_to_pack: List[Path] = []
    for path, label in ((mp3_path, "音频"), (mp4_path, "视频")):
        if path is None:
            continue
        if not path.is_file():
            print(f"错误: 找不到{label}文件 {path}", file=sys.stderr)
            return 1
        files_to_pack.append(path)

    if not files_to_pack:
        print("错误: 至少需要提供 --audio 或 --video 之一", file=sys.stderr)
        return 1

    if args.out_zip:
        zip_path = Path(args.out_zip).expanduser().resolve()
    else:
        base = files_to_pack[0]
        zip_path = base.parent / f"{base.stem}_archive.zip"

    zip_path.parent.mkdir(parents=True, exist_ok=True)
    # 音视频已是压缩编码，level 1 兼顾轻微压缩与打包速度
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=1) as zf:
        for fp in files_to_pack:
            zf.write(fp, arcname=fp.name)

    print(
        json.dumps(
            {
                "zip_path": str(zip_path),
                "zip_size_mb": round(zip_path.stat().st_size / 1024 / 1024, 2),
                "packed_files": [fp.name for fp in files_to_pack],
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def cmd_finalize(args: argparse.Namespace) -> int:
    if not args.upload_verified:
        print(
            "安全中止: 必须先确认上传成功并传入 --upload-verified，才能删除本地视频与执行归档收尾。",
            file=sys.stderr,
        )
        return 2

    dest_dir = Path(args.dest_dir).expanduser().resolve()
    dest_dir.mkdir(parents=True, exist_ok=True)

    actions = {"moved_audio": None, "deleted_video": None, "cleaned": []}

    if args.audio:
        audio_path = Path(args.audio).expanduser().resolve()
        if audio_path.is_file():
            dest = dest_dir / audio_path.name
            if audio_path != dest:
                shutil.move(str(audio_path), str(dest))
            actions["moved_audio"] = str(dest)

    if args.video:
        video_path = Path(args.video).expanduser().resolve()
        if video_path.is_file():
            video_path.unlink()
            actions["deleted_video"] = str(video_path)

    for extra in args.cleanup or []:
        ep = Path(extra).expanduser().resolve()
        if ep.is_file():
            ep.unlink()
            actions["cleaned"].append(str(ep))
        elif ep.is_dir():
            shutil.rmtree(ep)
            actions["cleaned"].append(str(ep))

    print(json.dumps(actions, ensure_ascii=False, indent=2))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="课堂音视频云端归档辅助工具")
    sub = parser.add_subparsers(dest="command", required=True)

    p_pack = sub.add_parser("pack", help="将音频/视频打包为 .zip 供上传网盘")
    p_pack.add_argument("--audio", help="音频文件路径")
    p_pack.add_argument("--video", help="同讲次视频文件路径（可选）")
    p_pack.add_argument("--out-zip", help="输出 zip 路径（默认与音频同目录）")
    p_pack.set_defaults(func=cmd_pack)

    p_fin = sub.add_parser("finalize", help="确认上传成功后移动音频并删除本地视频及临时文件")
    p_fin.add_argument("--dest-dir", required=True, help="音频归档目标目录（显式指定，不使用默认路径）")
    p_fin.add_argument("--audio", help="要移动的音频路径")
    p_fin.add_argument("--video", help="要删除的本地视频路径")
    p_fin.add_argument("--cleanup", nargs="*", help="需顺带清理的临时文件/目录")
    p_fin.add_argument("--upload-verified", action="store_true", help="必须确认上传成功后才传入此开关")
    p_fin.set_defaults(func=cmd_finalize)

    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
