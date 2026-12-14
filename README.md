<p align="center">
  <img src="docs/hero.svg" alt="Cutroom — Find the moment. Make the cut. A local podcast-to-shorts editor." width="100%">
</p>

<p align="center">
  <a href="#quick-start">Get started</a> · <a href="#the-workflow">Workflow</a> · <a href="#what-you-can-do">Features</a> · <a href="#development">Development</a> · <a href="LICENSE">MIT license</a>
</p>

**Turn a long conversation into a short worth keeping.** Cutroom gives you a local editing workspace for choosing moments, reframing speakers and adding source-timed captions. Export a vertical MP4 and keep the underlying [Hyperframes](https://github.com/heygen-com/hyperframes) project editable.

No cloud LLM or paid clipping API is required. You choose the story; Cutroom handles the cut, composition and render.

![Cutroom workspace with source library, vertical preview, clip inspector and timeline](docs/cutroom.png)
<sub>Actual local editor, shown with an original generated studio sample. The sample contains no speech; captions are correctly disabled.</sub>

## Quick start

You need **Python 3.11+**, **Node.js 22+**, and **FFmpeg with ffprobe**. The setup script supports macOS and Linux.

```sh
git clone https://github.com/rjsajnani/cutroom.git
cd cutroom

# macOS, if FFmpeg is missing:
# brew install ffmpeg

sh setup.sh
npm start
```

Open [127.0.0.1:3048](http://127.0.0.1:3048), choose **Import source**, and load a YouTube URL or a video from your computer. The first Hyperframes render may download its browser runtime.

Need another port? Run `.venv/bin/python server.py --port 3050`.

## The workflow

1. **Bring in the conversation.** Import a YouTube video or upload a local file. Cutroom prepares a browser-compatible source and three starter selections.
2. **Choose the moment.** Preview the source, change the IN/OUT times, rename your selection, and add or remove clips.
3. **Shape the frame.** Try automatic face tracking, adjust the crop manually, or keep the full image inside the vertical frame. Move the opening title clear of faces.
4. **Make speech readable.** When English timed captions are available from YouTube, enable word highlights and choose their vertical position.
5. **Save and export.** Save your changes, choose **Export short**, and download the rendered MP4. The editable Hyperframes composition stays in your local data folder.

The three starter ranges are spaced across the source. They are **not AI-ranked highlights**: watch, select and refine them for your story.

## What you can do

| In this release | Details |
| --- | --- |
| Import | YouTube URLs and local MP4, MOV, MKV, WebM, AVI and MPEG-family files |
| Select | Editable IN/OUT points, multiple clips, source monitor and transcript navigation |
| Reframe | Automatic face-aware crop, manual horizontal position, or full-frame letterboxing |
| Compose | Opening title, adjustable text placement and source-timed word highlights |
| Preview | Vertical composition, picture timeline, audio waveform and caption track |
| Export | 1080 × 1920 H.264 MP4 at 30 fps; original audio encoded as AAC when present |
| Keep editing | Local HTML/CSS/GSAP compositions, caption data and SRT sidecars |

### Keyboard shortcuts

| Key | Action |
| --- | --- |
| <kbd>Space</kbd> | Play or pause |
| <kbd>←</kbd> / <kbd>→</kbd> | Seek 1 second |
| <kbd>Shift</kbd> + <kbd>←</kbd> / <kbd>→</kbd> | Seek 5 seconds |
| <kbd>⌘</kbd> / <kbd>Ctrl</kbd> + <kbd>S</kbd> | Save clip changes |

Shortcuts apply when you are outside a text field or import dialog.

## Your files stay with your project

Cutroom binds to `127.0.0.1` and processes footage on your machine. Project data is stored in the Git-ignored `data/` directory. Installation and YouTube imports use the internet; optional Hyperframes account features follow its own terms.

```text
data/
├── project.json   # source metadata, selections and saved edits
├── media/         # imported source, thumbnail and portrait excerpts
├── exports/       # finished MP4s and SRT sidecars
├── hyperframes/   # editable composition for each clip
├── imports/       # import working files and source metadata
├── jobs/          # export snapshots and output probes
└── logs/          # import and render command logs
```

Set `CUTROOM_DATA_DIR` to store this folder elsewhere. `CUTROOM_MAX_UPLOAD_BYTES` changes the default 8 GiB local upload limit. The current app keeps one source project at a time; importing a new source replaces the active project.

## How the pieces fit

```mermaid
flowchart LR
    A[YouTube or local video] --> B[Local Python API]
    B --> C[FFmpeg + local clipping engine]
    C --> D[Portrait excerpt]
    E[Your selections + source captions] --> F[Editable Hyperframes project]
    D --> F
    F --> G[Vertical MP4 + SRT]
```

The editor uses plain HTML, CSS and JavaScript. FastAPI manages imports and export jobs; [yt-dlp](https://github.com/yt-dlp/yt-dlp) retrieves YouTube media and available English captions. FFmpeg and the local clipping engine prepare footage. `build_hyperframes.py` writes the composition, then Hyperframes checks and renders it.

## Know the current limits

- **Captions depend on the source.** Local transcription is not included. Local files and YouTube videos without an available English caption track export without burned-in captions. Silent sources stay silent.
- **Face tracking needs review.** The tracker follows detected faces, rather than identifying the active speaker. Profiles, wide shots and camera changes can need a manual crop, full-frame letterboxing or a shorter selection.
- **Exports are vertical.** This release exports 9:16; the other aspect-ratio controls are inactive.
- **YouTube availability varies.** Authentication, download restrictions and caption rate limits can affect imports. A local file remains an alternative.
- **This is a local workspace.** Shared projects, hosted accounts and automatic highlight ranking are outside the current release.

## Troubleshooting

| If you see… | Try this |
| --- | --- |
| FFmpeg or ffprobe is missing | Install FFmpeg, confirm `ffmpeg -version` and `ffprobe -version` work, then rerun `sh setup.sh`. |
| A YouTube import fails | Check the import log in `data/logs/`; try a video file you can access locally. |
| Video imports but captions are off | The optional English caption track was unavailable. You can still select, reframe and export the video. |
| Hyperframes cannot start its browser | Run `npx hyperframes@0.9.34 browser ensure` from the repository, then retry the export. |
| Export fails | Read the job log in `data/logs/`. Run `npx hyperframes@0.9.34 doctor --json` to inspect the local render setup. |
| The crop loses a face | Switch to manual framing and adjust its horizontal position; review each camera change before export. |

## Development

```sh
npm run check          # JavaScript syntax + Python compilation
npm test               # local backend tests; full renders are skipped

# Include actual captioned and silent Hyperframes exports:
CUTROOM_RUN_RENDER_TESTS=1 npm test
```

The tests use generated fixtures and temporary local data. Full render tests also need the installed Hyperframes runtime. [GitHub checks](https://github.com/rjsajnani/cutroom/actions/workflows/checks.yml) run source checks, the default tests and the npm dependency audit.

## Credits and license

Cutroom's original application code is [MIT licensed](LICENSE), © 2026 Raj Sajnani.

The local clipping module comes from [Anil-matcha/AI-Youtube-Shorts-Generator](https://github.com/Anil-matcha/AI-Youtube-Shorts-Generator), pinned to revision `948a6bee0190d5bf7360263668530bfc3534b9ec`, with its MIT license retained. Hyperframes, GSAP, yt-dlp, FFmpeg and the other dependencies keep their own licenses. The bundled Inter font retains its [SIL Open Font License](editor/fonts/OFL.txt).

See [third-party notices](THIRD_PARTY_NOTICES.md) for provenance and licensing. Imported footage remains subject to its rights holders' terms and is not covered by this repository's MIT license.
