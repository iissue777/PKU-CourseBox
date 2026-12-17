#!/usr/bin/env python3
"""把 skills/ 下的技能打包为可安装的 zip 归档（顶层目录即技能名）。

  python tools/package_skills.py                     # 仅打包通用技能
  python tools/package_skills.py --include-personal  # 额外打包个人云端技能
"""

from __future__ import annotations

import argparse
import zipfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SKILLS_DIR = REPO_ROOT / "skills"
OUT_DIR = REPO_ROOT / "dist_skills"
PERSONAL_SKILLS = {"lecture-cloud-archive"}


def package(skill_dir: Path) -> Path:
    out_zip = OUT_DIR / f"{skill_dir.name}.zip"
    with zipfile.ZipFile(out_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for path in sorted(skill_dir.rglob("*")):
            if not path.is_file() or "__pycache__" in path.parts or path.suffix == ".pyc":
                continue
            zf.write(path, arcname=str(Path(skill_dir.name) / path.relative_to(skill_dir)))
    return out_zip


def main() -> int:
    parser = argparse.ArgumentParser(description="打包 skills/ 下的技能为 zip 归档")
    parser.add_argument("--include-personal", action="store_true", help="同时打包个人云端技能")
    args = parser.parse_args()

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    for skill_dir in sorted(p for p in SKILLS_DIR.iterdir() if p.is_dir()):
        if skill_dir.name in PERSONAL_SKILLS and not args.include_personal:
            print(f"跳过个人技能: {skill_dir.name}")
            continue
        out_zip = package(skill_dir)
        print(f"{skill_dir.name} -> {out_zip} ({round(out_zip.stat().st_size / 1024, 1)} KB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
