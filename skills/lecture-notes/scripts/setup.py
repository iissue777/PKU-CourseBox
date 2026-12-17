#!/usr/bin/env python3
"""
离线转写环境自检与按需安装。

  python setup.py --check     # 只检查并输出 JSON，不改动任何东西
  python setup.py --install   # 创建独立虚拟环境、安装依赖、下载模型

数据目录由环境变量 PKU_COURSEBOX_HOME 决定，默认 ~/.pku-coursebox：
  <home>/venv     独立虚拟环境（sherpa-onnx / numpy / imageio-ffmpeg）
  <home>/models   silero_vad.onnx 与 SenseVoice int8 模型
可用 PKU_COURSEBOX_MODELS 单独指定模型目录（复用已有模型时避免搬迁）。
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tarfile
import urllib.request
from pathlib import Path
from typing import Dict, List, Optional

VAD_URL = "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/silero_vad.onnx"
SENSEVOICE_URL = (
    "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/"
    "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17.tar.bz2"
)
PIP_PACKAGES = ["sherpa-onnx", "numpy", "imageio-ffmpeg"]


def resolve_home() -> Path:
    env = os.environ.get("PKU_COURSEBOX_HOME")
    return Path(env).expanduser() if env else Path.home() / ".pku-coursebox"


def resolve_models_dir(home: Path) -> Path:
    env = os.environ.get("PKU_COURSEBOX_MODELS")
    return Path(env).expanduser() if env else home / "models"


def venv_python(home: Path) -> Path:
    return home / "venv" / ("Scripts" if os.name == "nt" else "bin") / ("python.exe" if os.name == "nt" else "python")


def find_sensevoice(models_dir: Path) -> Optional[Path]:
    for candidate in sorted(models_dir.rglob("model.int8.onnx")):
        if (candidate.parent / "tokens.txt").is_file():
            return candidate
    return None


def inspect(home: Path) -> Dict[str, object]:
    models_dir = resolve_models_dir(home)
    py = venv_python(home)
    missing: List[str] = []

    if not py.is_file():
        missing.append("venv")
    if not (models_dir / "silero_vad.onnx").is_file():
        missing.append("silero_vad.onnx")
    if find_sensevoice(models_dir) is None:
        missing.append("sensevoice-int8")

    return {
        "home": str(home),
        "venv_python": str(py),
        "models_dir": str(models_dir),
        "ready": not missing,
        "missing": missing,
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


def install(home: Path) -> int:
    py = venv_python(home)
    if not py.is_file():
        print(f"创建虚拟环境 {home / 'venv'}", flush=True)
        subprocess.run([sys.executable, "-m", "venv", str(home / "venv")], check=True)

    print(f"安装依赖: {', '.join(PIP_PACKAGES)}", flush=True)
    subprocess.run([str(py), "-m", "pip", "install", "--upgrade", *PIP_PACKAGES], check=True)

    models_dir = resolve_models_dir(home)
    if not (models_dir / "silero_vad.onnx").is_file():
        download(VAD_URL, models_dir / "silero_vad.onnx")

    if find_sensevoice(models_dir) is None:
        archive = home / "sensevoice.tar.bz2"
        download(SENSEVOICE_URL, archive)
        print(f"解压 {archive.name}", flush=True)
        with tarfile.open(archive, "r:bz2") as tf:
            tf.extractall(models_dir)
        archive.unlink()

    status = inspect(home)
    print(json.dumps(status, ensure_ascii=False, indent=2))
    return 0 if status["ready"] else 1


def main() -> int:
    parser = argparse.ArgumentParser(description="离线转写环境自检与按需安装")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--check", action="store_true", help="只检查，不改动环境")
    group.add_argument("--install", action="store_true", help="创建虚拟环境、安装依赖并下载模型")
    args = parser.parse_args()

    home = resolve_home()
    if args.check:
        status = inspect(home)
        print(json.dumps(status, ensure_ascii=False, indent=2))
        return 0 if status["ready"] else 1
    return install(home)


if __name__ == "__main__":
    raise SystemExit(main())
