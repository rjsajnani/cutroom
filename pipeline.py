#!/usr/bin/env python3
"""Local UI adapter for the vendored, MIT-licensed shorts-generator clipper.

The default path actually executes upstream crop_clip_local. Selection is
editorial: this adapter does not claim an AI ranked the chosen timestamps.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import math
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import types

ROOT = Path(__file__).resolve().parent
VENDOR = ROOT / "vendor" / "ai-youtube-shorts-generator"
REVISION = "948a6bee0190d5bf7360263668530bfc3534b9ec"


def run(command: list[str]) -> None:
    subprocess.run(command, check=True)


def probe(path: Path) -> dict:
    return json.loads(subprocess.check_output([
        "ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json", str(path)
    ], text=True))


def load_upstream_clipper():
    # A scoped import executes the unmodified local module and its config,
    # without executing package __init__ (which imports unrelated cloud APIs).
    base = VENDOR / "shorts_generator"
    for name, directory in (("shorts_generator", base), ("shorts_generator.local", base / "local")):
        package = types.ModuleType(name)
        package.__path__ = [str(directory)]
        sys.modules[name] = package
    name = "shorts_generator.local.clipper"
    spec = importlib.util.spec_from_file_location(name, base / "local" / "clipper.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--start", required=True, type=float, help="Source seconds, inclusive")
    parser.add_argument("--end", required=True, type=float, help="Source seconds, exclusive")
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--crop-x", type=float, default=None,
                        help="Optional manual crop centre as percentage of source width; default uses upstream face tracking")
    parser.add_argument("--fit", choices=("portrait", "contain"), default="portrait",
                        help="Preserve the full landscape image in a portrait canvas with contain")
    args = parser.parse_args()
    source = args.source.expanduser().resolve()
    output = args.output.expanduser().resolve()
    if not source.is_file():
        parser.error(f"Source does not exist: {source}")
    if source == output:
        parser.error("Output must differ from source")
    if not all(math.isfinite(x) for x in (args.start, args.end)) or args.start < 0 or args.end <= args.start:
        parser.error("Require finite values and 0 <= start < end")
    if args.crop_x is not None and (not math.isfinite(args.crop_x) or not 0 <= args.crop_x <= 100):
        parser.error("crop-x must be between 0 and 100")
    source_info = probe(source)
    source_duration = float(source_info["format"]["duration"])
    if args.end > source_duration + 0.15:
        parser.error(f"End {args.end:.3f}s exceeds source duration {source_duration:.3f}s")
    output.parent.mkdir(parents=True, exist_ok=True)
    began = time.monotonic()
    duration = min(args.end, source_duration) - args.start
    clipper = load_upstream_clipper()
    print(json.dumps({"stage": "extract", "start": args.start, "end": args.end}), flush=True)
    with tempfile.TemporaryDirectory(prefix=".clip-engine-", dir=output.parent) as temp:
        prepared = Path(temp) / "source-slice.mp4"
        # Input seeking avoids decoding a one-hour podcast for every clip.
        run([
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-ss", f"{args.start:.3f}", "-i", str(source), "-t", f"{duration:.3f}",
            "-map", "0:v:0", "-map", "0:a:0?", "-vf", "scale=w='min(iw,1280)':h=-2",
            "-c:v", "libx264", "-preset", "fast",
            "-crf", "18", "-c:a", "aac", "-b:a", "160k", str(prepared)
        ])
        if args.fit == "contain":
            cut = Path(temp) / "upstream-cut.mp4"
            clipper._cut_subclip(str(prepared), 0.0, duration, str(cut))
            run([
                "ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(cut),
                "-vf", "scale=1080:1920:force_original_aspect_ratio=decrease:force_divisible_by=2,pad=1080:1920:(ow-iw)/2:(oh-ih)/2:black,setsar=1",
                "-c:v", "libx264", "-preset", "fast", "-crf", "19", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", str(output)
            ])
            mode = "contain"
            upstream_call = "shorts_generator.local.clipper._cut_subclip"
        elif args.crop_x is None:
            print(json.dumps({"stage": "reframe", "engine": "upstream OpenCV face tracking"}), flush=True)
            upstream_output = Path(temp) / "upstream-reframed.mp4"
            clipper.crop_clip_local(str(prepared), 0.0, duration, "9:16", str(upstream_output))
            # Upstream OpenCV emits MPEG-4 Part 2; make the UI's MP4 playable
            # in Chromium and Hyperframes without changing the tracked crop.
            run([
                "ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(upstream_output),
                "-c:v", "libx264", "-preset", "fast", "-crf", "19", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", str(output)
            ])
            mode = "upstream-face-tracking"
            upstream_call = "shorts_generator.local.clipper.crop_clip_local"
        else:
            print(json.dumps({"stage": "reframe", "engine": "manual FFmpeg", "crop_x": args.crop_x}), flush=True)
            # Still execute the upstream cutting code; a manual inspector edit
            # explicitly replaces automatic face selection with this crop.
            cut = Path(temp) / "upstream-cut.mp4"
            clipper._cut_subclip(str(prepared), 0.0, duration, str(cut))
            video = next(s for s in probe(cut)["streams"] if s["codec_type"] == "video")
            width, height = int(video["width"]), int(video["height"])
            if width / height >= 9 / 16:
                crop_h = height - height % 2
                crop_w = int(crop_h * 9 / 16) // 2 * 2
            else:
                crop_w = width - width % 2
                crop_h = int(crop_w * 16 / 9) // 2 * 2
            left = int(max(0, min(width - crop_w, width * args.crop_x / 100 - crop_w / 2))) // 2 * 2
            top = (height - crop_h) // 2
            run([
                "ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(cut),
                "-vf", f"crop={crop_w}:{crop_h}:{left}:{top}",
                "-c:v", "libx264", "-preset", "fast", "-crf", "19",
                "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", str(output)
            ])
            mode = "manual-crop"
            upstream_call = "shorts_generator.local.clipper._cut_subclip"
    result = probe(output)
    provenance = {
        "source": str(source), "source_start": args.start, "source_end": args.end,
        "source_fingerprint": {"size": source.stat().st_size, "mtime_ns": source.stat().st_mtime_ns},
        "selection": "User-adjustable starter selection; no AI ranking",
        "repository": "https://github.com/Anil-matcha/AI-Youtube-Shorts-Generator",
        "revision": REVISION, "license": "MIT", "upstream_call": upstream_call,
        "reframe_mode": mode, "manual_crop_x_percent": args.crop_x,
        "output": str(output), "duration": float(result["format"]["duration"]),
        "streams": [{k: s.get(k) for k in ("codec_type", "codec_name", "width", "height", "r_frame_rate")}
                    for s in result["streams"]],
        "elapsed_seconds": round(time.monotonic() - began, 2),
    }
    output.with_suffix(".engine.json").write_text(json.dumps(provenance, indent=2) + "\n")
    print(json.dumps({"stage": "complete", **provenance}), flush=True)


if __name__ == "__main__":
    main()
