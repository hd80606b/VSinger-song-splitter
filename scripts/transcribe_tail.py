#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""transcribe_tail.py — targeted tail ASR (context only, never a timestamp source).

This is speech recognition (faster-whisper / Whisper CTranslate2), not TTS.
Two models are expected in the workflow:
  large-v2  default, every tail window
  large-v3  second opinion when v2 keeps hallucinating on a window

Usage:
    python transcribe_tail.py --workdir work --out win_a.txt --window 420-470 --window 1005-1055

Uses faster-whisper with VAD disabled so that quiet post-song audio is still
decoded; the point is to learn WHAT is there (last lyric / "thanks" / next-song
announcement), not WHEN it ends.

Recommended model: large-v2 (large-v3 also fine). Defaults assume a local
CTranslate2 model directory; pass --model to change. On CPU use int8.
"""

import argparse
import io
import time
from pathlib import Path

import soundfile as sf
from faster_whisper import WhisperModel

SR = 16000


def fmt(t):
    m = int(t // 60)
    s = t - m * 60
    return "%d:%05.2f" % (m, s)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--workdir", default="work")
    ap.add_argument("--out", default="win.txt")
    ap.add_argument("--window", action="append", required=True, help="start-end (seconds)")
    ap.add_argument("--model", default="large-v2",
                    help="faster-whisper model name or local CTranslate2 dir; "
                         "default large-v2, use large-v3 as a second opinion "
                         "when v2 output is pure hallucination (this is ASR, not TTS)")
    ap.add_argument("--device", default="cpu")
    ap.add_argument("--compute-type", default="int8")
    ap.add_argument("--threads", type=int, default=8)
    ap.add_argument("--language", default=None, help="e.g. ja / en; omit for auto")
    ap.add_argument("--beam", type=int, default=1)
    args = ap.parse_args()

    work = Path(args.workdir)
    windows = []
    for spec in args.window:
        a, _, b = spec.partition("-")
        windows.append((float(a), float(b)))

    data, sr = sf.read(str(work / "audio16k.wav"), dtype="float32", always_2d=False)
    if data.ndim > 1:
        data = data.mean(axis=1)
    if sr != SR:
        raise SystemExit("expected 16 kHz audio16k.wav (run extract_features.py first)")

    t0 = time.time()
    model = WhisperModel(args.model, device=args.device, compute_type=args.compute_type,
                         cpu_threads=args.threads)
    print("model loaded %.1fs" % (time.time() - t0), flush=True)

    buf = io.StringIO()

    def w(line=""):
        print(line, flush=True)
        buf.write(line + "\n")

    for a, b in windows:
        seg = data[int(a * SR): int(b * SR)]
        w("\n=== WINDOW %s - %s ===" % (fmt(a), fmt(b)))
        tt = time.time()
        segments, _info = model.transcribe(
            seg,
            language=args.language,
            beam_size=args.beam,
            vad_filter=False,
            condition_on_previous_text=False,
            log_prob_threshold=-1.0,
            no_speech_threshold=0.9,
            compression_ratio_threshold=None,
        )
        for s in segments:
            text = s.text.strip()
            if text:
                w("  %s - %s  nsp=%.2f lp=%.2f  %s"
                  % (fmt(a + s.start), fmt(a + s.end), s.no_speech_prob, s.avg_logprob, text))
        w("  [%.1fs]" % (time.time() - tt))

    (work / args.out).write_text(buf.getvalue(), encoding="utf-8")
    print("\nsaved", work / args.out)


if __name__ == "__main__":
    main()
