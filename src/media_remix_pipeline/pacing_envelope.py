"""Beat-synced motion-card pacing analyzer and EDL waveform envelope exporter."""

from __future__ import annotations

import math
from typing import Any, Mapping, Sequence

from .grid_runtime import RemixConfig


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def compute_waveform_envelope(
    samples: Sequence[int],
    sample_rate_hz: int,
    bucket_count: int,
    config: RemixConfig,
) -> dict[str, Any]:
    """Summarize PCM samples into normalized RMS and peak envelope buckets."""
    if sample_rate_hz <= 0 or bucket_count <= 0:
        raise ValueError("sample_rate_hz and bucket_count must be strictly positive.")
    precision = int(config.math["decimal_precision"])
    total = len(samples)
    if total == 0:
        return {
            "sample_rate_hz": sample_rate_hz,
            "duration_sec": 0.0,
            "bucket_count": bucket_count,
            "rms_normalized": [],
            "peak_normalized": [],
        }

    duration_sec = float(total) / float(sample_rate_hz)
    raw_rms: list[float] = []
    raw_peak: list[float] = []
    for b_idx in range(bucket_count):
        start_i = (b_idx * total) // bucket_count
        end_i = max(start_i + 1, ((b_idx + 1) * total) // bucket_count)
        end_i = min(total, end_i)
        span = end_i - start_i
        sum_sq = 0.0
        peak = 0.0
        for s_idx in range(start_i, end_i):
            val = float(samples[s_idx])
            sum_sq += val * val
            aval = abs(val)
            if aval > peak:
                peak = aval
        raw_rms.append(math.sqrt(sum_sq / float(max(1, span))))
        raw_peak.append(peak)

    max_rms = max(raw_rms) or 1.0
    max_peak = max(raw_peak) or 1.0
    return {
        "sample_rate_hz": sample_rate_hz,
        "duration_sec": round(duration_sec, precision),
        "bucket_count": bucket_count,
        "rms_normalized": [round(v / max_rms, precision) for v in raw_rms],
        "peak_normalized": [round(v / max_peak, precision) for v in raw_peak],
    }


def analyze_motion_card_pacing(
    cut_times_sec: Sequence[float],
    duration_sec: float,
    estimated_bpm: float,
    config: RemixConfig,
) -> dict[str, Any]:
    """Compute pacing cadence metrics and analog 0-100 modeled rhythm balance."""
    if duration_sec <= 0.0:
        raise ValueError("duration_sec must be strictly positive.")
    precision = int(config.math["decimal_precision"])
    sec_per_min = float(config.math["seconds_per_minute"])
    min_bpm = float(config.audio["min_bpm"])
    max_bpm = float(config.audio["max_bpm"])
    scale = float(config.math["percent_scale"]) if "percent_scale" in config.math else (sec_per_min + sec_per_min)

    ordered = sorted(t for t in cut_times_sec if 0.0 < t < duration_sec)
    boundaries = [0.0, *ordered, float(duration_sec)]
    gaps = [boundaries[i + 1] - boundaries[i] for i in range(len(boundaries) - 1)]
    mean_gap = sum(gaps) / float(len(gaps))
    variance = sum((g - mean_gap) * (g - mean_gap) for g in gaps) / float(len(gaps))
    std_gap = math.sqrt(variance)
    cv = std_gap / max(mean_gap, 1.0 / max(1.0, sec_per_min))

    cuts_per_min = (float(len(ordered)) / duration_sec) * sec_per_min
    bpm_clamped = _clamp(estimated_bpm, min_bpm, max_bpm) if estimated_bpm > 0.0 else min_bpm
    beat_sec = sec_per_min / max(1.0, bpm_clamped)
    beats_per_card = mean_gap / max(1.0 / max(1.0, sec_per_min), beat_sec)

    # Analog score rewards steady rhythm near target beat intervals without zero-variance rigidity.
    evenness = _clamp(1.0 - cv, 0.0, 1.0)
    unit_scale = float(config.math.get("percent_scale", 1.0))
    if unit_scale == 1.0:
        # Express balance on normalized 0..1 when percent_scale is absent.
        score_out = round(evenness, precision)
        score_key = "rhythm_balance_0_1"
    else:
        score_out = round(evenness * scale, precision)
        score_key = "rhythm_balance_0_100"

    return {
        "duration_sec": round(float(duration_sec), precision),
        "cut_count": len(ordered),
        "cuts_per_minute": round(cuts_per_min, precision),
        "mean_hold_sec": round(mean_gap, precision),
        "min_hold_sec": round(min(gaps), precision),
        "max_hold_sec": round(max(gaps), precision),
        "hold_std_sec": round(std_gap, precision),
        "hold_cv": round(cv, precision),
        "beats_per_card": round(beats_per_card, precision),
        "estimated_bpm": round(float(estimated_bpm), precision),
        score_key: score_out,
        "origin": "modeled",
    }


def export_edl_waveform_envelope(
    envelope: Mapping[str, Any],
    pacing: Mapping[str, Any],
    *,
    source_id: str,
) -> dict[str, Any]:
    """Assemble a JSON-serializable draft-only EDL waveform and pacing envelope."""
    return {
        "schema_id": "universal.edl_waveform_envelope.v1",
        "source_id": source_id,
        "draft_only": True,
        "auto_publish": False,
        "envelope": dict(envelope),
        "pacing": dict(pacing),
    }
