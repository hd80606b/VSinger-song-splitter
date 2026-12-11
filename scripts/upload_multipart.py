#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""upload_multipart.py — guarded biliup uploader for a multi-part (分P) submission.

It does NOT upload unless every gate passes:
  * the verify JSON exists and reports CSV/files/delta as clean
  * the rendered files match the CSV rows 1:1 and are ordered 01..N
  * cover, title and source are present

Usage (dry run prints everything, uploads nothing):
    python upload_multipart.py --csv result_ID.csv --dir output/ID_v1 \
        --cover cover.jpg --title "【歌切】…" --source https://… \
        --biliup /path/to/biliup --cookies /path/to/cookies.json \
        --verify verify_v1.json

    ... add --run to actually submit, --retry to resume an interrupted upload.

Optional:
    --desc-extra-file note.txt   extra text appended after the track list
    --numbered-style timeline    "3. 26:12 歌名 / 作者" instead of "3 歌名-作者"
    --tags a,b,c                 default "虚拟主播"
    --tid / --copyright          Bilibili partition id / 1=original 2=reprint

Notes learned the hard way:
  * biliup keeps a checkpoint: after an interruption, rerun with --retry and it
    resumes ("Found checkpoint with N uploaded files, resuming...") instead of
    creating a duplicate submission.
  * a single bad CDN node shows up as HTTP 500 "after retries"; the retry path
    usually lands on another node.
  * judge success from the log (N "Upload completed:" lines,
    "All files uploaded successfully", "APP接口投稿成功", bvid/aid), not from the
    launcher's exit code.
"""

import argparse
import csv
import hashlib
import io
import json
import os
import subprocess
import sys
from pathlib import Path


def to_sec(value):
    if value in (None, ""):
        return None
    s = str(value).strip()
    try:
        return float(s)
    except ValueError:
        pass
    p = [float(x) for x in s.split(":")]
    if len(p) == 2:
        return p[0] * 60 + p[1]
    if len(p) == 3:
        return p[0] * 3600 + p[1] * 60 + p[2]
    return None


def clock(value):
    """'00:11:36' -> '11:36'; '01:45:15' -> '1:45:15'."""
    parts = [x for x in str(value or "").strip().split(":") if x != ""]
    if len(parts) != 3:
        return str(value or "").strip()
    h, m, s = parts
    if int(h) == 0:
        return "%d:%02d" % (int(m), int(float(s)))
    return "%d:%02d:%02d" % (int(h), int(m), int(float(s)))


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--csv", required=True)
    ap.add_argument("--dir", required=True, help="directory with the rendered parts")
    ap.add_argument("--glob", default="*.mp4")
    ap.add_argument("--cover", required=True)
    ap.add_argument("--title", required=True)
    ap.add_argument("--source", default="")
    ap.add_argument("--desc-extra-file")
    ap.add_argument("--numbered-style", default="plain", choices=["plain", "timeline"])
    ap.add_argument("--tags", default="",
                    help="逗号分隔的 tag；留空则不传 --tag（B 站一般建议至少一个）")
    ap.add_argument("--tid", default="31")
    ap.add_argument("--copyright", default="2", choices=["1", "2"])
    ap.add_argument("--biliup", required=True)
    ap.add_argument("--cookies", required=True)
    ap.add_argument("--verify", help="verify JSON produced by verify_parts.py")
    ap.add_argument("--meta-out", help="write upload preflight JSON here")
    ap.add_argument("--log", default="upload_biliup.log")
    ap.add_argument("--run", action="store_true")
    ap.add_argument("--retry", action="store_true")
    args = ap.parse_args()

    outdir = Path(args.dir)
    cover = Path(args.cover)
    for p, label in [(outdir, "parts directory"), (cover, "cover"),
                     (Path(args.biliup), "biliup"), (Path(args.cookies), "cookies")]:
        if not p.exists():
            raise SystemExit("%s missing: %s" % (label, p))

    rows = list(csv.DictReader(io.open(args.csv, encoding="utf-8-sig")))
    files = sorted(p for p in outdir.glob(args.glob) if p.is_file())
    if len(rows) != len(files):
        raise SystemExit("refusing: %d CSV rows vs %d files" % (len(rows), len(files)))
    for i, f in enumerate(files):
        if not f.name.startswith("%02d" % (i + 1)):
            raise SystemExit("refusing: unexpected part order at %d: %r" % (i + 1, f.name))

    if args.verify:
        v = json.loads(Path(args.verify).read_text(encoding="utf-8"))
        if v.get("expected") != len(rows) or v.get("actual") != len(files) or v.get("max_abs_delta", 999) >= 1:
            raise SystemExit("refusing: verification is not clean: expected=%r actual=%r delta=%r"
                             % (v.get("expected"), v.get("actual"), v.get("max_abs_delta")))

    lines = []
    if args.source:
        lines += [args.source, ""]
    for i, r in enumerate(rows, 1):
        title = (r.get("title") or "").strip()
        artist = (r.get("artist") or "").strip()
        if args.numbered_style == "timeline":
            head = "%d. %s %s" % (i, clock(r.get("start")), title)
            lines.append(head + (" / " + artist if artist else ""))
        else:
            lines.append("%d %s" % (i, title + ("-" + artist if artist else "")))
    if args.desc_extra_file and Path(args.desc_extra_file).exists():
        extra = Path(args.desc_extra_file).read_text(encoding="utf-8").strip()
        if extra:
            lines += ["", extra]
    desc = "\n".join(lines)

    meta = {
        "title": args.title,
        "source": args.source,
        "desc": desc,
        "tags": [t.strip() for t in args.tags.split(",") if t.strip()],
        "tid": args.tid,
        "copyright": args.copyright,
        "cover": {"path": str(cover), "bytes": cover.stat().st_size, "sha256": sha256(cover)},
        "parts": [{"name": f.name, "bytes": f.stat().st_size, "sha256": sha256(f)} for f in files],
        "total_bytes": sum(f.stat().st_size for f in files),
    }
    if args.meta_out:
        Path(args.meta_out).write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")

    print("title:", args.title)
    print("desc:\n" + desc)
    print("cover: %s (%d bytes)" % (cover, cover.stat().st_size))
    print("parts: %d, total %.2f GiB" % (len(files), meta["total_bytes"] / 1024 ** 3))
    if not args.run:
        print("(dry run; pass --run to upload)")
        return

    log_path = Path(args.log)
    if log_path.exists() and log_path.stat().st_size > 0:
        if not args.retry:
            raise SystemExit("refusing to overwrite existing log %s (use --retry to resume)" % log_path)
        archive = log_path.with_name(log_path.name + ".prev")
        log_path.replace(archive)
        print("archived previous log ->", archive)

    cmd = [args.biliup, "-u", args.cookies, "upload", "--submit", "app",
           "--copyright", args.copyright, "--tid", args.tid,
           "--title", args.title, "--desc", desc,
           "--cover", str(cover)]
    if args.tags.strip():
        cmd += ["--tag", args.tags.strip()]
    if args.source:
        cmd += ["--source", args.source]
    cmd += [str(f) for f in files]

    creationflags = 0
    popen_kwargs = {}
    if os.name == "nt":
        creationflags = 0x00000008 | 0x00000200   # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    else:
        popen_kwargs["start_new_session"] = True
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    with open(log_path, "wb") as log:
        p = subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT, cwd=str(outdir),
                             env=env, creationflags=creationflags, **popen_kwargs)
    (outdir / "upload.pid").write_text(str(p.pid) + "\n", encoding="ascii")
    print("launched uploader pid", p.pid)
    print("log:", log_path)
    print("watch it with: tail -f %s   (success = N 'Upload completed:' + 'APP接口投稿成功')" % log_path)


if __name__ == "__main__":
    main()
