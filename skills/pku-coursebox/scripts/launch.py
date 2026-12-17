#!/usr/bin/env python3
"""
拉起燕园课匣桌面窗口。

登录与下载选择全部由用户在内置窗口完成，本脚本不读取、不保存任何凭据。
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

from setup import find_exe, resolve_home


def main() -> int:
    parser = argparse.ArgumentParser(description="拉起燕园课匣桌面窗口")
    parser.add_argument("--exe", help="直接指定 exe 路径（默认在 PKU_COURSEBOX_HOME/app 下查找）")
    args = parser.parse_args()

    if os.name != "nt":
        print(
            json.dumps(
                {"launched": False, "reason": "燕园课匣绿色版仅支持 Windows 64 位。"},
                ensure_ascii=False,
                indent=2,
            )
        )
        return 2

    exe = Path(args.exe).expanduser().resolve() if args.exe else find_exe(resolve_home() / "app")
    if exe is None or not exe.is_file():
        print(
            json.dumps(
                {
                    "launched": False,
                    "reason": "未找到 燕园课匣.exe，请先运行 setup.py --install",
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 1

    flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    proc = subprocess.Popen([str(exe)], cwd=str(exe.parent), creationflags=flags, close_fds=True)
    print(
        json.dumps(
            {
                "launched": True,
                "exe": str(exe),
                "pid": proc.pid,
                "next_step": "在窗口内点击「内置窗口登录 IAAA」完成登录，再刷新课程并选择要下载的课件或视频。",
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
