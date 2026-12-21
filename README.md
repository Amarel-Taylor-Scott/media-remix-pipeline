# media-remix-pipeline

Rights-gated, grid-configured, deterministic local FFmpeg media remix pipeline built with pure Python 3.10+ stdlib. Zero cloud APIs, zero local LLM/Ollama dependencies, and zero DRM bypass.

## Key Properties

- **Configuration Settings Grid (`config/remix_grid.json` + `config/platform_profiles.json`)**: Every dimension, aspect ratio, frame rate, LUFS target, true-peak ceiling, tolerance, CRF, timeout, blur setting, caption layout ratio, and disk-space floor is declared in external JSON with parameter bounds, cross-axis constraints, and lifecycle ledger gating.
- **AST and Naming Gates (`gates.py`)**: Mechanical checks verify zero hardcoded magic numeric literals in `src/` (only `{0, 1, -1, 0.0, 1.0}`, booleans, and empty literals) and domain-agnostic naming across code, schemas, and profiles.
- **Fail-Closed Rights Gate (`rights_gate.py`)**: Rejects missing rights records, unapproved statuses, DRM-protected sources, disallowed commercial or derivative usage, missing attributions, expired licenses, and any silent bypass flag.
- **Audio Beat Sync (`beat_sync.py`)**: Decodes mono PCM via local FFmpeg, detects onset peaks with adaptive energy flux, estimates BPM, and snaps interior cuts monotonically within configured tolerances.
- **Aspect Reframe Planner (`reframe.py`)**: Supports `crop_center`, `blurred_pad_card`, and `split_stack` with safe-zone margin validation.
- **Cutaway Splice (`broll_splice.py`)**: Enforces timeline bounds, duration ranges, minimum gap, and non-overlap invariants for overlay cutaways.
- **Captions (`captions.py`)**: Generates SRT and ASS files anchored inside a dedicated non-overlapping caption band, including a deterministic character-timing fallback.
- **Deterministic Composer (`composer.py`)**: Emits complete FFmpeg argv and filtergraph previews (`--dry-run`), supports grid-configured `seek_mode` (`accurate` default using filtergraph `trim`/`setpts`/`atrim`/`asetpts` vs `fast_keyframe` input `-ss`/`-t`), guards target directories against low free disk space, and optionally executes two-pass EBU R128 loudness normalization.
- **QC Gate (`qc_gate.py`)**: Verifies output streams via `ffprobe`, enforces per-stream A/V duration consistency (`|video_dur - audio_dur| <= av_sync_tolerance_sec`), measures EBU R128 loudness and true peak, renders a PNG contact sheet, and always emits `approval_required_before_post: true`.
- **Environment Doctor (`doctor.py`)**: Checks local `ffmpeg`/`ffprobe` binary availability, required encoders and filters (`libx264`, `loudnorm`, `ebur128`, `boxblur`), and optional subtitle filters (`ass`, `subtitles`) with graceful warnings.
- **Credits Bundle (`credits_builder.py`)**: Writes `ATTRIBUTION.txt`, `<stem>.chapters.txt`, and `<stem>.receipt.json` with SHA-256 digests.
- **OpenTimelineIO and CMX 3600 EDL Exporter (`otio_export.py`, `config/otio_export_grid.json`)**: Exports pure-stdlib OpenTimelineIO `Timeline.1` JSON timelines (`V1_Primary`, `V2_Cutaways`, `A1_Bed`, chapter/caption markers) and validated non-drop-frame CMX 3600 `.edl` edit lists behind the fail-closed rights gate.

## Requirements

- Python 3.10+
- Local `ffmpeg` and `ffprobe` on `PATH`

## CLI Usage

```bash
# Validate a manifest and emit the canonical timeline plan
PYTHONPATH=src python3 -m media_remix_pipeline plan --manifest project.json --profile portrait_short_9x16

# Run the fail-closed rights gate
PYTHONPATH=src python3 -m media_remix_pipeline rights-check --manifest project.json

# Detect onsets and snap proposed interior cuts
PYTHONPATH=src python3 -m media_remix_pipeline beats --input source.mp4 --cuts 1.2,2.8

# Preview exact FFmpeg command without rendering
PYTHONPATH=src python3 -m media_remix_pipeline render --manifest project.json --output out.mp4 --dry-run

# Execute full render, QC gate, contact sheet, and credits bundle
PYTHONPATH=src python3 -m media_remix_pipeline render --manifest project.json --output out.mp4

# Run standalone QC on an existing render
PYTHONPATH=src python3 -m media_remix_pipeline qc --input out.mp4 --profile portrait_short_9x16 --contact-sheet sheet.png

# Inspect local FFmpeg/FFprobe binaries, required encoders, and filters
PYTHONPATH=src python3 -m media_remix_pipeline doctor

# Export a rights-gated OpenTimelineIO (.otio) timeline and CMX 3600 EDL
PYTHONPATH=src python3 -m media_remix_pipeline export-otio --manifest project.json --output timeline.otio --edl-out timeline.edl
```

## Changelog Highlights

- **v0.2.0**: Added `seek_mode` grid axis (`accurate` filtergraph trim/atrim default vs `fast_keyframe` input seeking), per-stream A/V duration sync gate (`av_sync_tolerance_sec` in `config/remix_grid.json`), and structured JSON `doctor` CLI subcommand.

## Delivery Profiles

Defined in `config/platform_profiles.json`:

- `portrait_short_9x16` (1080x1920, 30 fps)
- `portrait_feed_4x5` (1080x1350, 30 fps)
- `square_feed_1x1` (1080x1080, 30 fps)
- `landscape_standard_16x9` (1920x1080, 30 fps)
- `landscape_cinema_21x9` (2520x1080, 24 fps)
- `compact_preview_9x16` (180x320, 15 fps)

## Testing

```bash
PYTHONPATH=src python3 -m pytest -q
```

## License

MIT. See [LICENSE](LICENSE).
