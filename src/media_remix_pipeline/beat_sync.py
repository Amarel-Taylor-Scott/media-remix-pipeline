"""FFmpeg PCM decode energy/onset detector and monotonic cut-time snapper."""

from __future__ import annotations

from array import array
from dataclasses import dataclass
import math
from pathlib import Path
import subprocess
import sys
from typing import Any

from .grid_runtime import RemixConfig


class BeatSyncError(RuntimeError):
    """Raised when PCM decoding or beat analysis fails."""


@dataclass(frozen=True)
class BeatAnalysis:
    """Detected onset timestamps and tempo estimate for an audio stream."""

    sample_rate_hz: int
    duration_sec: float
    onset_times_sec: tuple[float, ...]
    estimated_bpm: float
    energy_peak: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "sample_rate_hz": self.sample_rate_hz,
            "duration_sec": self.duration_sec,
            "onset_count": len(self.onset_times_sec),
            "onset_times_sec": list(self.onset_times_sec),
            "estimated_bpm": self.estimated_bpm,
            "energy_peak": self.energy_peak,
        }


@dataclass(frozen=True)
class SnapResult:
    """Original and beat-snapped interior cut times with deltas."""

    original_cuts_sec: tuple[float, ...]
    snapped_cuts_sec: tuple[float, ...]
    deltas_sec: tuple[float, ...]
    snapped_count: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "original_cuts_sec": list(self.original_cuts_sec),
            "snapped_cuts_sec": list(self.snapped_cuts_sec),
            "deltas_sec": list(self.deltas_sec),
            "snapped_count": self.snapped_count,
        }


def _pcm_bytes_to_samples(pcm_bytes: bytes) -> array:
    samples = array("h")
    samples.frombytes(pcm_bytes)
    if sys.byteorder == "big":
        samples.byteswap()
    return samples


def _estimate_bpm(onset_times: list[float], config: RemixConfig) -> float:
    if len(onset_times) < 1 + 1:
        return 0.0
    min_bpm = float(config.audio["min_bpm"])
    max_bpm = float(config.audio["max_bpm"])
    bin_width = float(config.audio["bpm_histogram_bin_width"])
    sec_per_min = float(config.math["seconds_per_minute"])
    precision = int(config.math["decimal_precision"])

    bins: dict[int, int] = {}
    for idx in range(1, len(onset_times)):
        delta = onset_times[idx] - onset_times[idx - 1]
        if delta <= 0.0:
            continue
        bpm = sec_per_min / delta
        if bpm < min_bpm or bpm > max_bpm:
            continue
        bucket = int(round(bpm / bin_width))
        bins[bucket] = bins.get(bucket, 0) + 1

    if not bins:
        return 0.0
    best_bucket = max(bins, key=lambda key: (bins[key], -key))
    return round(best_bucket * bin_width, precision)


def detect_beats_from_pcm_bytes(
    pcm_bytes: bytes,
    config: RemixConfig,
    sample_rate_hz: int | None = None,
) -> BeatAnalysis:
    """Detect rhythmic onset timestamps from mono signed 16-bit LE PCM bytes."""
    sr = int(sample_rate_hz or config.cell_values["beat_decode_sample_rate_hz"])
    ms_per_sec = float(config.math["ms_per_sec"])
    window_ms = float(config.cell_values["beat_window_ms"])
    hop_ms = float(config.cell_values["beat_hop_ms"])
    adaptive_mult = float(config.cell_values["beat_adaptive_multiplier"])
    min_gap_sec = float(config.cell_values["beat_min_gap_sec"])
    max_mag = float(config.audio["max_int16_magnitude"])
    radius = int(config.audio["local_avg_radius_frames"])
    min_energy = float(config.audio["min_onset_energy"])
    precision = int(config.math["decimal_precision"])

    samples = _pcm_bytes_to_samples(pcm_bytes)
    total_samples = len(samples)
    if total_samples == 0:
        return BeatAnalysis(sr, 0.0, (), 0.0, 0.0)

    duration_sec = round(total_samples / float(sr), precision)
    window_len = max(1, int(round(sr * window_ms / ms_per_sec)))
    hop_len = max(1, int(round(sr * hop_ms / ms_per_sec)))
    if total_samples < window_len:
        return BeatAnalysis(sr, duration_sec, (), 0.0, 0.0)

    energies: list[float] = []
    pos = 0
    while pos + window_len <= total_samples:
        acc = 0.0
        for s_idx in range(pos, pos + window_len):
            norm = samples[s_idx] / max_mag
            acc += norm * norm
        energies.append(math.sqrt(acc / float(window_len)))
        pos += hop_len

    peak_energy = max(energies) if energies else 0.0
    flux: list[float] = [0.0]
    for idx in range(1, len(energies)):
        diff = energies[idx] - energies[idx - 1]
        flux.append(diff if diff > 0.0 else 0.0)

    candidates: list[tuple[int, float]] = []
    frame_count = len(flux)
    for idx in range(1, frame_count - 1):
        val = flux[idx]
        if val < min_energy:
            continue
        if val < flux[idx - 1] or val < flux[idx + 1]:
            continue
        lo = max(0, idx - radius)
        hi = min(frame_count, idx + radius + 1)
        window_slice = flux[lo:hi]
        local_mean = sum(window_slice) / float(len(window_slice))
        threshold = max(min_energy, local_mean * adaptive_mult)
        if val >= threshold:
            candidates.append((idx, val))

    # Keep strongest peak inside each min_gap_sec window
    selected: list[tuple[float, float]] = []
    for idx, strength in candidates:
        t_sec = (idx * hop_len) / float(sr)
        if selected and (t_sec - selected[-1][0]) < min_gap_sec:
            if strength > selected[-1][1]:
                selected[-1] = (t_sec, strength)
            continue
        selected.append((t_sec, strength))

    onset_times = [round(item[0], precision) for item in selected]
    bpm = _estimate_bpm(onset_times, config)
    return BeatAnalysis(
        sample_rate_hz=sr,
        duration_sec=duration_sec,
        onset_times_sec=tuple(onset_times),
        estimated_bpm=bpm,
        energy_peak=round(peak_energy, precision),
    )


def decode_audio_to_pcm(media_path: str | Path, config: RemixConfig) -> bytes:
    """Decode input media audio track to mono PCM s16le via local FFmpeg."""
    target = Path(media_path)
    if not target.is_file():
        raise BeatSyncError(f"Input media not found: {target}")
    sr = int(config.cell_values["beat_decode_sample_rate_hz"])
    timeout = int(config.cell_values["ffmpeg_timeout_sec"])
    argv = [
        "ffmpeg",
        "-v",
        "error",
        "-i",
        str(target),
        "-vn",
        "-ac",
        "1",
        "-ar",
        str(sr),
        "-f",
        "s16le",
        "pipe:1",
    ]
    proc = subprocess.run(argv, capture_output=True, timeout=timeout, check=False)
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", errors="replace").strip()
        raise BeatSyncError(f"FFmpeg PCM decode failed for {target}: {err}")
    return proc.stdout


def analyze_beats(media_path: str | Path, config: RemixConfig) -> BeatAnalysis:
    """Decode an input media file with FFmpeg and detect beat onset timestamps."""
    pcm_bytes = decode_audio_to_pcm(media_path, config)
    return detect_beats_from_pcm_bytes(pcm_bytes, config)


def snap_cut_times(
    cut_times_sec: list[float] | tuple[float, ...],
    beat_times_sec: list[float] | tuple[float, ...],
    timeline_duration_sec: float,
    config: RemixConfig,
    max_snap_sec: float | None = None,
) -> SnapResult:
    """Snap interior cut points to nearest beat while preserving strict monotonicity."""
    tolerance = (
        float(max_snap_sec)
        if max_snap_sec is not None
        else float(config.cell_values["beat_snap_tolerance_sec"])
    )
    min_seg = float(config.audio["min_segment_after_snap_sec"])
    precision = int(config.math["decimal_precision"])
    eps = float(config.math["time_epsilon"])

    sorted_beats = sorted(beat_times_sec)
    snapped: list[float] = []
    deltas: list[float] = []
    snapped_count = 0
    prev_cut = 0.0

    for cut in cut_times_sec:
        target_cut = float(cut)
        chosen = target_cut
        if sorted_beats and target_cut > eps and target_cut < timeline_duration_sec - eps:
            nearest = min(sorted_beats, key=lambda beat: abs(beat - target_cut))
            if abs(nearest - target_cut) <= tolerance:
                low_bound = prev_cut + min_seg
                high_bound = timeline_duration_sec - min_seg
                if low_bound <= nearest <= high_bound:
                    chosen = nearest
        if chosen <= prev_cut + eps:
            chosen = max(target_cut, prev_cut + min_seg)
        chosen = min(chosen, timeline_duration_sec - min_seg) if timeline_duration_sec > min_seg else chosen
        delta = round(chosen - target_cut, precision)
        if abs(delta) > eps:
            snapped_count += 1
        snapped.append(round(chosen, precision))
        deltas.append(delta)
        prev_cut = chosen

    return SnapResult(
        original_cuts_sec=tuple(round(float(c), precision) for c in cut_times_sec),
        snapped_cuts_sec=tuple(snapped),
        deltas_sec=tuple(deltas),
        snapped_count=snapped_count,
    )
