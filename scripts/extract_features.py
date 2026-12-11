#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""extract_features.py — decode mono 16 kHz audio and build acoustic features.

Usage:
    python extract_features.py --input live.mp4 --workdir work/

Outputs in --workdir:
    probe.json        ffprobe metadata
    audio16k.wav      mono 16 kHz PCM (the only audio the later steps read)
    features.npz      db / flatness / centroid at --hop seconds
    map_summary.txt   rough ">-45 dB" regions (locator only, never an endpoint)

Why 16 kHz mono: every later step (RMS trace, ASR) reads this one file, so
timings across tools are in exactly the same clock.
"""

import argparse
import json
import subprocess
import time
from pathlib import Path

import numpy as np
import soundfile as sf


def run(cmd):
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")


def fmt(sec):
    m = int(sec // 60)
    s = sec - m * 60
    return "%d:%05.2f" % (m, s)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", required=True)
    ap.add_argument("--workdir", default="work")
    ap.add_argument("--sr", type=int, default=16000)
    ap.add_argument("--hop", type=float, default=0.5)
    ap.add_argument("--win", type=float, default=0.5)
    ap.add_argument("--ffmpeg", default="ffmpeg")
    ap.add_argument("--ffprobe", default="ffprobe")
    ap.add_argument("--region-db", type=float, default=-45.0,
                    help="threshold for the rough region map (default -45 dB)")
    ap.add_argument("--min-region", type=float, default=5.0,
                    help="ignore regions shorter than this (seconds)")
    args = ap.parse_args()

    src = Path(args.input)
    work = Path(args.workdir)
    work.mkdir(parents=True, exist_ok=True)

    probe = run([args.ffprobe, "-v", "error", "-print_format", "json",
                 "-show_format", "-show_streams", str(src)])
    info = json.loads(probe.stdout or "{}")
    (work / "probe.json").write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")
    print("duration:", info.get("format", {}).get("duration"), "size:", info.get("format", {}).get("size"))
    for s in info.get("streams", []):
        print(" ", s.get("codec_type"), s.get("codec_name"), s.get("width"), s.get("height"),
              s.get("sample_rate"), s.get("channels"))

    wav = work / "audio16k.wav"
    t0 = time.time()
    subprocess.run([args.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                    "-i", str(src), "-vn", "-ac", "1", "-ar", str(args.sr),
                    "-c:a", "pcm_s16le", str(wav)], check=True)
    print("decoded %.1fs -> %s" % (time.time() - t0, wav))

    data, sr = sf.read(str(wav), dtype="float32", always_2d=False)
    if data.ndim > 1:
        data = data.mean(axis=1)
    hop = int(sr * args.hop)
    win = int(sr * args.win)
    freqs = np.fft.rfftfreq(win, 1.0 / sr)
    hann = np.hanning(win).astype(np.float32)
    n = max(0, (len(data) - win) // hop + 1)
    db = np.empty(n, dtype=np.float32)
    flat = np.empty(n, dtype=np.float32)
    cent = np.empty(n, dtype=np.float32)
    for i in range(n):
        seg = data[i * hop: i * hop + win]
        seg = seg - seg.mean()
        rms = float(np.sqrt(np.mean(seg * seg)) + 1e-12)
        db[i] = 20.0 * np.log10(rms)
        spec = np.abs(np.fft.rfft(seg * hann)) + 1e-12
        p = spec * spec
        g = float(np.exp(np.mean(np.log(p))))
        a = float(np.mean(p))
        flat[i] = (g / a) if a > 0 else 0.0
        cent[i] = float(np.sum(freqs * spec) / np.sum(spec))

    np.save(work / "db.npy", db)
    np.savez(work / "features.npz", db=db, flatness=flat, centroid=cent, hop=args.hop, sr=sr)
    print("frames %d  db %.1f..%.1f  (%.2fs audio)" % (n, float(db.min()), float(db.max()), len(data) / sr))

    lines, runs, i = [], [], 0
    while i < n:
        if db[i] > args.region_db:
            j = i
            while j + 1 < n and db[j + 1] > args.region_db:
                j += 1
            if (j - i + 1) * args.hop >= args.min_region:
                runs.append((i, j))
            i = j + 1
        else:
            i += 1
    for a_, b_ in runs:
        lines.append("%s - %s  (%.1fs) mean %.1f dB"
                     % (fmt(a_ * args.hop), fmt((b_ + 1) * args.hop),
                        (b_ - a_ + 1) * args.hop, float(db[a_: b_ + 1].mean())))
    (work / "map_summary.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("regions >%.0f dB: %d (see map_summary.txt)" % (args.region_db, len(runs)))


if __name__ == "__main__":
    main()
