---
name: lecture-cloud-archive
description: 个人用：把课堂录音与视频打包上传 Google Drive、归档本地文件，并把精修逐字稿同步到 NotebookLM 笔记本。当用户明确要求上传课堂录音或视频到网盘、把录音归档到科目目录、或把逐字稿加入 NotebookLM 时使用。需要本机已安装并登录 gdrive 与 notebooklm CLI；没有这些工具的用户不适用。
---

# 课堂音视频云端归档（个人用）

把课堂音视频上传网盘、收尾本地文件，并把精修逐字稿送进 NotebookLM。**本技能依赖个人云端环境，不随通用包分发。**

## 前置条件

- `gdrive` 指全路径 `C:\Users\yang2\.gemini\antigravity\bin\gdrive.cmd`（不在 bash PATH 中，调用时用全路径）；`notebooklm` CLI 已在 PATH。
- 登录态失效时分别运行 `gdrive auth login` / `notebooklm login`。
- 执行外网命令前提醒用户确认代理处于 TUN 模式（虚拟网卡模式）。

## 课程归属

- 7 门课程及 NotebookLM 笔记本 ID 以 Qoder 全局配置 `C:\Users\yang2\.qoder-cn\AGENTS.md` 为准。
- 无法从路径或文件名唯一确定课程归属时，用 `AskUserQuestion` 询问：属于哪门课 / 新建课程 / 非课程录音。
- **非课程录音**：不进 NotebookLM、不移动音频、不删除视频。
- 课程专属精修规则见各科目文件夹的 `AGENTS.md`。

## 课件补齐（本地没有时）

1. 检查 `D:\AntigravityWorkspace\<科目>\NotebookLM\` 是否已有对应讲次课件；**已有则直接读取对照**，不重复转换、不重复上传。
2. 没有且本次提供了课件时：
   - `.ppt`/`.pptx` 先转 `.pdf`；
   - `.pdf` 用 MinerU 转 `.docx`：`python "C:\Users\yang2\.gemini\antigravity\scripts\mineru_ocr.py" "<pdf_path>" --formats docx`；
   - 将 `.pdf` 与 `.docx` 归档到 `D:\AntigravityWorkspace\<科目>\NotebookLM\` 并清理中间目录；
   - `notebooklm source add -n <ID> "<docx_path>"` 上传课件；`gdrive` 同步 `.pdf` 至 `2026秋季学期/<科目>/`。

## 步骤

1. **打包**：

   ```powershell
   python "<skill>/scripts/archive_media.py" pack --audio "<录音>" --video "<同讲次视频，可选>"
   ```

2. **上传音视频**：把 zip 上传到 `2026秋季学期/<科目>/课堂音视频/`（子目录不存在则创建）。

3. **确认上传成功**：核对返回的有效 File ID 与文件大小。**未确认成功前不得执行下一步**。

4. **本地收尾**：

   ```powershell
   python "<skill>/scripts/archive_media.py" finalize --dest-dir "D:\AntigravityWorkspace\<科目>\课堂录音" --audio "<录音>" --video "<本地视频>" --cleanup "<临时zip>" "<原始转写稿>" "<分块目录>" "<抽帧目录>" "<highlights.json>" --upload-verified
   ```

   缺少 `--upload-verified` 时脚本会直接中止。

5. **同步双份文档到网盘**：把 `<讲次>_精修逐字稿.md` 与 `<讲次>_课堂笔记.md` 上传到 `Antigravity产出/课程学习与作业/<科目>/`（母目录 ID `17B-S7SdTz1HTbLHYDKid7lm7_dmxTY-f`，无该科目子目录则创建）。

6. **上传 NotebookLM**：只上传**精修逐字稿**，不要上传课堂笔记或课件，避免同一节课内容重复干扰检索：

   ```powershell
   notebooklm source add -n <ID> "D:\AntigravityWorkspace\<科目>\NotebookLM\<讲次>_精修逐字稿.md"
   ```

   提问使用 `notebooklm ask -n <ID> "问题"`，不要使用 `ask --new`。

7. **刷新总目录索引**：更新云盘根目录 `目录.md`（File ID `1F9XVj4SkbOaz5oW_KmQxH2DtokVaFrPE`），下载修改后用 `gdrive mutate update` 原地更新。

## 安全红线

- 上传返回非 0 退出码、报空间不足或没有有效 File ID 时，**严禁删除本地视频**，立即用 `AskUserQuestion` 提示用户处理。
- 网盘空间不足时，询问是否只同步到 NotebookLM。

## Resources

- `scripts/archive_media.py` — `pack` 打包 / `finalize` 归档收尾
