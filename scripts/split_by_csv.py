#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
按 CSV 计划用 ffmpeg **重编码**切分音视频（不是 -c copy）。

为什么重编码：流复制只能落在关键帧上，平台端会出现开头卡帧、时长与计划差几十毫秒、
甚至上传后被跳过。重编码（libx264 crf18 + AAC192k + faststart）代价是慢一点，换来干净的起点。

用法示例：
  python3 split_by_csv.py --input live.mp4 --csv result.csv --outdir output/ID_v1
  python3 split_by_csv.py --input live.mp4 --csv result.csv --outdir output/ID_v1 --format mp3
  python3 split_by_csv.py --input audio.m4a --csv result.csv --outdir out_audio

CSV 需要：title（可选）、start（HH:MM:SS 或秒）、
        audio_detected_end_sec（或 audio_detected_end），或 online_estimated_end_sec。
同目录已有同名格式文件时默认拒绝覆盖（加 --force 强制）。
"""

import argparse
import csv
import os
import re
import subprocess
import sys
import unicodedata


def parse_time_to_seconds(value):
    """将时间字符串解析为秒数（支持秒数、MM:SS、HH:MM:SS 及带小数点）。"""
    s = str(value).strip()
    if not s:
        return None

    if re.fullmatch(r"\d+(\.\d+)?", s):
        return float(s)

    parts = s.split(":")
    try:
        parts = [float(p) for p in parts]
    except ValueError:
        return None

    if len(parts) == 2:
        return parts[0] * 60 + parts[1]
    if len(parts) == 3:
        return parts[0] * 3600 + parts[1] * 60 + parts[2]

    return None


def sanitize_filename(s, max_len=60):
    """清理字符串，使其可安全用于文件名。"""
    if not s:
        return ""
    s = unicodedata.normalize("NFC", s)
    s = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", s)
    s = s.strip(". ")
    if len(s) > max_len:
        s = s[:max_len].rstrip()
    return s


def get_end_seconds(row, end_source, duration_sec):
    """
    根据 end_source 选择歌曲结束时间（秒）。
    优先级：audio_detected_end_sec > online_estimated_end_sec > duration_sec
    """
    if end_source == "online":
        val = row.get("online_estimated_end_sec", "")
        if val not in ("", None):
            result = parse_time_to_seconds(val)
            if result is not None:
                return result

        val = row.get("audio_detected_end_sec", "")
        if val not in ("", None):
            result = parse_time_to_seconds(val)
            if result is not None:
                return result

        return duration_sec

    # end_source == "audio"（默认）
    val = row.get("audio_detected_end_sec", "")
    if val not in ("", None):
        result = parse_time_to_seconds(val)
        if result is not None:
            return result

    val = row.get("online_estimated_end_sec", "")
    if val not in ("", None):
        result = parse_time_to_seconds(val)
        if result is not None:
            return result

    return duration_sec


def get_duration_sec(input_path, ffprobe="ffprobe"):
    """用 ffprobe 获取媒体总时长（秒）。"""
    cmd = [
        ffprobe,
        "-v", "error",
        "-show_entries", "format=duration",
        "-of", "csv=p=0",
        str(input_path),
    ]
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(f"ffprobe 失败: {result.stderr.strip()}")
    return float(result.stdout.strip())


def get_media_info(input_path, ffprobe="ffprobe"):
    """返回 (has_video, has_audio)，用于决定 map/编码参数。"""
    cmd = [ffprobe, "-v", "error", "-show_entries", "stream=codec_type",
           "-of", "csv=p=0", str(input_path)]
    r = subprocess.run(cmd, capture_output=True, text=True)
    kinds = [x.strip() for x in (r.stdout or "").splitlines() if x.strip()]
    return ("video" in kinds, "audio" in kinds)


def main():
    parser = argparse.ArgumentParser(
        description="按 CSV 计划重编码切分音视频（libx264 crf18 + AAC192k）"
    )
    parser.add_argument(
        "--input", required=True,
        help="原始音视频文件路径（mp4/mkv/mp3 等）",
    )
    parser.add_argument(
        "--csv", required=True,
        help="切片计划 CSV（至少含 start 与 audio_detected_end_sec/audio_detected_end）",
    )
    parser.add_argument(
        "--outdir", default="output",
        help="输出目录（默认 output/）",
    )
    parser.add_argument(
        "--format", default="mp4",
        help="输出容器格式（默认 mp4，也可用 mkv/mp3/wav 等）",
    )
    parser.add_argument(
        "--end-source", default="audio", choices=["audio", "online"],
        help="结束时间来源：audio=音频检测（默认），online=线上推算",
    )
    parser.add_argument(
        "--no-title", action="store_true",
        help="文件名不包含歌名，仅用序号（如 01.mp4）",
    )
    parser.add_argument(
        "--ffmpeg", default="ffmpeg",
        help="ffmpeg 可执行文件路径（默认取 PATH 里的 ffmpeg）",
    )
    parser.add_argument(
        "--ffprobe", default="ffprobe",
        help="ffprobe 可执行文件路径（默认取 PATH 里的 ffprobe）",
    )
    parser.add_argument(
        "--force", action="store_true",
        help="输出目录非空时也继续（默认拒绝，避免误覆盖已切好的版本）",
    )

    args = parser.parse_args()

    input_path = args.input
    csv_path = args.csv
    outdir = args.outdir
    ext = args.format.lstrip(".")

    if not os.path.isfile(input_path):
        print(f"错误：找不到输入文件 {input_path}", file=sys.stderr)
        sys.exit(1)

    if not os.path.isfile(csv_path):
        print(f"错误：找不到 CSV 文件 {csv_path}", file=sys.stderr)
        sys.exit(1)

    os.makedirs(outdir, exist_ok=True)

    if not args.force:
        existing = [n for n in os.listdir(outdir) if n.lower().endswith("." + ext)]
        if existing:
            print(
                f"错误：输出目录 {outdir} 里已有 {len(existing)} 个 .{ext} 文件，"
                f"拒绝覆盖（换一个 _v2 目录，或加 --force）",
                file=sys.stderr,
            )
            sys.exit(1)

    # 读取 CSV
    with open(csv_path, "r", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        rows = list(reader)

    if not rows:
        print("CSV 为空，无歌曲可切分。", file=sys.stderr)
        sys.exit(1)

    # 获取总时长（最后一首歌的回退用）
    duration_sec = get_duration_sec(input_path, args.ffprobe)
    has_video, has_audio = get_media_info(input_path, args.ffprobe)
    if not has_video and not has_audio:
        print(f"错误：{input_path} 里既没有视频也没有音频流", file=sys.stderr)
        sys.exit(1)
    if not has_video:
        print(f"提示：{input_path} 没有视频流，将按纯音频切分（容器 {ext}）")

    success = 0
    failed = 0

    for i, row in enumerate(rows):
        start_sec = parse_time_to_seconds(row.get("start", ""))
        if start_sec is None:
            print(f"  [{i + 1:02d}] 跳过：start 时间为空或无法解析", file=sys.stderr)
            failed += 1
            continue

        end_sec = get_end_seconds(row, args.end_source, duration_sec)

        if end_sec <= start_sec:
            print(f"  [{i + 1:02d}] 跳过：结束时间 <= 开始时间", file=sys.stderr)
            failed += 1
            continue

        # 构造文件名
        if args.no_title:
            base = f"{i + 1:02d}"
        else:
            title = sanitize_filename(row.get("title", ""))
            base = f"{i + 1:02d}_{title}" if title else f"{i + 1:02d}"
        filename = f"{base}.{ext}"

        out_path = os.path.join(outdir, filename)

        # ffmpeg 上传平台稳定切分：重新编码，避免非关键帧切割导致开头卡帧/上传后被跳过
        # -ss 在 -i 之前，保持原脚本的快速定位方式；重新编码会生成干净的起始关键帧
        # -movflags +faststart 让 mp4 更适合网页/平台播放与转码
        cut_duration = end_sec - start_sec
        cmd = [args.ffmpeg, "-y", "-ss", f"{start_sec:.3f}", "-i", str(input_path),
               "-t", f"{cut_duration:.3f}"]
        if has_video:
            cmd += ["-map", "0:v:0", "-map", "0:a?",
                    "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
                    "-pix_fmt", "yuv420p"]
            if has_audio:
                cmd += ["-c:a", "aac", "-b:a", "192k"]
        else:
            cmd += ["-vn", "-map", "0:a:0"]
            if ext in ("mp3",):
                cmd += ["-c:a", "libmp3lame", "-b:a", "192k"]
            elif ext in ("wav",):
                cmd += ["-c:a", "pcm_s16le"]
            else:
                cmd += ["-c:a", "aac", "-b:a", "192k"]
        if ext in ("mp4", "mov", "m4a"):
            cmd += ["-movflags", "+faststart"]
        cmd += [out_path]

        result = subprocess.run(cmd, capture_output=True)
        if result.returncode == 0:
            print(f"  [{i + 1:02d}] OK  {filename}")
            success += 1
        else:
            print(f"  [{i + 1:02d}] FAIL {filename}", file=sys.stderr)
            failed += 1

    print(f"\n完成：成功 {success}，失败 {failed}，输出目录 {outdir}/")


if __name__ == "__main__":
    main()
