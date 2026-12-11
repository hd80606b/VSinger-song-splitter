#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tail_trace.py — 0.25 s run-length trace: the ONLY evidence allowed to set an endpoint.

Usage:
    python tail_trace.py --workdir work --windows windows.txt
    python tail_trace.py --workdir work --window whole:3400-3600
    python tail_trace.py --workdir work --window 1:420-470 --window 2:1005-1055

windows.txt format (one per line, '#' for comments):
    01 song name : 420-470
    02 another   : 1005-1055

Each row prints, per run of similar loudness:
    start - end  LEVEL  seconds  mean/min dB | mean flatness  mean centroid Hz

How to read it (see SKILL.md §4):
    音乐还在       mean -13..-25 dB with natural variation
    开始淡出       sustained -40..-55 dB, or a slide to -60..-90 dB
    硬降 / 静音    jump to -80..-95 dB or exactly -200 dB (digital silence)
    主播说话       -20..-35 dB but irregular, flatness ~0.02..0.15, centroid >1.5 kHz
    纯器乐/片尾BGM  -20..-45 dB, flatness ~0.000..0.02, centroid 300..1200 Hz
"""

import argparse
from pathlib import Path

import numpy as np
import soundfile as sf

SR = 16000
HOP = 0.25


def bucket(db):
    if db > -30:
        return "LOUD"
    if db > -40:
        return "MID "
    if db > -55:
        return "LOW "
    if db > -80:
        return "FLR "
    return "SIL "


def fmt(sec):
    m = int(sec // 60)
    s = sec - m * 60
    return "%d:%05.2f" % (m, s)


def to_sec(text):
    """'420' -> 420.0, '7:00' -> 420.0, '1:06:40' -> 4000.0"""
    s = str(text).strip()
    try:
        return float(s)
    except ValueError:
        pass
    parts = [float(x) for x in s.split(":")]
    if len(parts) == 2:
        return parts[0] * 60 + parts[1]
    if len(parts) == 3:
        return parts[0] * 3600 + parts[1] * 60 + parts[2]
    raise ValueError("cannot parse time: %r" % text)


def parse_windows(args, path):
    def add(spec):
        spec = spec.strip()
        try:  # no label: '420-470' or '7:00-7:50' or '1:06:40-1:07:10'
            a, _, b = spec.partition("-")
            wins.append(("window", to_sec(a), to_sec(b)))
            return
        except ValueError:
            pass
        label, _, rng = spec.partition(":")   # label:start-end
        a, _, b = rng.partition("-")
        wins.append((label.strip() or "window", to_sec(a), to_sec(b)))

    wins = []
    for spec in args.window:
        add(spec)
    if path:
        for line in Path(path).read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            add(line)
    if not wins:
        raise SystemExit("no windows given (use --window or --windows)")
    return wins


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--workdir", default="work")
    ap.add_argument("--window", action="append", default=[], help="label:start-end")
    ap.add_argument("--windows", help="file with label:start-end lines")
    ap.add_argument("--smooth", type=float, default=0.0,
                    help="optional moving average over N frames to suppress single-frame wiggles")
    args = ap.parse_args()

    work = Path(args.workdir)
    data, sr = sf.read(str(work / "audio16k.wav"), dtype="float32", always_2d=False)
    if data.ndim > 1:
        data = data.mean(axis=1)
    if sr != SR:
        print("note: audio16k.wav is %d Hz (expected %d); using the file's own rate" % (sr, SR))
    hop = int(sr * HOP)
    freqs = np.fft.rfftfreq(hop, 1.0 / sr)
    hann = np.hanning(hop).astype(np.float32)

    for label, t0, t1 in parse_windows(args, args.windows):
        print("\n=== %s  [%s - %s] ===" % (label, fmt(t0), fmt(t1)))
        seg = data[int(t0 * sr): int(t1 * sr)]
        n = max(0, (len(seg) - hop) // hop + 1)
        times = np.empty(n)
        dbs = np.empty(n)
        fl = np.empty(n)
        ce = np.empty(n)
        for i in range(n):
            s = seg[i * hop: i * hop + hop]
            s = s - s.mean()
            dbs[i] = 20.0 * np.log10(float(np.sqrt(np.mean(s * s)) + 1e-12))
            spec = np.abs(np.fft.rfft(s * hann)) + 1e-12
            p = spec * spec
            g = float(np.exp(np.mean(np.log(p))))
            m = float(np.mean(p))
            fl[i] = (g / m) if m > 0 else 0.0
            ce[i] = float(np.sum(freqs * spec) / np.sum(spec))
            times[i] = t0 + i * HOP
        if args.smooth and args.smooth > 1:
            k = int(args.smooth)
            dbs = np.convolve(dbs, np.ones(k) / k, mode="same")

        i = 0
        while i < n:
            key = bucket(dbs[i])
            j = i
            while j + 1 < n and bucket(dbs[j + 1]) == key:
                j += 1
            if (j - i + 1) >= 2 or key in ("SIL ", "FLR "):
                print("%s - %s  %-4s %5.1fs  mean %6.1f  min %6.1f  | flat %.3f cent %5.0f"
                      % (fmt(times[i]), fmt(times[j] + HOP), key.strip(), (j - i + 1) * HOP,
                         float(dbs[i: j + 1].mean()), float(dbs[i: j + 1].min()),
                         float(fl[i: j + 1].mean()), float(ce[i: j + 1].mean())))
            i = j + 1


if __name__ == "__main__":
    main()
