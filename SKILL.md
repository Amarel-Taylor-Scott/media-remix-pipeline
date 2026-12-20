---
name: media-remix-pipeline
description: Rights-gated, grid-configured, deterministic local FFmpeg media remix pipeline for beat syncing, reframing, cutaway splicing, captions, loudness normalization, and QC.
---

# media-remix-pipeline

Plan, rights-check, beat-sync, reframe, caption, render, and QC local media remixes using pure Python 3.10+ stdlib plus local `ffmpeg` and `ffprobe` binaries, with zero cloud APIs or local LLM dependencies.

## Guardrails
- Fail closed in `rights_gate.py` on missing rights records, unapproved statuses, DRM-protected sources, disallowed usage, missing attributions, expired licenses, or bypass flags.
- Always inspect `approval_required_before_post: true` from `qc_gate.py` and keep human review before publishing.
- Resolve all dimensions, frame rates, LUFS targets, tolerances, `seek_mode`, disk floors, and delivery profiles from `config/remix_grid.json` and `config/platform_profiles.json`.
- Enforce zero hardcoded numeric magic literals in `src/` and domain-agnostic naming via `gates.py`.

## Workflow
1. Check local binaries, encoders, and filters: `PYTHONPATH=src python3 -m media_remix_pipeline doctor`.
2. Verify rights and inspect the canonical plan: `PYTHONPATH=src python3 -m media_remix_pipeline rights-check --manifest project.json` and `plan --manifest project.json --profile portrait_short_9x16`.
3. Detect onsets and snap proposed cuts: `PYTHONPATH=src python3 -m media_remix_pipeline beats --input source.mp4 --cuts 1.2,2.8`.
4. Preview FFmpeg argv without rendering: `PYTHONPATH=src python3 -m media_remix_pipeline render --manifest project.json --output out.mp4 --dry-run`.
5. Execute render, QC gate, contact sheet, and credits bundle: `PYTHONPATH=src python3 -m media_remix_pipeline render --manifest project.json --output out.mp4`.
6. Run standalone QC or tests: `PYTHONPATH=src python3 -m media_remix_pipeline qc --input out.mp4 --profile portrait_short_9x16 --contact-sheet sheet.png` and `PYTHONPATH=src python3 -m pytest -q`.
