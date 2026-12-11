#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""verify_parts.py — ffprobe every rendered part and compare with the CSV plan.

Usage:
    python verify_parts.py --csv result_<ID>.csv --dir output/<ID>_v1 --out verify_v1.json

Checks
  * number of CSV rows == number of rendered files
  * every file's real duration matches the planned duration (tolerance below)
  * reports total bytes and any part shorter than --min-duration

Exit code is non-zero when the check fails, so it can gate an upload.
"""

import argparse
import csv
import io
import json
import subprocess
from pathlib import Path


def to_sec(value):
    if value in (None, ""):
        return None
    s = str(value).strip()
    try:
        return float(s)
    except ValueError:
        pass
    parts = [float(p) for p in s.split(":")]
    if len(parts) == 2:
        return parts[0] * 60 + parts[1]
    if len(parts) == 3:
        return parts[0] * 3600 + parts[1] * 60 + parts[2]
    return None


def planned_duration(row):
    for key in ("audio_detected_duration_sec", "duration_sec", "expected_duration"):
        if row.get(key):
            v = to_sec(row[key])
            if v is not None:
                return v
    start = to_sec(row.get("start_sec") or row.get("start"))
    end = to_sec(row.get("audio_detected_end_sec") or row.get("end"))
    if start is not None and end is not None:
        return end - start
    return None


def probe_duration(path, ffprobe):
    q = subprocess.run([ffprobe, "-v", "error", "-show_entries", "format=duration",
                        "-of", "csv=p=0", str(path)],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    if q.returncode != 0:
        raise RuntimeError("ffprobe failed on %s: %s" % (path, q.stderr[-400:]))
    return float(q.stdout.strip())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--csv", required=True)
    ap.add_argument("--dir", required=True)
    ap.add_argument("--out", default=None, help="write verify.json here")
    ap.add_argument("--glob", default="*.mp4")
    ap.add_argument("--tolerance", type=float, default=1.0)
    ap.add_argument("--min-duration", type=float, default=100.0)
    ap.add_argument("--ffprobe", default="ffprobe")
    args = ap.parse_args()

    rows = list(csv.DictReader(io.open(args.csv, encoding="utf-8-sig")))
    files = sorted(p for p in Path(args.dir).glob(args.glob) if p.is_file())
    if len(rows) != len(files):
        print("FAIL: %d CSV rows vs %d files" % (len(rows), len(files)))
        raise SystemExit(1)

    parts, short, missing = [], [], []
    for i, (row, f) in enumerate(zip(rows, files), 1):
        planned = planned_duration(row)
        actual = probe_duration(f, args.ffprobe)
        if planned is None:
            missing.append(i)
        delta = (actual - planned) if planned is not None else 0.0
        official = to_sec(row.get("online_duration_sec") or row.get("online_duration"))
        parts.append({
            "n": i,
            "title": row.get("title", ""),
            "artist": row.get("artist", ""),
            "start": row.get("start", ""),
            "end": row.get("audio_detected_end") or row.get("end", ""),
            "expected_duration": planned,
            "actual_duration": actual,
            "delta": delta,
            "size": f.stat().st_size,
            "file": f.name,
            "official": official,
            "reason": row.get("boundary_reason", ""),
        })
        if actual < args.min_duration:
            short.append(i)

    max_delta = max(abs(p["delta"]) for p in parts if p["expected_duration"] is not None)
    total = sum(p["size"] for p in parts)
    res = {
        "expected": len(rows),
        "actual": len(files),
        "max_abs_delta": max_delta,
        "total_bytes": total,
        "short_under_min": short,
        "min_duration": args.min_duration,
        "parts": parts,
    }
    if args.out:
        Path(args.out).write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")

    print("parts %d/%d   max_abs_delta %.6fs   total %.2f GiB"
          % (len(files), len(rows), max_delta, total / 1024 ** 3))
    for p in parts:
        off = "" if p["official"] is None else " (official %.1f, %+.1f)" % (p["official"], p["actual_duration"] - p["official"])
        print("%02d %-34s %8.3fs%s  %d bytes  %s"
              % (p["n"], p["title"], p["actual_duration"], off, p["size"], p["file"]))
    if short:
        print("review: parts shorter than %.0fs -> %s" % (args.min_duration, short))
    if missing:
        print("FAIL: rows without a usable planned duration (need start+end or "
              "audio_detected_duration_sec) -> %s" % missing)
        raise SystemExit(1)

    ok = max_delta < args.tolerance
    if not ok:
        print("FAIL: a part is more than %.1fs off its plan" % args.tolerance)
    raise SystemExit(0 if ok else 1)


if __name__ == "__main__":
    main()
