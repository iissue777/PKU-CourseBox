---
name: pku-coursebox
description: 拉起燕园课匣（PKU-CourseBox）桌面窗口，用于从北京大学教学网 course.pku.edu.cn 增量同步本人已选修课程的课件与课堂回放视频。当用户要求下载或同步北大教学网课件、课堂回放、课程视频，或提到燕园课匣、PKU-CourseBox、教学网抓取时使用。仅支持 Windows 64 位；登录与下载选择由用户在内置窗口完成，本技能不读取也不保存任何凭据。
---

# 燕园课匣（PKU-CourseBox）

通过绿色免安装版拉起课匣桌面窗口，把课件与课堂回放视频同步到本地。**登录、课程选择、文件挑选全部由用户在内置窗口完成**，本技能只负责环境自检、按需安装与拉起窗口。

## 平台限制

仅支持 Windows 64 位。检测到非 Windows 平台时，直接说明限制并停止，不要尝试源码运行。

## 步骤

1. 自检（不改动环境）：

   ```powershell
   python "<skill>/scripts/setup.py" --check
   ```

2. 若 `ready` 为 `false`，先用 `AskUserQuestion` 征得同意（说明将下载约 70 MB 绿色版到数据目录），再安装：

   ```powershell
   python "<skill>/scripts/setup.py" --install
   ```

3. 拉起窗口：

   ```powershell
   python "<skill>/scripts/launch.py"
   ```

4. 告知用户后续操作：在窗口右上角点击「内置窗口登录 IAAA」完成统一身份认证（支持二次验证）→ 点击「刷新课程」→ 按学期/课程挑选课件或视频开始下载。下载队列、网速与进度在窗口内实时展示。

不要尝试代用户登录、粘贴 Cookie 或调用本地 REST 接口驱动下载——IAAA 认证必须由用户在内置窗口完成。

## 数据目录

由环境变量 `PKU_COURSEBOX_HOME` 决定，默认 `~/.pku-coursebox`：

- `<home>/app` 解压后的绿色版（含 `燕园课匣.exe` 与内置 FFmpeg）

## 下载归档结构

默认根目录 `~/Documents/PKU_Courses`，按 `<学期>/<课程名>/<栏目>/<文件名>` 归档。学期、课程名、栏目均保留教学网原文，课程名会自动清洗冗长编号前缀。增量状态由应用内 SQLite 记录，重复下载会自动跳过。

## 使用边界

仅用于同步**本人已选修课程**的个人离线学习备份。课件与课堂实录版权归北京大学及授课教师所有，不得二次传播或商用；遇到受保护流会自动跳过，不绕过任何权限控制或 DRM。

## Resources

- `scripts/setup.py` — 环境自检与按需安装（`--check` / `--install`）
- `scripts/launch.py` — 拉起桌面窗口
