# Third-party notices

Cutroom's original application code is licensed under MIT. Dependencies and bundled third-party assets retain their own licenses.

## Local clipping engine

The local clipping module in `vendor/ai-youtube-shorts-generator/` comes from [Anil-matcha/AI-Youtube-Shorts-Generator](https://github.com/Anil-matcha/AI-Youtube-Shorts-Generator), revision `948a6bee0190d5bf7360263668530bfc3534b9ec`. Its configuration file is Cutroom's small local output-directory shim, replacing the upstream cloud configuration.

Copyright (c) 2026 Anil Chandra Naidu Matcha. Licensed under MIT; its original license is retained at `vendor/ai-youtube-shorts-generator/LICENSE`.

Cutroom calls its local clipping functions. Cutroom's adapter, UI, import workflow and Hyperframes project builder are separate application code. The upstream largest-face tracker does not determine who is speaking; a manual crop is available when tracking needs correction.

## Inter font

`editor/fonts/Inter-latin.woff2` is Inter. Copyright (c) 2016 The Inter Project Authors. Licensed under the SIL Open Font License 1.1, retained at `editor/fonts/OFL.txt`.

## Runtime dependencies

[Hyperframes](https://github.com/heygen-com/hyperframes), [GSAP](https://gsap.com/community/standard-license/), [yt-dlp](https://github.com/yt-dlp/yt-dlp), [FFmpeg](https://ffmpeg.org/legal.html), FastAPI, Uvicorn, NumPy and OpenCV are used under their respective licenses. Installing or using them does not change their licenses to MIT. Cutroom does not bundle FFmpeg binaries or Hyperframes account credentials.

Imported media remains the property of its rights holders and is not covered by Cutroom's MIT license. The repository includes no podcast downloads, captions, personal project data or API keys.
