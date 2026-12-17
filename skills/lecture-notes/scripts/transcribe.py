#!/usr/bin/env python3
"""
本地离线长音频转中文文字工具（基于 sherpa-onnx + Silero VAD + SenseVoiceSmall int8）

特性：
- 完全本地离线运行，零 API 费用，无时长/文件大小限制（支持 2 小时及以上课堂录音）
- 流式 ffmpeg 解码（内置 imageio-ffmpeg），极低内存占用，支持 mp3/m4a/wav/flac/ogg/aac/mp4 等格式
- Silero VAD 自动按语音停顿切分，SenseVoiceSmall int8 自动中英文识别与标点恢复
- 支持输出带时间戳的 Markdown（.md）、纯文本（.txt）及字幕（.srt）
- 支持单文件或整个文件夹批量转写
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import List, Optional, Tuple

import imageio_ffmpeg
import numpy as np
import sherpa_onnx

SAMPLE_RATE = 16000
WINDOW_SIZE = 512  # Silero VAD 16kHz 标准窗口大小 (32ms)
SUPPORTED_EXTS = {".mp3", ".m4a", ".wav", ".flac", ".ogg", ".aac", ".wma", ".opus", ".mp4", ".mkv", ".webm"}

SCRIPT_DIR = Path(__file__).resolve().parent
_HOME_ENV = os.environ.get("PKU_COURSEBOX_HOME")
DEFAULT_MODELS_DIR = Path(_HOME_ENV).expanduser() / "models" if _HOME_ENV else SCRIPT_DIR / "models"
_MODELS_ENV = os.environ.get("PKU_COURSEBOX_MODELS")
if _MODELS_ENV:
    DEFAULT_MODELS_DIR = Path(_MODELS_ENV).expanduser()


def format_timestamp(seconds: float) -> str:
    seconds = max(0.0, seconds)
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = int(seconds % 60)
    return f"{h:02d}:{m:02d}:{s:02d}"


def format_srt_time(seconds: float) -> str:
    seconds = max(0.0, seconds)
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = int(seconds % 60)
    ms = int(round((seconds - int(seconds)) * 1000))
    if ms >= 1000:
        ms = 999
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def find_model_files(models_dir: Path) -> Tuple[Path, Path, Path]:
    vad_model = models_dir / "silero_vad.onnx"
    if not vad_model.is_file():
        raise FileNotFoundError(f"未找到 VAD 模型: {vad_model}")

    sv_model: Optional[Path] = None
    sv_tokens: Optional[Path] = None

    # 优先查找 int8 量化模型
    for candidate in sorted(models_dir.rglob("model.int8.onnx")):
        tokens_cand = candidate.parent / "tokens.txt"
        if tokens_cand.is_file():
            sv_model = candidate
            sv_tokens = tokens_cand
            break

    # 回退到非量化模型
    if sv_model is None:
        for candidate in sorted(models_dir.rglob("model.onnx")):
            tokens_cand = candidate.parent / "tokens.txt"
            if tokens_cand.is_file():
                sv_model = candidate
                sv_tokens = tokens_cand
                break

    if sv_model is None or sv_tokens is None:
        raise FileNotFoundError(f"未在 {models_dir} 下找到 SenseVoice 模型文件 (model.int8.onnx / tokens.txt)")

    return vad_model, sv_model, sv_tokens


def probe_duration(ffmpeg_exe: str, audio_path: Path) -> Optional[float]:
    """使用 ffmpeg 解析音频总时长（秒），仅用于进度显示。"""
    try:
        proc = subprocess.run(
            [ffmpeg_exe, "-i", str(audio_path)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="ignore",
            timeout=15,
        )
        m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", proc.stderr)
        if m:
            return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    except Exception:
        pass
    return None


def create_recognizer(sv_model: Path, sv_tokens: Path, language: str, num_threads: int) -> sherpa_onnx.OfflineRecognizer:
    return sherpa_onnx.OfflineRecognizer.from_sense_voice(
        model=str(sv_model),
        tokens=str(sv_tokens),
        num_threads=num_threads,
        language=language,
        use_itn=True,
        debug=False,
    )


def create_vad(vad_model: Path, num_threads: int, max_speech_duration: float = 25.0) -> sherpa_onnx.VoiceActivityDetector:
    config = sherpa_onnx.VadModelConfig()
    config.silero_vad.model = str(vad_model)
    config.silero_vad.threshold = 0.5
    config.silero_vad.min_silence_duration = 0.5
    config.silero_vad.min_speech_duration = 0.25
    config.silero_vad.max_speech_duration = max_speech_duration
    config.silero_vad.window_size = WINDOW_SIZE
    config.sample_rate = SAMPLE_RATE
    config.num_threads = max(1, min(num_threads, 2))
    return sherpa_onnx.VoiceActivityDetector(config, buffer_size_in_seconds=120)


def decode_batch(
    recognizer: sherpa_onnx.OfflineRecognizer,
    pending: List[Tuple[float, float, np.ndarray]],
) -> List[Tuple[float, float, str]]:
    if not pending:
        return []
    streams = []
    for _, _, samples in pending:
        s = recognizer.create_stream()
        s.accept_waveform(SAMPLE_RATE, samples)
        streams.append(s)
    recognizer.decode_streams(streams)

    results: List[Tuple[float, float, str]] = []
    for (start_s, end_s, _), s in zip(pending, streams):
        text = s.result.text.strip()
        if text:
            results.append((start_s, end_s, text))
    return results


def group_into_paragraphs(
    segments: List[Tuple[float, float, str]],
    para_gap_sec: float = 6.0,
    max_para_sec: float = 90.0,
) -> List[Tuple[float, float, str]]:
    """将零碎语音片段按停顿间隔和最大时长合并成易读的自然段落。"""
    if not segments:
        return []

    paragraphs: List[Tuple[float, float, str]] = []
    cur_start, cur_end, first_text = segments[0]
    cur_texts = [first_text]

    for start_s, end_s, text in segments[1:]:
        gap = start_s - cur_end
        span = end_s - cur_start
        if gap >= para_gap_sec or span >= max_para_sec:
            paragraphs.append((cur_start, cur_end, "".join(cur_texts)))
            cur_start = start_s
            cur_end = end_s
            cur_texts = [text]
        else:
            cur_end = end_s
            # 如果前一句末尾不是标点且新句以英文字母开头，补空格
            if cur_texts and re.search(r"[A-Za-z0-9]$", cur_texts[-1]) and re.match(r"^[A-Za-z0-9]", text):
                cur_texts.append(" " + text)
            else:
                cur_texts.append(text)

    paragraphs.append((cur_start, cur_end, "".join(cur_texts)))
    return paragraphs


def write_outputs(
    audio_path: Path,
    segments: List[Tuple[float, float, str]],
    duration_sec: Optional[float],
    elapsed_sec: float,
    out_base: Path,
    formats: List[str],
) -> List[Path]:
    written: List[Path] = []
    paragraphs = group_into_paragraphs(segments)

    if "md" in formats:
        md_path = out_base.with_suffix(".md")
        lines = [
            f"# {audio_path.stem} — 课堂语音转写",
            "",
            f"- **源文件**：`{audio_path.name}`",
            f"- **音频时长**：{format_timestamp(duration_sec) if duration_sec else '未知'}",
            f"- **转写片段数**：{len(segments)} 段（合并为 {len(paragraphs)} 个自然段）",
            f"- **本地耗时**：{elapsed_sec:.1f} 秒（模型：SenseVoiceSmall int8 离线）",
            "",
            "---",
            "",
        ]
        for start_s, end_s, text in paragraphs:
            lines.append(f"**[{format_timestamp(start_s)} - {format_timestamp(end_s)}]** {text}")
            lines.append("")
        md_path.write_text("\n".join(lines), encoding="utf-8")
        written.append(md_path)

    if "txt" in formats:
        txt_path = out_base.with_suffix(".txt")
        txt_content = "\n\n".join(text for _, _, text in paragraphs) + "\n"
        txt_path.write_text(txt_content, encoding="utf-8")
        written.append(txt_path)

    if "srt" in formats:
        srt_path = out_base.with_suffix(".srt")
        srt_lines = []
        for idx, (start_s, end_s, text) in enumerate(segments, start=1):
            srt_lines.append(str(idx))
            srt_lines.append(f"{format_srt_time(start_s)} --> {format_srt_time(end_s)}")
            srt_lines.append(text)
            srt_lines.append("")
        srt_path.write_text("\n".join(srt_lines), encoding="utf-8")
        written.append(srt_path)

    return written


def transcribe_file(
    audio_path: Path,
    out_base: Path,
    formats: List[str],
    recognizer: sherpa_onnx.OfflineRecognizer,
    vad_model: Path,
    num_threads: int,
    batch_size: int = 8,
) -> List[Path]:
    ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()
    duration_sec = probe_duration(ffmpeg_exe, audio_path)
    vad = create_vad(vad_model, num_threads=num_threads)

    print(f"\n开始转写: {audio_path}", flush=True)
    if duration_sec:
        print(f"音频时长: {format_timestamp(duration_sec)} ({duration_sec:.1f}s)", flush=True)

    cmd = [
        ffmpeg_exe,
        "-nostdin",
        "-i",
        str(audio_path),
        "-f",
        "f32le",
        "-acodec",
        "pcm_f32le",
        "-ac",
        "1",
        "-ar",
        str(SAMPLE_RATE),
        "-loglevel",
        "error",
        "pipe:1",
    ]

    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    assert proc.stdout is not None

    t0 = time.perf_counter()
    segments: List[Tuple[float, float, str]] = []
    pending: List[Tuple[float, float, np.ndarray]] = []
    buffer = np.empty(0, dtype=np.float32)
    total_samples_read = 0
    last_report_time = t0

    chunk_bytes = SAMPLE_RATE * 4 * 5  # 每次从 ffmpeg 读取约 5 秒音频

    try:
        while True:
            raw = proc.stdout.read(chunk_bytes)
            if not raw:
                break
            samples = np.frombuffer(raw, dtype=np.float32)
            total_samples_read += len(samples)
            if len(buffer) > 0:
                samples = np.concatenate([buffer, samples])

            offset = 0
            n = len(samples)
            while offset + WINDOW_SIZE <= n:
                vad.accept_waveform(samples[offset : offset + WINDOW_SIZE])
                offset += WINDOW_SIZE
            buffer = samples[offset:]

            while not vad.empty():
                seg = vad.front
                start_s = seg.start / SAMPLE_RATE
                seg_samples = np.asarray(seg.samples, dtype=np.float32)
                end_s = start_s + len(seg_samples) / SAMPLE_RATE
                vad.pop()
                pending.append((start_s, end_s, seg_samples))

                if len(pending) >= batch_size:
                    segments.extend(decode_batch(recognizer, pending))
                    pending.clear()

            now = time.perf_counter()
            if now - last_report_time >= 5.0:
                pos_sec = total_samples_read / SAMPLE_RATE
                elapsed = now - t0
                if duration_sec and duration_sec > 0:
                    pct = min(100.0, pos_sec * 100.0 / duration_sec)
                    print(
                        f"  进度: {pct:5.1f}% [{format_timestamp(pos_sec)} / {format_timestamp(duration_sec)}] "
                        f"| 已识别 {len(segments)} 段 | 耗时 {elapsed:.1f}s",
                        flush=True,
                    )
                else:
                    print(
                        f"  进度: {format_timestamp(pos_sec)} | 已识别 {len(segments)} 段 | 耗时 {elapsed:.1f}s",
                        flush=True,
                    )
                last_report_time = now

        # 处理末尾剩余缓冲并 flush VAD
        if len(buffer) > 0:
            padded = np.zeros(WINDOW_SIZE, dtype=np.float32)
            padded[: len(buffer)] = buffer
            vad.accept_waveform(padded)
        vad.flush()

        while not vad.empty():
            seg = vad.front
            start_s = seg.start / SAMPLE_RATE
            seg_samples = np.asarray(seg.samples, dtype=np.float32)
            end_s = start_s + len(seg_samples) / SAMPLE_RATE
            vad.pop()
            pending.append((start_s, end_s, seg_samples))

        if pending:
            segments.extend(decode_batch(recognizer, pending))
            pending.clear()
    finally:
        proc.stdout.close()
        stderr_out = proc.stderr.read().decode("utf-8", errors="ignore") if proc.stderr else ""
        ret = proc.wait()
        if ret != 0:
            raise RuntimeError(f"ffmpeg 解码失败 (exit {ret}): {stderr_out.strip()}")

    actual_duration = duration_sec or (total_samples_read / SAMPLE_RATE)
    elapsed = time.perf_counter() - t0
    written = write_outputs(audio_path, segments, actual_duration, elapsed, out_base, formats)

    rtf = elapsed / actual_duration if actual_duration > 0 else 0.0
    print(
        f"完成! 音频 {format_timestamp(actual_duration)}, 本地耗时 {elapsed:.1f}s (RTF={rtf:.3f}), "
        f"共 {len(segments)} 段",
        flush=True,
    )
    for p in written:
        print(f"  输出: {p}", flush=True)
    return written


def main() -> int:
    default_threads = min(max((os.cpu_count() or 4) // 2, 4), 8)
    parser = argparse.ArgumentParser(
        description="本地离线长音频转中文文字工具 (sherpa-onnx + Silero VAD + SenseVoiceSmall int8)"
    )
    parser.add_argument("input", help="输入音频文件或包含音频的文件夹路径")
    parser.add_argument("-o", "--out", help="输出路径（单文件时可指定输出文件路径或目录；批量时指定输出目录）")
    parser.add_argument(
        "--formats",
        default="md",
        help="输出格式，逗号分隔，可选 md,txt,srt（默认: md）",
    )
    parser.add_argument(
        "--lang",
        default="zh",
        choices=["zh", "auto", "en", "yue", "ja", "ko"],
        help="识别语言，中文课堂推荐默认 zh（仍支持中英混杂），也可设为 auto（默认: zh）",
    )
    parser.add_argument(
        "--threads",
        type=int,
        default=default_threads,
        help=f"CPU 推理线程数（默认: {default_threads}）",
    )
    parser.add_argument(
        "--models-dir",
        default=str(DEFAULT_MODELS_DIR),
        help=f"模型目录（默认: {DEFAULT_MODELS_DIR}）",
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="批量模式下覆盖已存在的转写文件",
    )

    args = parser.parse_args()
    input_path = Path(args.input).expanduser().resolve()
    if not input_path.exists():
        print(f"错误: 找不到路径 {input_path}", file=sys.stderr)
        return 1

    formats = [fmt.strip().lower() for fmt in args.formats.split(",") if fmt.strip()]
    valid_formats = {"md", "txt", "srt"}
    if not formats or any(f not in valid_formats for f in formats):
        print(f"错误: 不支持的输出格式 {args.formats}，可选 md,txt,srt", file=sys.stderr)
        return 1

    vad_model, sv_model, sv_tokens = find_model_files(Path(args.models_dir))
    print(f"加载离线模型: {sv_model.name} (threads={args.threads}, lang={args.lang})...", flush=True)
    recognizer = create_recognizer(sv_model, sv_tokens, language=args.lang, num_threads=args.threads)

    if input_path.is_file():
        if args.out:
            out_arg = Path(args.out).expanduser().resolve()
            if out_arg.is_dir() or str(args.out).endswith(("/", "\\")):
                out_arg.mkdir(parents=True, exist_ok=True)
                out_base = out_arg / input_path.stem
            else:
                out_arg.parent.mkdir(parents=True, exist_ok=True)
                out_base = out_arg.with_suffix("")
        else:
            out_base = input_path.with_suffix("")

        transcribe_file(input_path, out_base, formats, recognizer, vad_model, args.threads)
        return 0

    # 目录批量模式
    audio_files = sorted(
        p for p in input_path.iterdir() if p.is_file() and p.suffix.lower() in SUPPORTED_EXTS
    )
    if not audio_files:
        print(f"目录 {input_path} 中未找到支持的音频文件。", file=sys.stderr)
        return 1

    out_dir = Path(args.out).expanduser().resolve() if args.out else input_path
    out_dir.mkdir(parents=True, exist_ok=True)
    print(f"批量模式: 共找到 {len(audio_files)} 个音频文件", flush=True)

    for idx, af in enumerate(audio_files, start=1):
        out_base = out_dir / af.stem
        primary_out = out_base.with_suffix(f".{formats[0]}")
        if primary_out.exists() and not args.overwrite:
            print(f"[{idx}/{len(audio_files)}] 跳过已存在: {primary_out.name}", flush=True)
            continue
        print(f"[{idx}/{len(audio_files)}] 处理: {af.name}", flush=True)
        transcribe_file(af, out_base, formats, recognizer, vad_model, args.threads)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
