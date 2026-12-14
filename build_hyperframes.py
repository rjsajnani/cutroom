#!/usr/bin/env python3
"""Build an editable HyperFrames short from a real portrait excerpt and transcript.

Only Python's standard library is required. The video keeps its original audio;
this builder never generates, paraphrases, or replaces any source speech.
"""

from __future__ import annotations

import argparse
import html
import json
import math
import re
import shutil
import subprocess
import sys
from pathlib import Path


HERE = Path(__file__).resolve().parent
REPO = HERE
VERSION = "0.9.34"


def read_json(path):
    return json.loads(Path(path).read_text())


def write_json(path, value):
    Path(path).write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n")


def f(value):
    return f"{float(value):.6f}".rstrip("0").rstrip(".") or "0"


def safe_json(value):
    return json.dumps(value, ensure_ascii=False).replace("<", "\\u003c")


def probe(path):
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json", str(path)],
        check=True, capture_output=True, text=True,
    )
    metadata = json.loads(result.stdout)
    streams = metadata.get("streams", [])
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    if not video:
        raise ValueError("Input has no video stream")
    return metadata, video


def json3_words(path):
    """Read original YouTube word offsets without converting speech into new copy."""
    raw = []
    for event in read_json(path).get("events", []):
        event_start = float(event.get("tStartMs", 0)) / 1000
        event_end = event_start + float(event.get("dDurationMs", 0)) / 1000
        for segment in event.get("segs", []):
            text = segment.get("utf8", "").strip()
            if not text or text == ">>":
                continue
            raw.append({"text": text, "start": event_start + float(segment.get("tOffsetMs", 0)) / 1000,
                        "event_end": event_end})
    raw.sort(key=lambda w: w["start"])
    for i, word in enumerate(raw):
        next_start = raw[i + 1]["start"] if i + 1 < len(raw) else word["start"] + 0.4
        word["end"] = max(word["start"] + 0.04, min(next_start, word["start"] + 1.1))
        if word["event_end"] > word["start"]:
            word["end"] = min(word["end"], word["event_end"])
        del word["event_end"]
    return raw


def normalize_words(raw, clip_start, clip_end):
    out = []
    for index, word in enumerate(raw):
        text = re.sub(r"\s+", " ", str(word.get("text", word.get("word", ""))).replace(">>", "")).strip()
        if not text or re.fullmatch(r"\[(?:music|applause|laughter|silence)\]", text, re.I):
            continue
        start = float(word.get("start", 0))
        end = float(word.get("end", start + 0.35))
        if start >= clip_end or end <= clip_start:
            continue
        # A source entry can contain a small phrase; retain its supplied interval.
        # Per-token split times in that rare case are marked as interpolated.
        parts = text.split()
        total = sum(len(t) for t in parts)
        cursor = start
        for token in parts:
            token_end = cursor + max(0.02, end - start) * len(token) / max(1, total)
            a, b = max(clip_start, cursor), min(clip_end, token_end)
            if b > a:
                out.append({"id": f"w{len(out):04d}", "text": token,
                            "start": round(a - clip_start, 6), "end": round(b - clip_start, 6),
                            "sourceStart": round(a, 6), "sourceEnd": round(b, 6),
                            "sourceIndex": index, "timing": "source" if len(parts) == 1 else "source-interval-interpolation"})
            cursor = token_end
    out.sort(key=lambda w: (w["start"], w["end"]))
    return out


def caption_groups(words, duration):
    groups, current = [], []
    for i, word in enumerate(words):
        current.append(word)
        following = words[i + 1] if i + 1 < len(words) else None
        char_count = len(" ".join(w["text"] for w in current))
        gap = following["start"] - word["end"] if following else math.inf
        sentence_end = bool(re.search(r"[.!?][\"']?$", word["text"]))
        phrase_end = bool(re.search(r"[,;:][\"']?$", word["text"]))
        boundary = (len(current) >= 5 or char_count >= 32 or
                    (len(current) >= 2 and sentence_end) or
                    (len(current) >= 3 and phrase_end) or gap >= 0.22 or
                    (following and len(current) >= 3 and char_count + len(following["text"]) + 1 > 34))
        if boundary or following is None:
            end = min(duration, current[-1]["end"] + 0.15)
            if following:
                end = min(end, following["start"])
            groups.append({"id": f"cap-{len(groups):03d}", "start": current[0]["start"],
                           "end": max(current[0]["start"] + 0.02, end), "words": current})
            current = []
    return groups


def copy_asset(source, target):
    source, target = Path(source).resolve(), Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    if source != target.resolve():
        shutil.copy2(source, target)


def gsap_path():
    options = [HERE / "node_modules/gsap/dist/gsap.min.js"]
    options.extend(Path.home().glob(".npm/_npx/*/node_modules/hyperframes/dist/vendor/npm/gsap@*/dist/gsap.min.js"))
    return next((p for p in options if p.is_file()), None)


def captions_html(groups, duration, y, style):
    markup = []
    for group in groups:
        spans = " ".join(
            f'<span id="cap-{w["id"]}" class="caption-word" data-word-start="{f(w["start"])}" '
            f'data-word-end="{f(w["end"])}">{html.escape(w["text"])}</span>' for w in group["words"]
        )
        markup.append(f'<div id="{group["id"]}" class="clip caption-group" data-start="{f(group["start"])}" '
                      f'data-duration="{f(group["end"] - group["start"])}" data-track-index="3">'
                      f'<div class="caption-card"><div class="caption-line">{spans}</div></div></div>')
    accent = "#ffdf70"
    karaoke = style not in ("plain", "white", "minimal")
    return f'''<template>
<style>
@font-face {{font-family: "Podcast Inter"; src: url("assets/fonts/Inter-latin.woff2") format("woff2"); font-weight:100 900; font-display:block}}
#root {{position:absolute; inset:0; pointer-events:none; color:#ffffff; font-family:"Podcast Inter", sans-serif}}
.caption-group {{position:absolute; left:108px; width:824px; top:{y}px; height:156px; display:flex; justify-content:center; align-items:center}}
.caption-card {{max-width:824px; padding:16px 22px 18px; border-radius:16px; background:rgba(8,12,17,.88)}}
.caption-line {{font-size:54px; font-weight:800; line-height:1.2; letter-spacing:-1.1px; text-align:center; overflow:visible}}
.caption-word {{display:inline-block; padding:1px 2px; border-radius:5px; color:#ffffff; background-color:transparent}}
</style>
<div id="root" data-composition-id="captions" data-width="1080" data-height="1920" data-duration="{f(duration)}">
{chr(10).join(markup)}
</div>
<script>
(() => {{
  const groups = {safe_json(groups)};
  const karaoke = {safe_json(karaoke)};
  const tl = gsap.timeline({{paused:true}});
  if (karaoke) groups.forEach(group => {{
    group.words.forEach(word => {{
      const selector = "#cap-" + word.id;
      tl.set(selector, {{color:"#ffffff", backgroundColor:"transparent"}}, 0);
      tl.set(selector, {{color:"#111820", backgroundColor:"{accent}"}}, word.start);
      tl.set(selector, {{color:"#ffffff", backgroundColor:"transparent"}}, Math.min(group.end, word.end));
    }});
  }});
  tl.to({{}}, {{duration:{f(duration)}}}, 0);
  window.__timelines = window.__timelines || {{}};
  window.__timelines["captions"] = tl;
}})();
</script>
</template>
'''


def hook_html(title, credit, duration, y):
    return f'''<template>
<style>
@font-face {{font-family:"Podcast Inter";src:url("assets/fonts/Inter-latin.woff2") format("woff2");font-weight:100 900;font-display:block}}
#root {{position:absolute;inset:0;font-family:"Podcast Inter",sans-serif;pointer-events:none}}
#hook-frame {{position:absolute;left:108px;top:{y}px;width:824px}}
#hook-card {{padding:24px 28px 28px;border-radius:16px;background:rgba(8,12,17,.9);border-left:5px solid #ffdf70;color:#ffffff}}
#hook-credit {{font-size:28px;font-weight:700;letter-spacing:1.4px;line-height:1.3;color:#ffdf70;margin:0 0 12px}}
#hook-title {{font-size:54px;font-weight:800;letter-spacing:-1.6px;line-height:1.08;margin:0;overflow-wrap:normal}}
</style>
<div id="root" data-composition-id="hook" data-width="1080" data-height="1920" data-duration="{f(duration)}">
 <div id="hook-frame"><div id="hook-card"><p id="hook-credit">{html.escape(credit)}</p><h1 id="hook-title" data-var-text="title">{html.escape(title)}</h1></div></div>
</div>
<script>
(() => {{
 const tl=gsap.timeline({{paused:true}});
 tl.fromTo("#hook-card",{{opacity:1,y:0}},{{opacity:0,y:-8,duration:.22,ease:"power2.in"}},{f(duration - 0.24)});
 window.__timelines=window.__timelines||{{}}; window.__timelines["hook"]=tl;
}})();
</script>
</template>
'''


def srt_time(seconds):
    ms = round(seconds * 1000)
    return f"{ms // 3600000:02}:{ms // 60000 % 60:02}:{ms // 1000 % 60:02},{ms % 1000:03}"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True, type=Path)
    parser.add_argument("--clip", required=True)
    parser.add_argument("--video", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--source-json3", type=Path, help="Optional original YouTube JSON3 fallback")
    args = parser.parse_args()
    project_path = args.project.resolve()
    project = read_json(project_path)
    clip = next((c for c in project.get("clips", []) if c["id"] == args.clip), None)
    if not clip:
        raise ValueError(f"Clip {args.clip!r} not found in project")
    video = args.video.resolve()
    if not video.is_file():
        raise ValueError(f"Portrait source does not exist: {video}")
    metadata, video_stream = probe(video)
    if abs(video_stream["width"] / video_stream["height"] - 9 / 16) > 0.015:
        raise ValueError("Input must already be reframed to 9:16; this builder adds editable graphics/captions")
    start, end = float(clip["start"]), float(clip["end"])
    duration = end - start
    if duration <= 0:
        raise ValueError("Clip end must be after its start")
    media_duration = float(metadata["format"]["duration"])
    if media_duration + 0.15 < duration:
        raise ValueError(f"Portrait footage ({media_duration}s) is shorter than clip ({duration}s)")
    source = project.get("source", {})
    captions_enabled = clip.get("captionsEnabled", clip.get("captions", True))
    if isinstance(captions_enabled, str):
        captions_enabled = captions_enabled.lower() not in ("false", "0", "off", "no")
    captions_enabled = bool(captions_enabled)
    raw_words = source.get("words", [])
    if not raw_words and args.source_json3:
        raw_words = json3_words(args.source_json3)
    if not raw_words and captions_enabled:
        raise ValueError("Project source.words must contain the actual source transcript; no speech is invented")
    words = normalize_words(raw_words, start, end)
    if not words and captions_enabled:
        raise ValueError("No source words overlap the selected clip range")
    groups = caption_groups(words, duration) if captions_enabled else []
    out = args.output_dir.resolve()
    (out / "compositions").mkdir(parents=True, exist_ok=True)
    (out / "assets/fonts").mkdir(parents=True, exist_ok=True)
    copy_asset(video, out / "assets/excerpt.mp4")
    font = HERE / "editor/fonts/Inter-latin.woff2"
    if not font.is_file():
        raise ValueError("The existing local Inter font is missing")
    copy_asset(font, out / "assets/fonts/Inter-latin.woff2")
    gsap = gsap_path()
    if not gsap:
        raise ValueError("Local HyperFrames GSAP bundle not found; run the pinned CLI once to cache it")
    copy_asset(gsap, out / "assets/vendor/gsap.min.js")
    caption_y = int(clip.get("captionY", 1168))
    title_y = int(clip.get("titleY", 200))
    hook_duration = min(float(clip.get("hookDuration", 4.4)), duration)
    title = str(clip.get("hook", clip.get("title", args.clip)))
    credit = str(clip.get("credit", source.get("shortCredit", "YOUR SELECTED MOMENT")))[:64]
    style = str(clip.get("captionStyle", "karaoke"))
    (out / "compositions/captions.html").write_text(captions_html(groups, duration, caption_y, style))
    (out / "compositions/hook.html").write_text(hook_html(title, credit, hook_duration, title_y))
    variables = html.escape(safe_json([{"id":"title", "type":"string", "label":"Opening hook", "default":title}]), quote=True)
    caption_host = (f'<div id="captions" class="clip" data-composition-id="captions" data-composition-src="compositions/captions.html" data-start="0" data-duration="{f(duration)}" data-track-index="3" data-track-kind="captions" data-width="1080" data-height="1920" style="z-index:3"></div>' if captions_enabled else "")
    audio_attr = 'data-has-audio="true"' if any(s.get("codec_type")=="audio" for s in metadata.get("streams",[])) else 'muted'
    (out / "index.html").write_text(f'''<!doctype html>
<html lang="en" data-composition-variables='{variables}'>
<head><meta charset="UTF-8"><meta name="viewport" content="width=1080,height=1920">
<title>{html.escape(title)}</title><script src="assets/vendor/gsap.min.js"></script>
<style>*{{box-sizing:border-box}}html,body{{margin:0;width:1080px;height:1920px;overflow:hidden;background:#080c11}}#root{{position:relative;width:1080px;height:1920px}}#source-video{{position:absolute;inset:0;width:1080px;height:1920px;object-fit:contain;z-index:1}}</style></head>
<body><div id="root" data-composition-id="main" data-start="0" data-duration="{f(duration)}" data-width="1080" data-height="1920" data-fps="30">
<video id="source-video" class="clip" src="assets/excerpt.mp4" data-start="0" data-duration="{f(duration)}" data-media-start="0" data-track-index="1" {audio_attr} playsinline></video>
<div id="hook" class="clip" data-composition-id="hook" data-composition-src="compositions/hook.html" data-variable-values='{html.escape(safe_json({"title":title}),quote=True)}' data-start="0" data-duration="{f(hook_duration)}" data-track-index="2" data-track-kind="graphics" data-width="1080" data-height="1920" style="z-index:2"></div>
{caption_host}
</div><script>window.__timelines=window.__timelines||{{}};const tl=gsap.timeline({{paused:true}});tl.to({{}},{{duration:{f(duration)}}},0);window.__timelines.main=tl;</script></body></html>
''')
    write_json(out / "package.json", {"name": f"podcast-{args.clip}", "private":True, "type":"module", "scripts":{
        "dev":f"npx --yes hyperframes@{VERSION} preview", "check":f"npx --yes hyperframes@{VERSION} check",
        "render":f"npx --yes hyperframes@{VERSION} render"}})
    write_json(out / "hyperframes.json", {"$schema":"https://hyperframes.heygen.com/schema/hyperframes.json",
        "registry":"https://raw.githubusercontent.com/heygen-com/hyperframes/main/registry",
        "paths":{"blocks":"compositions", "components":"compositions/components", "assets":"assets"},
        "media":{"autoProxy":True}, "authoringSkill":"hyperframes"})
    write_json(out / "meta.json", {"id":f"podcast-{args.clip}", "name":title})
    write_json(out / "transcript.json", {"sourceUrl":source.get("url", project.get("sourceUrl", "")),
        "clipId":args.clip, "sourceStart":start, "sourceEnd":end, "duration":duration,
        "words":words, "groups":groups})
    srt = "\n\n".join(f'{i + 1}\n{srt_time(g["start"])} --> {srt_time(g["end"])}\n' + " ".join(w["text"] for w in g["words"]) for i, g in enumerate(groups)) + "\n"
    (out / "captions.srt").write_text(srt)
    write_json(out / "edit-manifest.json", {"clipId":args.clip, "title":title, "sourceStart":start, "sourceEnd":end,
        "duration":duration, "width":1080, "height":1920, "fps":30, "captionY":caption_y,
        "titleY":title_y, "captionStyle":style, "captionsEnabled":captions_enabled, "originalSpeech":True, "hyperframesVersion":VERSION,
        "wordCount":len(words), "captionGroupCount":len(groups), "sourceMediaDuration":media_duration,
        "captionStyleReference":"HyperFrames registry caption-highlight, reduced to quiet source-timed karaoke"})
    (out / "README.md").write_text(f'''# {title}

Editable HyperFrames edit of the real podcast excerpt {start:.2f}–{end:.2f}s.
Original source audio is retained on the video. There is no generated narration or soundtrack.
Caption words and timing provenance are in `transcript.json`; captions remain editable in `compositions/captions.html`.

```sh
npx --yes hyperframes@{VERSION} check --json
npx --yes hyperframes@{VERSION} snapshot --review --json
npx --yes hyperframes@{VERSION} preview --background
npx --yes hyperframes@{VERSION} render --quality delivery -o short.mp4
```

Regenerate this project with the demo's `build_hyperframes.py` after changing the source project clip range or caption position.
Do not treat this generated project as visually approved until its actual source frames and rendered snapshots have been inspected.
''')
    print(json.dumps({"ok":True, "projectDir":str(out), "clipId":args.clip, "duration":duration,
                      "wordCount":len(words), "captionGroupCount":len(groups), "index":str(out / "index.html")}, ensure_ascii=False))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        print(json.dumps({"ok":False, "error":str(exc)}), file=sys.stderr)
        sys.exit(1)
