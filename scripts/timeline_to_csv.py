#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""timeline_to_csv.py — parse a human-written timeline file into a CSV skeleton.

This is the bridge between "the AI reads your timeline.txt" and "split_by_csv.py
reads result.csv". It only fills in the START side; the end is decided later by
acoustic tracing (see SKILL.md §6-§7).

Accepted line shapes (tolerant on purpose, mixed formats are fine):

    1. 11:36 そばかす / JUDY AND MARY
    2   1:05:58 Scarlet Ballet / May'n
    - 26:12 回レ！雪月花 - 原田ひとみ／茅野愛衣／小倉唯
    11:36 そばかす                  (no number, no artist)
    ## any line starting with # is a comment
    （空行忽略；一整行里找不到 "数字:数字" 的行会被当成备注跳过并提示）

Usage:
    python timeline_to_csv.py --timeline timeline.txt --out result_<ID>.csv
    python timeline_to_csv.py --timeline timeline.txt --out result_ID.csv --extra

--extra 会把没有序号的行也收进来，作为“附属P”（compare_status=extra_clip_unlisted）。
"""

import argparse
import csv
import re
import unicodedata
from pathlib import Path

# 数字:数字 或 数字:数字:数字（NFKC 归一后只需要半角）
CLOCK = re.compile(r"(?<!\d)(\d{1,2})\s*[:：]\s*(\d{2})(?:\s*[:：]\s*(\d{2}))?(?!\d)")
# 行首序号：'1.'、'1)'、'1'、'7.'（NFKC 后）或者 '-' '・' '*' 这类项目符
LEAD_NUM = re.compile(r"^\s*\d{1,3}\s*[.、)．\-–—]?\s*$")
BULLETS = {"-", "‐", "–", "—", "・", "*", "•"}

FIELDS = [
    "n", "title", "artist", "start", "start_sec",
    "audio_detected_end", "audio_detected_end_sec",
    "audio_detected_duration", "audio_detected_duration_sec",
    "online_duration", "online_duration_sec",
    "online_estimated_end", "online_estimated_end_sec",
    "deviation_from_expected_sec", "audio_minus_online_sec", "abs_diff_sec",
    "compare_status", "audio_method", "threshold_db", "end_buffer_sec",
    "online_source", "online_url", "boundary_reason",
]


def hms(sec):
    h = int(sec // 3600)
    m = int((sec - h * 3600) // 60)
    s = sec - h * 3600 - m * 60
    return "%02d:%02d:%06.3f" % (h, m, s)


def split_title_artist(rest):
    """'歌名 / 作者'、'歌名 - 作者'、'歌名（作者）' 都尽量拆开。

    优先带空格的 "/" 和 " - "（作者可能是「A／B／C」多歌手，空格分隔符更容易切对）；
    没有再试紧凑的 "/"；最后才当括号里的作者。
    """
    rest = rest.strip()
    title, artist = rest, ""
    for sep in (" / ", " - ", " – ", " — ", "｜", " | "):
        if sep in rest:
            a, _, b = rest.partition(sep)
            if a.strip() and b.strip():
                title, artist = a.strip(), b.strip()
                break
    else:
        for sep in ("/", "／"):
            if sep in rest:
                a, _, b = rest.partition(sep)
                if a.strip() and b.strip():
                    title, artist = a.strip(), b.strip()
                    break
        else:
            m = re.search(r"[（(]([^（()）]+)[)）]\s*$", rest)
            if m and rest[: m.start()].strip():
                title, artist = rest[: m.start()].strip(), m.group(1).strip()
    # 作者后面常见的括号注记（作曲/版本）去掉，避免带进简介和 CSV
    artist = re.sub(r"\s*[（(][^（()）]*[)）]\s*$", "", artist).strip()
    title = re.sub(r"\s+", " ", title).strip()
    return title, artist


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--timeline", required=True, help="human-written timeline text file")
    ap.add_argument("--out", required=True, help="CSV to write (e.g. result_<ID>.csv)")
    ap.add_argument("--extra", action="store_true",
                    help="also keep lines without a leading number as extra clips")
    args = ap.parse_args()

    lines = Path(args.timeline).read_text(encoding="utf-8-sig").splitlines()
    rows, skipped, last = [], [], -1.0
    numbered = 0

    for raw in lines:
        line = unicodedata.normalize("NFKC", raw).strip()
        if not line or line.startswith("#") or line.startswith("//"):
            continue
        m = CLOCK.search(line)
        if not m:
            skipped.append(line)
            continue
        h_or_m, s, maybe_s = m.group(1), m.group(2), m.group(3)
        if maybe_s is not None:          # HH:MM:SS
            start_sec = int(h_or_m) * 3600 + int(s) * 60 + int(maybe_s)
            clock = "%d:%02d:%02d" % (int(h_or_m), int(s), int(maybe_s))
        else:                            # MM:SS
            start_sec = int(h_or_m) * 60 + int(s)
            clock = "00:%02d:%02d" % (int(h_or_m), int(s))

        head = line[: m.start()]
        is_numbered = bool(LEAD_NUM.match(head)) or head.strip() in BULLETS
        orig = raw.strip()
        om = CLOCK.search(unicodedata.normalize("NFKC", orig))
        rest_src = orig[om.end():] if om else line[m.end():]
        rest = rest_src.strip(" \t-–—~〜:：")
        title, artist = split_title_artist(rest)
        if not title:
            skipped.append(line)
            continue
        if not is_numbered and not args.extra:
            skipped.append(line)
            continue

        if start_sec <= last:
            print("WARN: %r 的起点 %s 没比上一首晚（时间轴顺序或数字写错了？）" % (title, clock))
        last = start_sec
        numbered += 1
        rows.append({
            "n": numbered,
            "title": title,
            "artist": artist,
            "start": clock,
            "start_sec": "%.3f" % start_sec,
            "compare_status": "extra_clip_unlisted" if not is_numbered else "start_only_pending_end",
        })

    if not rows:
        raise SystemExit("没有解析出任何曲目，检查 timeline 里是否每行都有 MM:SS 或 HH:MM:SS")

    out = Path(args.out)
    with out.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)

    print("parsed %d entries -> %s" % (len(rows), out))
    for r in rows:
        print("  %2s  %s  %-30s %s" % (r["n"], r["start"], r["title"], r["artist"]))
    if skipped:
        print("\nskipped %d line(s) (no MM:SS / no leading number):" % len(skipped))
        for s in skipped:
            print("  ", s)
    print("\n下一步：给每首填 audio_detected_end_sec / audio_detected_duration_sec（见 SKILL.md §6-§8）")


if __name__ == "__main__":
    main()
