"""Cutroom's local FastAPI server: streaming imports and real background renders."""
from __future__ import annotations

import argparse
import array
import copy
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading
import time
from typing import Any
from urllib.parse import urlsplit
import uuid

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from starlette.datastructures import UploadFile
from starlette.staticfiles import StaticFiles

ROOT = Path(__file__).resolve().parent
DATA = Path(os.getenv("CUTROOM_DATA_DIR", str(ROOT / "data"))).expanduser().resolve()
PROJECT = DATA / "project.json"
HF = ["npx", "--yes", "hyperframes@0.9.34"]
MAX_UPLOAD = int(os.getenv("CUTROOM_MAX_UPLOAD_BYTES", str(8 * 1024**3)))
LOCK = threading.RLock()
PROCESS_LOCK = threading.Lock()
JOBS: dict[str, dict[str, Any]] = {}
ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
for directory in ("media", "exports", "hyperframes", "jobs", "imports", "logs"):
    (DATA / directory).mkdir(parents=True, exist_ok=True)

app = FastAPI(title="Cutroom", version="0.1.0")


def empty_project() -> dict:
    return {"title": "Untitled project", "sourceUrl": "", "attribution": "",
            "selectionMethod": "Starter selections · adjust in/out", "source": None, "clips": []}


def read_project() -> dict:
    with LOCK:
        return json.loads(PROJECT.read_text()) if PROJECT.exists() else empty_project()


def save_project(project: dict) -> None:
    with LOCK:
        temporary = DATA / f"project-{uuid.uuid4().hex}.tmp"
        temporary.write_text(json.dumps(project, indent=2) + "\n")
        temporary.replace(PROJECT)


def update_job(job_id: str, **fields) -> None:
    with LOCK:
        JOBS[job_id].update(fields)


def new_job(kind: str, **fields) -> dict:
    job_id = uuid.uuid4().hex[:16]
    job = {"id": job_id, "jobId": job_id, "kind": kind, "status": "queued",
           "stage": "Queued locally", "progress": 0, **fields}
    with LOCK:
        JOBS[job_id] = job
    return copy.deepcopy(job)


def probe(path: Path) -> dict:
    return json.loads(subprocess.check_output([
        "ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)
    ], text=True))


def command(args, log, cwd=ROOT, *, allow_failure=False, timeout=None) -> int:
    log.write("\n$ " + " ".join(str(a) for a in args) + "\n")
    log.flush()
    try:
        result = subprocess.run([str(a) for a in args], cwd=cwd, stdout=log, stderr=subprocess.STDOUT, timeout=timeout)
    except subprocess.TimeoutExpired:
        if allow_failure:
            log.write("Optional media command timed out; continuing without its result.\n")
            log.flush()
            return 124
        raise RuntimeError("A media command timed out. See this job's local log.")
    if result.returncode and not allow_failure:
        raise RuntimeError("A media command failed. See this job's log in your local data folder.")
    return result.returncode


def valid_clip_id(value) -> str:
    if not isinstance(value, str) or not ID_PATTERN.fullmatch(value):
        raise ValueError("Clip IDs may contain letters, numbers, hyphens and underscores.")
    return value


def check_youtube_url(value) -> str:
    if not isinstance(value, str) or len(value) > 2048:
        raise ValueError("Enter a YouTube video URL.")
    parsed = urlsplit(value.strip())
    if (parsed.scheme != "https" or parsed.hostname not in
            {"youtube.com", "www.youtube.com", "m.youtube.com", "youtu.be"}
            or parsed.username or parsed.password or parsed.port not in (None, 443)):
        raise ValueError("Use an https://youtube.com or https://youtu.be video URL.")
    return value.strip()


def waveform(path: Path, start: float, end: float) -> list[float]:
    result = subprocess.run([
        "ffmpeg", "-v", "error", "-ss", str(start), "-i", str(path), "-t", str(end-start),
        "-vn", "-ac", "1", "-ar", "8000", "-f", "s16le", "pipe:1"
    ], capture_output=True)
    if result.returncode or not result.stdout:
        return [0.0] * 180
    samples = array.array("h")
    samples.frombytes(result.stdout)
    if sys.byteorder != "little":
        samples.byteswap()
    count = len(samples)
    return [round(max((abs(x) for x in samples[i*count//180:(i+1)*count//180]), default=0)/32768, 4)
            for i in range(180)]


def read_json3(path: Path) -> list[dict]:
    segments = []
    for event in json.loads(path.read_text()).get("events", []):
        text = "".join(piece.get("utf8", "") for piece in event.get("segs", [])).strip()
        if not text or "tStartMs" not in event:
            continue
        start = float(event["tStartMs"]) / 1000
        end = start + max(0.05, float(event.get("dDurationMs", 2000)) / 1000)
        if segments and segments[-1]["text"] == text and abs(segments[-1]["start"]-start) < .02:
            continue
        segments.append({"start": round(start, 3), "end": round(end, 3), "text": text})
    return segments


def read_json3_words(path: Path) -> list[dict]:
    """Keep actual JSON3 segment offsets; do not invent transcript text."""
    words, seen = [], set()
    for event in json.loads(path.read_text()).get("events", []):
        if "tStartMs" not in event:
            continue
        base = float(event["tStartMs"]) / 1000
        event_end = base + float(event.get("dDurationMs", 0)) / 1000
        for piece in event.get("segs", []):
            text = re.sub(r"\s+", " ", piece.get("utf8", "")).strip()
            if not text or text == ">>":
                continue
            start = base + float(piece.get("tOffsetMs", 0)) / 1000
            identity = (round(start, 3), text)
            if identity in seen:
                continue
            seen.add(identity)
            words.append({"text": text, "start": start, "event_end": event_end,
                          "timing": "source-offset" if "tOffsetMs" in piece else "source-segment"})
    words.sort(key=lambda word: word["start"])
    for index, word in enumerate(words):
        next_start = words[index+1]["start"] if index+1 < len(words) else word["start"]+.4
        word["end"] = max(word["start"]+.04, min(next_start, word["start"]+1.1))
        if word["event_end"] > word["start"]:
            word["end"] = min(word["end"], word["event_end"])
        word["start"], word["end"] = round(word["start"], 3), round(word["end"], 3)
        del word["event_end"]
    return words


def srt_for_clip(segments: list[dict], start: float, end: float) -> str:
    def stamp(seconds):
        millis = max(0, round(seconds * 1000))
        hours, millis = divmod(millis, 3_600_000)
        minutes, millis = divmod(millis, 60_000)
        seconds, millis = divmod(millis, 1000)
        return f"{hours:02d}:{minutes:02d}:{seconds:02d},{millis:03d}"
    cues = []
    for segment in segments:
        a, b = max(start, float(segment["start"])), min(end, float(segment["end"]))
        text = str(segment.get("text", "")).strip()
        if a < b and text:
            cues.append(f"{len(cues)+1}\n{stamp(a-start)} --> {stamp(b-start)}\n{text}\n")
    return "\n".join(cues) + ("\n" if cues else "")


RENDER_FIELDS = ("title", "start", "end", "cropMode", "cropX", "fitMode", "captions",
                 "captionStyle", "titleY", "captionY", "hook", "credit", "captionsEnabled", "hookDuration")


def same_render_settings(left: dict, right: dict) -> bool:
    def settings(clip):
        defaults = {"title": "", "start": 0, "end": 0, "cropMode": "auto", "cropX": 50,
                    "fitMode": "portrait", "captions": True, "captionStyle": "highlight", "titleY": 200,
                    "captionY": 1168, "hookDuration": 4.4, "credit": "YOUR SELECTED MOMENT"}
        result = {key: clip.get(key, defaults.get(key)) for key in RENDER_FIELDS}
        result["hook"] = clip.get("hook", clip.get("title", ""))
        result["captionsEnabled"] = clip.get("captionsEnabled", clip.get("captions", True))
        return result
    return settings(left) == settings(right)


def normalize_source(source: Path, output: Path, log) -> dict:
    details = probe(source)
    videos = [s for s in details["streams"] if s["codec_type"] == "video"]
    if not videos:
        raise ValueError("The selected file has no video stream.")
    duration = float(details.get("format", {}).get("duration") or videos[0].get("duration") or 0)
    if not math.isfinite(duration) or duration < .3:
        raise ValueError("Choose a video at least 0.3 seconds long.")
    args = ["ffmpeg", "-y", "-v", "error", "-i", source, "-map", "0:v:0", "-map", "0:a:0?"]
    if videos[0]["codec_name"] == "h264":
        args += ["-c:v", "copy"]
    else:
        args += ["-c:v", "libx264", "-preset", "fast", "-crf", "20", "-pix_fmt", "yuv420p"]
    args += ["-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", output]
    command(args, log)
    return probe(output)


def starter_project(source: Path, details: dict, *, title: str, url: str = "",
                    attribution: str = "", captions=None, words=None, original_name="") -> dict:
    video = next(s for s in details["streams"] if s["codec_type"] == "video")
    duration = float(details["format"]["duration"])
    revision = uuid.uuid4().hex[:12]
    window = min(30.0, duration / 3)
    starts = [0.0, (duration-window)/2, duration-window]
    clips = []
    for index, start in enumerate(starts, 1):
        end = min(duration, start+window)
        clips.append({"id": f"{index:02d}-selection", "title": f"Starter selection {index}",
                      "start": round(start, 3), "end": round(end, 3),
                      "reason": "Starter selections · adjust in/out", "captionStyle": "highlight",
                      "captions": bool(captions), "cropMode": "auto", "cropX": 50,
                      "fitMode": "portrait", "titleY": 220, "exported": False, "output": None,
                      "waveformPeaks": waveform(source, start, end)})
    return {"title": title, "sourceUrl": url, "attribution": attribution,
            "selectionMethod": "Starter selections · adjust in/out",
            "source": {"file": f"/media/source.mp4?v={revision}", "revision": revision, "title": title, "duration": duration,
                       "width": int(video["width"]), "height": int(video["height"]),
                       "thumbnail": f"/media/source-thumb.jpg?v={revision}", "captionSegments": captions or [], "words": words or [],
                       "captionTiming": "Original YouTube JSON3 offsets; phrase entries keep source intervals" if captions else None,
                       "originalFilename": original_name}, "clips": clips}


def import_job(job_id: str, *, url=None, local_path=None, original_name="") -> None:
    work = DATA / "imports" / job_id
    work.mkdir(parents=True, exist_ok=True)
    try:
        with PROCESS_LOCK, (DATA/"logs"/f"{job_id}.log").open("w") as log:
            update_job(job_id, status="running", stage="Reading source video", progress=5)
            captions, words, title, attribution = [], [], Path(original_name).stem or "Imported video", "Local video"
            if url:
                update_job(job_id, stage="Downloading YouTube source video", progress=10)
                command([
                    sys.executable, "-m", "yt_dlp", "--no-playlist", "--no-progress",
                    "-f", "bv*[height<=1080][vcodec^=avc1]+ba[ext=m4a]/b[ext=mp4]/best",
                    "--merge-output-format", "mp4", "--write-info-json",
                    "-o", work/"download.%(ext)s", url
                ], log, allow_failure=True)
                files = [p for p in work.glob("download.*") if p.suffix.lower() in {".mp4", ".mkv", ".webm", ".mov"}]
                if not files:
                    raise RuntimeError("YouTube download failed. Check the local job log or import a video file instead.")
                local_path = max(files, key=lambda p: p.stat().st_size)
                info_file = work / "download.info.json"
                info = json.loads(info_file.read_text()) if info_file.exists() else {}
                title = info.get("title") or "YouTube video"
                attribution = info.get("uploader") or "YouTube source"
                update_job(job_id, stage="Checking available English captions", progress=45)
                # Optional captions must never prevent using a valid download.
                # Rate-limited caption endpoints are common; cap this attempt.
                command([
                    sys.executable, "-m", "yt_dlp", "--no-playlist", "--no-progress", "--skip-download",
                    "--write-subs", "--write-auto-subs", "--sub-langs", "en.*,en,-live_chat", "--sub-format", "json3",
                    "--socket-timeout", "10", "--retries", "1", "--extractor-retries", "1",
                    "-o", work/"download.%(ext)s", url
                ], log, allow_failure=True, timeout=45)
                tracks = sorted(work.glob("download.*.json3"), key=lambda p: (".en." not in p.name, p.name))
                if tracks:
                    try:
                        captions = read_json3(tracks[0])
                        words = read_json3_words(tracks[0])
                    except (ValueError, KeyError, TypeError):
                        captions, words = [], []
                        log.write("Caption response was incomplete; source remains available without captions.\n")
                original_name = local_path.name
            update_job(job_id, stage="Preparing browser-compatible source", progress=55)
            normalized = work / "source.mp4"
            details = normalize_source(Path(local_path), normalized, log)
            thumbnail = work / "source-thumb.jpg"
            command(["ffmpeg", "-y", "-v", "error", "-ss", "0", "-i", normalized,
                     "-frames:v", "1", "-vf", "scale=640:-2", thumbnail], log)
            update_job(job_id, stage="Creating three starter selections and real waveforms", progress=80)
            project = starter_project(normalized, details, title=title, url=url or "", attribution=attribution,
                                      captions=captions, words=words, original_name=original_name)
            normalized.replace(DATA / "media" / "source.mp4")
            thumbnail.replace(DATA / "media" / "source-thumb.jpg")
            # A newly imported source must not inherit an old portrait preview.
            for stale in (DATA / "media").glob("portrait-*"):
                if stale.is_file():
                    stale.unlink()
            save_project(project)
            update_job(job_id, status="complete", stage="Source ready · adjust the starter selections",
                       progress=100, project=project, warning=None if captions else "No caption track imported; captions are switched off.")
    except Exception as exc:
        update_job(job_id, status="error", stage="Import failed", error=str(exc), progress=0)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def export_job(job_id: str, snapshot: dict, clip_id: str) -> None:
    try:
        with PROCESS_LOCK, (DATA/"logs"/f"{job_id}.log").open("w") as log:
            clip = next(c for c in snapshot["clips"] if c["id"] == clip_id)
            start, end = float(clip["start"]), float(clip["end"])
            source = DATA/"media"/"source.mp4"
            if not source.exists():
                raise ValueError("Import a source video before exporting.")
            # Queued work must not render a new source using an older snapshot.
            if snapshot.get("source") != read_project().get("source"):
                raise ValueError("The source changed while this export was queued. Export the current selection again.")
            out = DATA/"exports"/f"{clip_id}.mp4"
            portrait = DATA/"media"/f"portrait-{clip_id}.mp4"
            hf_dir = DATA/"hyperframes"/clip_id
            export_project = DATA/"jobs"/f"export-{job_id}.json"
            export_project.write_text(json.dumps(snapshot, indent=2))
            update_job(job_id, status="running", stage="Cutting and reframing source", progress=10)
            args = [sys.executable, ROOT/"pipeline.py", "--source", source, "--start", str(start),
                    "--end", str(end), "--output", portrait]
            fit_mode = "contain" if clip.get("fitMode") == "contain" else "portrait"
            args += ["--fit", fit_mode]
            if clip.get("cropMode") == "manual" and fit_mode != "contain":
                args += ["--crop-x", str(clip.get("cropX", 50))]
            provenance = portrait.with_suffix(".engine.json")
            cached = json.loads(provenance.read_text()) if provenance.exists() and portrait.exists() else {}
            expected_mode = "contain" if fit_mode == "contain" else "manual-crop" if clip.get("cropMode") == "manual" else "upstream-face-tracking"
            fingerprint = {"size": source.stat().st_size, "mtime_ns": source.stat().st_mtime_ns}
            same = (cached.get("source_fingerprint") == fingerprint and
                    abs(cached.get("source_start", -1)-start) < .001 and
                    abs(cached.get("source_end", -1)-end) < .001 and cached.get("reframe_mode") == expected_mode)
            if expected_mode == "manual-crop":
                same = same and cached.get("manual_crop_x_percent") == clip.get("cropX", 50)
            if not same:
                command(args, log)
            update_job(job_id, stage="Building editable Hyperframes composition", progress=35)
            command([sys.executable, ROOT/"build_hyperframes.py", "--project", export_project,
                     "--clip", clip_id, "--video", portrait, "--output-dir", hf_dir], log)
            update_job(job_id, stage="Checking Hyperframes composition", progress=45)
            command(HF + ["check", "--json"], log, cwd=hf_dir)
            update_job(job_id, stage="Rendering Hyperframes video", progress=55)
            command(HF + ["render", "--quality", "delivery", "--fps", "30", "-o", out], log, cwd=hf_dir)
            update_job(job_id, stage="Verifying exported media", progress=95)
            output_probe = probe(out)
            (DATA/"jobs"/f"{job_id}-ffprobe.json").write_text(json.dumps(output_probe, indent=2))
            srt_path = out.with_suffix(".srt")
            srt_path.write_text(srt_for_clip(snapshot["source"].get("captionSegments", []), start, end))
            with LOCK:
                current = read_project()
                for live in current["clips"]:
                    if live["id"] == clip_id and same_render_settings(live, clip):
                        live.update(exported=True, output=f"/outputs/{clip_id}.mp4",
                                    file=f"/media/portrait-{clip_id}.mp4", timeOffset=start,
                                    exportedRange={"start": start, "end": end})
                save_project(current)
            update_job(job_id, status="complete", stage="Export ready", progress=100,
                       output=f"/outputs/{clip_id}.mp4", captionsOutput=f"/outputs/{clip_id}.srt")
    except Exception as exc:
        update_job(job_id, status="error", stage="Export failed", error=str(exc))


@app.middleware("http")
async def local_origin(request: Request, call_next):
    origin = request.headers.get("origin")
    if request.method in {"POST", "PUT", "DELETE", "PATCH"} and origin:
        parsed = urlsplit(origin)
        if parsed.hostname not in {"localhost", "127.0.0.1", "::1"} or parsed.netloc != request.url.netloc:
            return JSONResponse({"error": "Open Cutroom on its local server to make changes."}, status_code=403)
    return await call_next(request)


@app.get("/api/health")
def health():
    return {"status": "ok", "renderer": "Hyperframes 0.9.34", "version": "0.1.0",
            "dependencies": {name: bool(shutil.which(name)) for name in ("ffmpeg", "ffprobe", "npx")}}


@app.get("/api/project")
def get_project():
    return read_project()


@app.post("/api/project")
async def set_project(request: Request):
    try:
        body = await request.json()
        current = read_project()
        if not isinstance(body, dict) or not isinstance(body.get("clips"), list):
            raise ValueError("Project requires a clips list.")
        if len(body["clips"]) > 100:
            raise ValueError("A project supports up to 100 selections.")
        duration = float((current.get("source") or {}).get("duration", 0))
        seen = set()
        for clip in body["clips"]:
            clip_id = valid_clip_id(clip.get("id"))
            if clip_id in seen:
                raise ValueError("Each clip needs a unique ID.")
            seen.add(clip_id)
            start, end = float(clip["start"]), float(clip["end"])
            if not all(map(math.isfinite, (start, end))) or start < 0 or end <= start or end > duration+.05:
                raise ValueError("Clip boundaries must fit inside the source video.")
            crop = float(clip.get("cropX", 50))
            if not math.isfinite(crop) or not 0 <= crop <= 100:
                raise ValueError("Crop position must be between 0 and 100.")
            clip["title"] = str(clip.get("title", "Untitled selection"))[:500]
            clip.pop("file", None)
            clip.pop("timeOffset", None)
            engine = DATA/"media"/f"portrait-{clip_id}.engine.json"
            if engine.exists():
                cached = json.loads(engine.read_text())
                mode = "contain" if clip.get("fitMode") == "contain" else "manual-crop" if clip.get("cropMode") == "manual" else "upstream-face-tracking"
                if (abs(cached.get("source_start", -1)-start) < .001 and abs(cached.get("source_end", -1)-end) < .001
                        and cached.get("reframe_mode") == mode and
                        (mode != "manual-crop" or cached.get("manual_crop_x_percent") == crop)):
                    clip.update(file=f"/media/portrait-{clip_id}.mp4", timeOffset=start)
        # Media locations and source identity are determined by ingestion.
        body["source"] = current["source"]
        body["sourceUrl"] = current.get("sourceUrl", "")
        save_project(body)
        return {"saved": True, "project": body}
    except (ValueError, KeyError, TypeError) as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)


@app.get("/api/jobs/{job_id}")
def get_job(job_id: str):
    with LOCK:
        if job_id not in JOBS:
            return JSONResponse({"error": "Job not found", "status": "error"}, status_code=404)
        return copy.deepcopy(JOBS[job_id])


@app.post("/api/import")
async def import_source(request: Request):
    content_type = request.headers.get("content-type", "")
    job = new_job("import")
    try:
        if content_type.startswith("multipart/form-data"):
            form = await request.form()
            upload = form.get("file") or form.get("video")
            if not isinstance(upload, UploadFile):
                raise ValueError("Choose a video file using the file field.")
            work = DATA/"imports"/job["id"]
            work.mkdir(parents=True, exist_ok=True)
            original_name = Path(upload.filename or "video.mp4").name
            suffix = Path(original_name).suffix.lower()
            if suffix not in {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v", ".mpeg", ".mpg"}:
                raise ValueError("Choose an MP4, MOV, MKV, WebM, AVI or MPEG video.")
            destination = work/f"upload{suffix}"
            size = 0
            with destination.open("wb") as output:
                while chunk := await upload.read(1024*1024):
                    size += len(chunk)
                    if size > MAX_UPLOAD:
                        raise ValueError("Video exceeds the configured upload limit.")
                    output.write(chunk)
            await form.close()
            if not size:
                raise ValueError("The selected video is empty.")
            kwargs = {"local_path": destination, "original_name": original_name}
        else:
            body = await request.json()
            url = check_youtube_url(body.get("url") or body.get("sourceUrl"))
            kwargs = {"url": url}
        threading.Thread(target=import_job, args=(job["id"],), kwargs=kwargs, daemon=True).start()
        return JSONResponse(job, status_code=202)
    except (ValueError, TypeError) as exc:
        update_job(job["id"], status="error", stage="Import failed", error=str(exc))
        shutil.rmtree(DATA/"imports"/job["id"], ignore_errors=True)
        return JSONResponse({"error": str(exc)}, status_code=400)


@app.post("/api/export")
async def export_selection(request: Request):
    try:
        body = await request.json()
        clip_id = valid_clip_id(body.get("clipId"))
        project = read_project()
        if not project.get("source") or not any(c["id"] == clip_id for c in project["clips"]):
            raise ValueError("Choose an imported source selection to export.")
        job = new_job("export", clipId=clip_id)
        threading.Thread(target=export_job, args=(job["id"], copy.deepcopy(project), clip_id), daemon=True).start()
        return JSONResponse(job, status_code=202)
    except (ValueError, TypeError) as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)


app.mount("/media", StaticFiles(directory=DATA/"media"), name="media")
app.mount("/outputs", StaticFiles(directory=DATA/"exports"), name="outputs")


@app.get("/{asset_path:path}")
def editor_asset(asset_path: str):
    editor = ROOT/"editor"
    candidate = (editor/(asset_path or "index.html")).resolve()
    if not candidate.is_relative_to(editor.resolve()) or not candidate.is_file():
        raise HTTPException(404, "File not found")
    return FileResponse(candidate, headers={"Cache-Control": "no-cache"})


if __name__ == "__main__":
    import uvicorn
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=int(os.getenv("PORT", "3048")))
    args = parser.parse_args()
    print(f"Cutroom: http://127.0.0.1:{args.port}", flush=True)
    uvicorn.run(app, host="127.0.0.1", port=args.port)
