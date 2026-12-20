"""Tests for beat-synced motion-card pacing analyzer and EDL waveform envelope exporter."""

from __future__ import annotations

import math

import pytest

from media_remix_pipeline.grid_runtime import load_config
from media_remix_pipeline.pacing_envelope import (
    analyze_motion_card_pacing,
    compute_waveform_envelope,
    export_edl_waveform_envelope,
)


def test_compute_waveform_envelope_normalizes_buckets() -> None:
    cfg = load_config()
    samples = [int(math.sin(i * 0.25) * 12000) for i in range(400)]
    env = compute_waveform_envelope(samples, sample_rate_hz=100, bucket_count=8, config=cfg)
    assert env["duration_sec"] == pytest.approx(4.0)
    assert len(env["rms_normalized"]) == 8
    assert max(env["peak_normalized"]) == pytest.approx(1.0)
    empty = compute_waveform_envelope([], sample_rate_hz=100, bucket_count=4, config=cfg)
    assert empty["rms_normalized"] == []


def test_analyze_motion_card_pacing_and_edl_export() -> None:
    cfg = load_config()
    pacing = analyze_motion_card_pacing([2.0, 4.0, 6.0, 8.0], duration_sec=10.0, estimated_bpm=120.0, config=cfg)
    assert pacing["cut_count"] == 4
    assert pacing["mean_hold_sec"] == pytest.approx(2.0)
    assert pacing["beats_per_card"] == pytest.approx(4.0)
    assert pacing["origin"] == "modeled"

    env = compute_waveform_envelope([1000, -1000] * 100, sample_rate_hz=20, bucket_count=5, config=cfg)
    bundle = export_edl_waveform_envelope(env, pacing, source_id="clip_001")
    assert bundle["draft_only"] is True and bundle["auto_publish"] is False
    assert bundle["source_id"] == "clip_001"


def test_pacing_rejects_non_positive_duration() -> None:
    cfg = load_config()
    with pytest.raises(ValueError):
        analyze_motion_card_pacing([], duration_sec=0.0, estimated_bpm=120.0, config=cfg)
