#!/usr/bin/env python3
"""
燕园课匣（PKU-CourseBox）绿色版自检与按需安装。

  python setup.py --check     # 只检查并输出 JSON，不改动任何东西
  python setup.py --install   # 下载并解压 Windows 64 位绿色版

数据目录由环境变量 PKU_COURSEBOX_HOME 决定，默认 ~/.pku-coursebox：
  <home>/app   解压后的绿色版（含 燕园课匣.exe 与内置 FFmpeg）
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.request
import zipfile
from pathlib import Path
from typing import Dict, Optional

RELEASE_TAG = "v1.1.0"
RELEASE_ZIP_URL = (
    "https://github.com/iissue777/PKU-CourseBox/releases/download/"
    f"{RELEASE_TAG}/_PKU-CourseBox_v{RELEASE_TAG.lstrip('v')}_Win64.zip"
)


def resolve_home() -> Path:
    env = os.environ.get("PKU_COURSEBOX_HOME")
    return Path(env).expanduser() if env else Path.home() / ".pku-coursebox"


def find_exe(app_dir: Path) -> Optional[Path]:
    if not app_dir.is_dir():
        return None
    # 绿色版结构为 <app>/燕园课匣/燕园课匣.exe；_internal 下还有 ffmpeg 可执行文件，需排除
    candidates = [
        p
        for p in app_dir.rglob("*.exe")
        if "_internal" not in p.parts and "unins" not in p.name.lower()
    ]
    return min(candidates, key=lambda p: len(p.parts)) if candidates else None


def inspect(home: Path) -> Dict[str, object]:
    app_dir = home / "app"
    exe = find_exe(app_dir)
    return {
        "home": str(home),
        "app_dir": str(app_dir),
        "exe": str(exe) if exe else None,
        "ready": exe is not None,
        "platform_supported": os.name == "nt",
        "release_tag": RELEASE_TAG,
    }


def download(url: str, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_suffix(dest.suffix + ".part")
    print(f"下载 {url}\n  -> {dest}", flush=True)
    with urllib.request.urlopen(url, timeout=60) as resp, part.open("wb") as fh:
        total = int(resp.headers.get("Content-Length") or 0)
        done = 0
        next_mark = 0.1
        while True:
            chunk = resp.read(1024 * 1024)
            if not chunk:
                break
            fh.write(chunk)
            done += len(chunk)
            if total and done / total >= next_mark:
                print(f"  {int(done / total * 100)}%", flush=True)
                next_mark += 0.1
    part.replace(dest)


def install(home: Path, url: str) -> int:
    if os.name != "nt":
        print("错误: 绿色版仅支持 Windows 64 位。", file=sys.stderr)
        return 2

    app_dir = home / "app"
    if find_exe(app_dir) is None:
        archive = home / f"pku-coursebox-{RELEASE_TAG}.zip"
        download(url, archive)
        print(f"解压 {archive.name}", flush=True)
        with zipfile.ZipFile(archive) as zf:
            zf.extractall(app_dir)
        archive.unlink()

    status = inspect(home)
    print(json.dumps(status, ensure_ascii=False, indent=2))
    return 0 if status["ready"] else 1


def main() -> int:
    parser = argparse.ArgumentParser(description="燕园课匣绿色版自检与按需安装")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--check", action="store_true", help="只检查，不改动环境")
    group.add_argument("--install", action="store_true", help="下载并解压绿色版")
    parser.add_argument("--url", default=RELEASE_ZIP_URL, help="绿色版 zip 下载地址（默认取官方 Release）")
    args = parser.parse_args()

    home = resolve_home()
    if args.check:
        status = inspect(home)
        print(json.dumps(status, ensure_ascii=False, indent=2))
        return 0 if status["ready"] else 1
    return install(home, args.url)


if __name__ == "__main__":
    raise SystemExit(main())
