"""Unit tests for beat sync, b-roll splice, reframe, captions, composer dry-run, disk guard, and credits."""

from __future__ import annotations

from array import array
from collections import namedtuple
import math
from pathlib import Path
import shutil

import pytest

from media_remix_pipeline.beat_sync import detect_beats_from_pcm_bytes, snap_cut_times
from media_remix_pipeline.broll_splice import validate_and_plan_cutaways
from media_remix_pipeline.captions import (
    generate_ass,
    generate_char_timed_segments,
    generate_srt,
    validate_caption_segments,
)
from media_remix_pipeline.composer import InsufficientDiskSpaceError, check_disk_space, render_remix
from media_remix_pipeline.credits_builder import build_chapters_text
from media_remix_pipeline.grid_runtime import load_config
from media_remix_pipeline.manifest import (
    CaptionSegment,
    ChapterMarker,
    SourceClip,
    manifest_from_dict,
)
from media_remix_pipeline.reframe import NormalizedRect, build_reframe_filter, validate_safe_zone

REPO_ROOT = Path(__file__).resolve().parents[1]


def _make_pulse_pcm(sample_rate: int, duration_sec: float, beat_times: list[float]) -> bytes:
    total = int(sample_rate * duration_sec)
    samples = array("h", [0] * total)
    pulse_len = int(sample_rate * 0.06)
    for beat_t in beat_times:
        start = int(beat_t * sample_rate)
        for offset in range(pulse_len):
            idx = start + offset
            if idx >= total:
                break
            env = 1.0 - (offset / float(pulse_len))
            val = int(20000 * env * math.sin(2.0 * math.pi * 220.0 * (offset / float(sample_rate))))
            samples[idx] = val
    return samples.tobytes()


def test_beat_detection_and_monotonic_snap() -> None:
    config = load_config(REPO_ROOT / "config")
    sr = int(config.cell_values["beat_decode_sample_rate_hz"])
    true_beats = [0.5, 1.0, 1.5, 2.0, 2.5]
    pcm = _make_pulse_pcm(sr, 3.0, true_beats)
    analysis = detect_beats_from_pcm_bytes(pcm, config, sample_rate_hz=sr)
    assert len(analysis.onset_times_sec) >= 4
    assert 100.0 <= analysis.estimated_bpm <= 140.0

    snap = snap_cut_times([0.93, 2.08], true_beats, 3.0, config, max_snap_sec=0.15)
    assert snap.snapped_cuts_sec == (1.0, 2.0)
    assert snap.snapped_count == 2
    assert snap.snapped_cuts_sec[0] < snap.snapped_cuts_sec[1]


def test_broll_splice_overlap_and_bounds_checks() -> None:
    config = load_config(REPO_ROOT / "config")
    good = [
        SourceClip("cw1", "/tmp/c1.mp4", "cutaway", 0.0, 0.8, "r1", target_start_sec=0.5),
        SourceClip("cw2", "/tmp/c2.mp4", "cutaway", 0.0, 0.7, "r1", target_start_sec=1.5),
    ]
    plan, errors = validate_and_plan_cutaways(good, 3.0, config)
    assert errors == []
    assert len(plan) == 2
    assert "between(t," in plan[0].enable_expr

    overlapping = [
        SourceClip("cw1", "/tmp/c1.mp4", "cutaway", 0.0, 1.0, "r1", target_start_sec=0.5),
        SourceClip("cw2", "/tmp/c2.mp4", "cutaway", 0.0, 0.8, "r1", target_start_sec=1.2),
    ]
    _, ov_errors = validate_and_plan_cutaways(overlapping, 3.0, config)
    assert any("overlaps" in msg for msg in ov_errors)

    past_end = [
        SourceClip("cw3", "/tmp/c3.mp4", "cutaway", 0.0, 1.2, "r1", target_start_sec=2.2),
    ]
    _, end_errors = validate_and_plan_cutaways(past_end, 3.0, config)
    assert any("past primary duration" in msg for msg in end_errors)


@pytest.mark.parametrize("mode", ["crop_center", "blurred_pad_card", "split_stack"])
def test_reframe_modes_and_safe_zone(mode: str) -> None:
    config = load_config(REPO_ROOT / "config")
    profile = config.get_profile("portrait_short_9x16")
    res = build_reframe_filter(mode, profile, config, "0:v", "outv")
    assert res["mode"] == mode
    assert str(profile.width) in res["filter"]
    assert str(profile.height) in res["filter"]

    inside = NormalizedRect(left=0.1, top=0.1, right=0.8, bottom=0.8)
    assert validate_safe_zone(inside, profile, config) == []
    outside = NormalizedRect(left=0.01, top=0.01, right=0.99, bottom=0.99)
    assert len(validate_safe_zone(outside, profile, config)) == 4


def test_captions_fallback_srt_ass_and_band_validation() -> None:
    config = load_config(REPO_ROOT / "config")
    profile = config.get_profile("portrait_short_9x16")
    segs = generate_char_timed_segments(
        "Deterministic captions keep text strictly inside the lower safe band without overlap.",
        0.0,
        4.0,
        config,
    )
    assert len(segs) >= 2
    assert validate_caption_segments(segs, profile, config, timeline_duration_sec=4.0) == []

    srt = generate_srt(segs, config)
    ass = generate_ass(segs, profile, config)
    assert "00:00:00,000 -->" in srt
    assert f"PlayResX: {profile.width}" in ass
    assert f"PlayResY: {profile.height}" in ass
    assert "Style: CaptionBand," in ass

    bad_overlap = [
        CaptionSegment("c1", 0.0, 1.5, "First cue"),
        CaptionSegment("c2", 1.2, 2.5, "Second cue"),
    ]
    errs = validate_caption_segments(bad_overlap, profile, config, timeline_duration_sec=3.0)
    assert any("overlaps" in msg for msg in errs)


def test_chapters_formatting_with_and_without_hours() -> None:
    config = load_config(REPO_ROOT / "config")
    short_txt = build_chapters_text(
        [ChapterMarker("c1", 15.0, "Middle")],
        30.0,
        config,
    )
    assert short_txt.startswith("00:00 Start\n00:15 Middle\n")
    long_txt = build_chapters_text(
        [ChapterMarker("c0", 0.0, "Opening"), ChapterMarker("c1", 3665.0, "Part Two")],
        4000.0,
        config,
    )
    assert "00:00:00 Opening\n01:01:05 Part Two\n" == long_txt


def test_composer_dry_run_and_disk_guard(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = load_config(REPO_ROOT / "config")
    manifest = manifest_from_dict(
        {
            "manifest_id": "m_dry_01",
            "title": "Dry Run Test",
            "profile_id": "compact_preview_9x16",
            "commercial_intent": False,
            "derivative_intent": True,
            "burn_captions": True,
            "caption_fallback_text": "Dry run caption test line.",
            "clips": [
                {
                    "clip_id": "p1",
                    "path": str(tmp_path / "src1.mp4"),
                    "in_sec": 0.0,
                    "out_sec": 2.0,
                    "rights_id": "r1",
                }
            ],
            "rights_records": [
                {
                    "rights_id": "r1",
                    "license_type": "cc0_1_0",
                    "status": "approved",
                    "commercial_use_allowed": True,
                    "derivatives_allowed": True,
                    "attribution_required": False,
                    "attribution_text": "",
                    "creator": "Synthetic Generator",
                }
            ],
        }
    )
    out_file = tmp_path / "out.mp4"
    plan = render_remix(manifest, out_file, config, dry_run=True)
    assert plan["dry_run"] is True
    assert plan["rendered"] is False
    assert plan["argv"][0] == "ffmpeg"
    assert not out_file.exists()
    assert plan["approval_required_before_post"] is True

    Usage = namedtuple("Usage", ["total", "used", "free"])
    monkeypatch.setattr(shutil, "disk_usage", lambda _path: Usage(1000, 999, 1))
    with pytest.raises(InsufficientDiskSpaceError):
        check_disk_space(out_file, config, estimated_output_bytes=1024, enforce=True)
