# Vendored local clipper

Source: [Anil-matcha/AI-Youtube-Shorts-Generator](https://github.com/Anil-matcha/AI-Youtube-Shorts-Generator)

Revision: `948a6bee0190d5bf7360263668530bfc3534b9ec`.

`shorts_generator/local/clipper.py` is copied unmodified from that revision. The original MIT `LICENSE` is included here. `shorts_generator/config.py` is Cutroom's minimal local output-directory shim; the upstream cloud API pipeline is not bundled or used.

Cutroom selects starter intervals without AI ranking, calls the upstream local cutting/reframing functions, and normalizes their output to browser-compatible H.264/AAC. OpenCV stays below version 5 because upstream uses its Haar cascade API. Face tracking chooses the largest detected face and is not speaker diarization; inspect your exports and use manual crop or preserve the full frame when appropriate.
