#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""detect_segments.py — 没有时间轴时，先自动提出“候选歌曲段”，再人工/ASR 确认。

它只做粗筛：拿 features.npz 的电平曲线，把明显高于“说话底噪”的连续块找出来，
合并短空隙、丢掉太短的块，输出候选清单 + timeline.proposed.txt 草稿。

它**不做**两件事（也做不到）：
  1. 不判断“这块是不是歌”——可能是长时间高音量的朗读/游戏音；
  2. 不识别歌名——歌名要靠尾部 ASR 里主播说的「〜でした」或人工听。

所以流程是：候选 → 你（或 AI 用 ASR）确认/改名 → 再按正常流程定终点。

Usage:
    python detect_segments.py --workdir tmp/<tag>/work
    python detect_segments.py --workdir tmp/<tag>/work --threshold -24 --min-len 45
    python detect_segments.py --workdir work --out timeline.proposed.txt --auto-threshold 10
"""

import argparse
from pathlib import Path

import numpy as np


def fmt(sec):
    m = int(sec // 60)
    s = sec - m * 60
    return "%d:%02d" % (m, int(s))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--workdir", default="work")
    ap.add_argument("--out", default="timeline.proposed.txt")
    ap.add_argument("--threshold", type=float, default=None,
                    help="frames above this dB count as 'content' (default: auto)")
    ap.add_argument("--auto-threshold", type=float, default=10.0,
                    help="auto threshold = p90(db) - this value (dB)")
    ap.add_argument("--min-len", type=float, default=45.0, help="drop blocks shorter than this")
    ap.add_argument("--merge-gap", type=float, default=6.0,
                    help="merge two blocks separated by a dip shorter than this")
    ap.add_argument("--smooth", type=float, default=2.0, help="moving average window (seconds)")
    ap.add_argument("--max-merge-gap", type=float, default=45.0,
                    help="try to merge two blocks across a quiet gap up to this long")
    ap.add_argument("--merge-flatness", type=float, default=0.02,
                    help="gap is 'still music' when mean flatness is below this")
    ap.add_argument("--merge-centroid", type=float, default=1400.0,
                    help="... and mean centroid below this (Hz)")
    ap.add_argument("--fuse-tonal-gaps", action="store_true",
                    help="把『纯器乐的安静间隙』并回同一首（默认关闭：也可能把安静 MC 并进去）")
    args = ap.parse_args()

    work = Path(args.workdir)
    z = np.load(work / "features.npz")
    db = z["db"].astype(np.float64)
    flat = z["flatness"].astype(np.float64) if "flatness" in z.files else None
    cent = z["centroid"].astype(np.float64) if "centroid" in z.files else None
    hop = float(z["hop"]) if "hop" in z.files else 0.5

    k = max(1, int(round(args.smooth / hop)))
    if k > 1:
        db = np.convolve(db, np.ones(k) / k, mode="same")

    thr = args.threshold
    if thr is None:
        thr = float(np.percentile(db, 90)) - args.auto_threshold

    mask = db > thr
    blocks = []
    i = 0
    n = len(db)
    while i < n:
        if mask[i]:
            j = i
            while j + 1 < n and mask[j + 1]:
                j += 1
            blocks.append([i, j])
            i = j + 1
        else:
            i += 1

    merged = []
    for b in blocks:
        if merged and (b[0] - merged[-1][1]) * hop <= args.merge_gap:
            merged[-1][1] = b[1]
        else:
            merged.append(b)

    # 静音/低电平间隙如果仍然是“纯器乐”（flatness 低、centroid 低），说明是同一首的安静段，
    # 而不是两首之间的说话，直接并回去。
    if args.fuse_tonal_gaps and flat is not None and cent is not None:
        fused = []
        for b in merged:
            if fused:
                gap = b[0] - fused[-1][1] - 1
                if 0 < gap * hop <= args.max_merge_gap:
                    g0, g1 = fused[-1][1] + 1, b[0]
                    gf = float(np.mean(flat[g0:g1])) if g1 > g0 else 1.0
                    gc = float(np.mean(cent[g0:g1])) if g1 > g0 else 9999.0
                    if gf < args.merge_flatness and gc < args.merge_centroid:
                        fused[-1][1] = b[1]
                        continue
            fused.append(b)
        merged = fused

    keep = [b for b in merged if (b[1] - b[0] + 1) * hop >= args.min_len]
    dropped = len(merged) - len(keep)

    print("threshold %.1f dB (p90 %.1f)   hop %.2fs   blocks>%.0fs: %d (dropped %d short)"
          % (thr, float(np.percentile(z["db"], 90)), hop, args.min_len, len(keep), dropped))
    print()
    print("%-3s %-10s %-10s %8s %8s" % ("#", "start", "end", "len(s)", "mean dB"))
    lines = ["# 由 detect_segments.py 生成的候选段（歌名未知，需 ASR/人工确认）"]
    for idx, (a, b) in enumerate(keep, 1):
        t0 = a * hop
        t1 = (b + 1) * hop
        seg = db[a:b + 1]
        print("%-3d %-10s %-10s %8.1f %8.1f" % (idx, fmt(t0), fmt(t1), t1 - t0, float(seg.mean())))
        lines.append("%d. %s ??? / ???   # 候选中止于 %s（未定终点）" % (idx, fmt(t0), fmt(t1)))

    out = work / args.out
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print()
    print("草稿写入:", out)
    print("接下来：")
    print("  1) 对每个候选的尾部跑 tail_trace.py，用 0.25s 轨迹决定真正终点（SKILL.md §6-§7）")
    print("  2) 对每个候选的尾部跑 transcribe_tail.py，从「〜でした」/报曲名里补上歌名（§5）")
    print("  3) 确认后再用 timeline_to_csv.py / 手写 result.csv 进入正常切分流程")


if __name__ == "__main__":
    main()
