---
name: lecture-notes
description: 把课堂录音或长音频（MP3/M4A/WAV/MP4 等，支持 2 小时及以上）离线转写为带时间戳的文字，并结合配套课件精修成逐字稿与课堂笔记；若有课堂视频还可抽取关键帧做画面注释。当用户要求把上课录音转成文字、整理课堂逐字稿、课堂笔记、课程字幕，或需要从课堂视频抽帧补充笔记时使用。跨平台，完全本地离线，无需 API Key。
---

# 课堂录音转写与笔记（Lecture Notes）

本地离线转写课堂录音，再对照课件精修成逐字稿与课堂笔记。全流程不联网、不需要 API Key。

## 环境准备

1. 自检（不改动环境）：

   ```powershell
   python "<skill>/scripts/setup.py" --check
   ```

2. 若 `ready` 为 `false`，先用 `AskUserQuestion` 征得同意（说明将创建独立虚拟环境并下载约 170 MB 模型到数据目录），再安装：

   ```powershell
   python "<skill>/scripts/setup.py" --install
   ```

数据目录由环境变量 `PKU_COURSEBOX_HOME` 决定，默认 `~/.pku-coursebox`：`<home>/venv` 为独立虚拟环境，`<home>/models` 存放 `silero_vad.onnx` 与 SenseVoice int8 模型。已有模型想直接复用时，用 `PKU_COURSEBOX_MODELS` 指向现有模型目录。后续命令用 `<home>/venv` 里的 Python 执行（下称 `$PY`）。

## 标准流程

1. **扫描配对**（可选）：`$PY lecture_pipeline.py scan "<目录>"`，输出音频 / 同名视频 / 附近课件的配对 JSON。

2. **转写**：

   ```powershell
   $PY transcribe.py "<音频或文件夹>" -o "<输出目录>" --formats md
   ```

   长音频（1–2 小时）通常 2–6 分钟完成，用 Bash 调用时设 600 秒超时并后台等待通知，不要轮询。

3. **分块**：`$PY lecture_pipeline.py chunk "<原始转写稿.md>" --minutes 25`。默认 25 分钟一块，输出 `part_XX.md` 与 `manifest.json`。

4. **逐块精修**：逐个读取 `part_XX.md`，按下方「精修规则」改写后另存为 `part_XX_refined.md`。

5. **合并**：

   ```powershell
   $PY lecture_pipeline.py merge "<分块目录>" --out "<讲次>_精修逐字稿.md" --title "<标题>" --subject "<课程>" --source-audio "<音频文件名>" --slides "<课件名>"
   ```

6. **提炼课堂笔记**：基于精修逐字稿生成 `<讲次>_课堂笔记.md`。

7. **画面注释**（仅当存在配套视频）：`find-highlights` 初筛时间戳 → `extract-frames` 抽帧 → 用 Read 逐张识图 → 以纯文字行写入精修逐字稿并同步汇总进课堂笔记：

   ```text
   > **[画面注释 @ HH:MM:SS｜课件/黑板]** 画面内容描述
   ```

   没有视频时直接跳过这一步，不要伪造画面注释。

## 精修规则

- **忠实保留**：不得删减讲解内容、口头补充、例题推导与易错提醒；只修正错字、同音字、术语、标点与断句，不改写讲授逻辑。
- **去口头禅**：清理连续的无意义口头禅（如"嗯、啊、那个那个"），不改变语义。
- **有课件**：以课件为准校正术语、公式与章节名称，可按课件章节加二级/三级标题；课件中没有的内容一律不得新增。课件查不到的说法保留原样，并在课堂笔记的「待确认」里列出。
- **无课件**：只做纠错，不补充任何讲解、背景或推导。`merge` 未传 `--slides` 时会自动在文档头标注「未经课件对照」，不要手写。
- 保留时间戳行格式 `**[HH:MM:SS - HH:MM:SS]**`，不得改动时间范围。
- 处理同一课程的多节录音时按上课时间正序依次处理，课程先后与课件章节顺序相关。
- 课堂笔记按章节 / 要点 / 公式 / 作业结构化整理，只写讲过的内容。

## 常用参数

| 脚本 | 参数 | 说明 |
| --- | --- | --- |
| `transcribe.py` | `input` | 音频/视频文件或文件夹（`.mp3`/`.m4a`/`.wav`/`.flac`/`.ogg`/`.aac`/`.mp4` 等） |
| | `-o, --out` | 输出路径或目录（默认与输入同目录） |
| | `--formats` | `md`（带时间戳段落）/ `txt` / `srt`，逗号分隔 |
| | `--lang` | 默认 `zh`（支持中英混杂），可用 `auto` / `en` |
| | `--overwrite` | 批量模式强制覆盖已有结果 |
| `lecture_pipeline.py` | `scan` | 扫描目录并配对音频 / 视频 / 课件 |
| | `chunk --minutes` | 每块目标时长（默认 25 分钟） |
| | `merge --pattern` | 分块匹配模式（默认 `part_*_refined.md`） |
| | `find-highlights --max-frames` | 初筛候选帧上限（默认 15） |
| | `extract-frames --timestamps` | 手动指定逗号分隔时间戳 |

## 注意事项

- 模型与依赖都在数据目录内，不要改动应用自身的 Python 环境。
- 批量转写默认跳过已存在的结果，需要重跑时加 `--overwrite`。
- 课件优先取本地已有文件；找不到就按「无课件」降级，不要凭学科常识补内容。

## Resources

- `scripts/setup.py` — 环境自检与按需安装（`--check` / `--install`）
- `scripts/transcribe.py` — 离线转写（sherpa-onnx + Silero VAD + SenseVoice int8）
- `scripts/lecture_pipeline.py` — 扫描 / 分块 / 合并 / 抽帧
