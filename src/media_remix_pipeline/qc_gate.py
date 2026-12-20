"""FFprobe stream verification, EBU R128 loudness check, and PNG contact sheet QC gate."""

from __future__ import annotations

import json
import math
from pathlib import Path
import re
import subprocess
from typing import Any

from .grid_runtime import DeliveryProfile, RemixConfig


class QCGateError(RuntimeError):
    """Raised when ffprobe, loudness analysis, or contact-sheet generation fails."""


def _parse_frame_rate(raw_rate: str) -> float:
    cleaned = raw_rate.strip()
    if not cleaned:
        return 0.0
    if "/" in cleaned:
        parts = cleaned.split("/", 1)
        num = float(parts[0])
        den = float(parts[1])
        return num / den if den > 0.0 else 0.0
    return float(cleaned)


def _parse_duration_tag(raw_value: str, config: RemixConfig) -> float | None:
    cleaned = raw_value.strip()
    if not cleaned or cleaned.upper() == "N/A":
        return None
    parts = cleaned.split(":")
    multipliers = (
        1.0,
        float(config.math["seconds_per_minute"]),
        float(config.math["seconds_per_hour"]),
    )
    if len(parts) > len(multipliers):
        return None
    total = 0.0
    try:
        for token, factor in zip(reversed(parts), multipliers):
            val = float(token)
            if not math.isfinite(val) or val < 0.0:
                return None
            total += val * factor
    except ValueError:
        return None
    return total if math.isfinite(total) else None


def _extract_stream_duration_sec(stream: dict[str, Any] | None, config: RemixConfig) -> float | None:
    if stream is None:
        return None
    raw = stream.get("duration")
    if raw is not None:
        cleaned = str(raw).strip()
        if cleaned and cleaned.upper() != "N/A":
            try:
                val = float(cleaned)
                if math.isfinite(val) and val >= 0.0:
                    return val
            except ValueError:
                pass
    tags = stream.get("tags")
    if isinstance(tags, dict):
        for key in ("DURATION", "duration"):
            tag_val = tags.get(key)
            if tag_val is not None:
                parsed = _parse_duration_tag(str(tag_val), config)
                if parsed is not None:
                    return parsed
    return None


def probe_media(media_path: str | Path, config: RemixConfig) -> dict[str, Any]:
    """Run ffprobe and return parsed format and streams metadata."""
    target = Path(media_path)
    if not target.is_file():
        raise QCGateError(f"Media file not found for probing: {target}")
    timeout = int(config.ffmpeg["ffprobe_timeout_sec"])
    argv = [
        "ffprobe",
        "-v",
        "quiet",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        str(target),
    ]
    proc = subprocess.run(argv, capture_output=True, timeout=timeout, check=False)
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", errors="replace").strip()
        raise QCGateError(f"ffprobe failed for {target}: {err}")
    return json.loads(proc.stdout.decode("utf-8"))


def measure_ebur128(media_path: str | Path, config: RemixConfig) -> dict[str, Any]:
    """Measure integrated loudness (LUFS), LRA (LU), and true peak (dBFS/dBTP)."""
    target = Path(media_path)
    timeout = int(config.cell_values["ffmpeg_timeout_sec"])
    argv = [
        "ffmpeg",
        "-nostats",
        "-hide_banner",
        "-i",
        str(target),
        "-filter_complex",
        "ebur128=peak=true",
        "-f",
        "null",
        "-",
    ]
    proc = subprocess.run(argv, capture_output=True, timeout=timeout, check=False)
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", errors="replace").strip()
        raise QCGateError(f"EBU R128 scan failed for {target}: {err}")
    stderr_text = proc.stderr.decode("utf-8", errors="replace")
    marker = stderr_text.rfind("Summary:")
    summary = stderr_text[marker:] if marker >= 0 else stderr_text

    def _grab(pattern: str) -> float | None:
        match = re.search(pattern, summary, flags=re.DOTALL)
        if not match:
            return None
        token = match.group(1).strip()
        if "inf" in token.lower() or "nan" in token.lower():
            return None
        return float(token)

    integrated = _grab(r"Integrated loudness:.*?I:\s*([+-]?\d+(?:\.\d+)?)\s*LUFS")
    if integrated is None:
        integrated = _grab(r"\bI:\s*([+-]?\d+(?:\.\d+)?)\s*LUFS")
    lra = _grab(r"Loudness range:.*?LRA:\s*([+-]?\d+(?:\.\d+)?)\s*LU")
    if lra is None:
        lra = _grab(r"\bLRA:\s*([+-]?\d+(?:\.\d+)?)\s*LU")
    peak = _grab(r"True peak:.*?Peak:\s*([+-]?\d+(?:\.\d+)?)\s*dB")
    if peak is None:
        peak = _grab(r"\bPeak:\s*([+-]?\d+(?:\.\d+)?)\s*dB")

    return {
        "integrated_lufs": integrated,
        "lra_lu": lra,
        "true_peak_dbtp": peak,
    }


def generate_contact_sheet(
    media_path: str | Path,
    output_png: str | Path,
    duration_sec: float,
    config: RemixConfig,
) -> dict[str, Any]:
    """Generate a tiled PNG contact sheet covering evenly spaced timeline frames."""
    target = Path(media_path)
    out_png = Path(output_png).resolve()
    out_png.parent.mkdir(parents=True, exist_ok=True)
    cols = int(config.cell_values["contact_sheet_cols"])
    rows = int(config.cell_values["contact_sheet_rows"])
    total_tiles = max(1, cols * rows)
    thumb_w = int(config.ffmpeg["contact_sheet_thumb_width_px"])
    pad = int(config.ffmpeg["contact_sheet_padding_px"])
    margin = int(config.ffmpeg["contact_sheet_margin_px"])
    timeout = int(config.cell_values["ffmpeg_timeout_sec"])
    safe_dur = max(duration_sec, float(config.math["min_positive_duration_sec"]))
    sample_fps = float(total_tiles) / safe_dur
    vf = f"fps={sample_fps},scale={thumb_w}:-1,tile={cols}x{rows}:padding={pad}:margin={margin}"

    argv = [
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-i",
        str(target),
        "-vf",
        vf,
        "-frames:v",
        "1",
        str(out_png),
    ]
    proc = subprocess.run(argv, capture_output=True, timeout=timeout, check=False)
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", errors="replace").strip()
        raise QCGateError(f"Contact sheet generation failed for {target}: {err}")
    if not out_png.is_file():
        raise QCGateError(f"Contact sheet was not created: {out_png}")

    png_sig = bytes.fromhex(str(config.ffmpeg["png_signature_hex"]))
    header = out_png.read_bytes()
    valid_png = header.startswith(png_sig)
    return {
        "path": str(out_png),
        "cols": cols,
        "rows": rows,
        "bytes": len(header),
        "valid_png_signature": valid_png,
    }


def _check_video_stream(
    video_stream: dict[str, Any] | None,
    profile: DeliveryProfile,
    config: RemixConfig,
    checks: list[dict[str, Any]],
) -> None:
    if video_stream is None:
        checks.append({"check": "video_stream_present", "passed": False, "detail": "Missing video stream."})
        return
    checks.append({"check": "video_stream_present", "passed": True, "detail": str(video_stream.get("codec_name"))})

    width = int(video_stream.get("width", 0))
    height = int(video_stream.get("height", 0))
    checks.append(
        {
            "check": "video_dimensions",
            "passed": width == profile.width and height == profile.height,
            "detail": f"actual={width}x{height} expected={profile.width}x{profile.height}",
        }
    )
    pix_fmt = str(video_stream.get("pix_fmt", ""))
    checks.append(
        {
            "check": "pixel_format",
            "passed": pix_fmt == profile.pix_fmt,
            "detail": f"actual={pix_fmt} expected={profile.pix_fmt}",
        }
    )
    fps = _parse_frame_rate(str(video_stream.get("avg_frame_rate") or "0"))
    if fps <= 0.0:
        fps = _parse_frame_rate(str(video_stream.get("r_frame_rate") or "0"))
    fps_tol = float(config.ffmpeg["fps_tolerance"])
    checks.append(
        {
            "check": "frame_rate",
            "passed": abs(fps - profile.fps) <= fps_tol,
            "detail": f"actual={round(fps, int(config.math['decimal_precision']))} expected={profile.fps}",
        }
    )


def _check_audio_stream(
    audio_stream: dict[str, Any] | None,
    config: RemixConfig,
    checks: list[dict[str, Any]],
) -> None:
    if audio_stream is None:
        checks.append({"check": "audio_stream_present", "passed": False, "detail": "Missing audio stream."})
        return
    checks.append({"check": "audio_stream_present", "passed": True, "detail": str(audio_stream.get("codec_name"))})

    expected_sr = int(config.audio["output_sample_rate_hz"])
    actual_sr = int(audio_stream.get("sample_rate", 0))
    sr_tol = int(config.ffmpeg["sample_rate_tolerance_hz"])
    checks.append(
        {
            "check": "audio_sample_rate",
            "passed": abs(actual_sr - expected_sr) <= sr_tol,
            "detail": f"actual={actual_sr} expected={expected_sr}",
        }
    )
    expected_ch = int(config.audio["output_channels"])
    actual_ch = int(audio_stream.get("channels", 0))
    checks.append(
        {
            "check": "audio_channels",
            "passed": actual_ch == expected_ch,
            "detail": f"actual={actual_ch} expected={expected_ch}",
        }
    )


def run_qc(
    media_path: str | Path,
    profile_id: str,
    config: RemixConfig,
    contact_sheet_path: str | Path | None = None,
    expected_duration_sec: float | None = None,
    require_audio: bool = True,
) -> dict[str, Any]:
    """Run ffprobe, EBU R128 loudness check, and optional contact-sheet generation."""
    profile = config.get_profile(profile_id)
    probe = probe_media(media_path, config)
    streams = probe.get("streams", [])
    fmt = probe.get("format", {})
    video_stream = next((s for s in streams if s.get("codec_type") == "video"), None)
    audio_stream = next((s for s in streams if s.get("codec_type") == "audio"), None)
    duration_sec = float(fmt.get("duration", 0.0))

    checks: list[dict[str, Any]] = []
    _check_video_stream(video_stream, profile, config, checks)

    dur_tol = float(config.ffmpeg["duration_tolerance_sec"])
    if expected_duration_sec is not None:
        checks.append(
            {
                "check": "duration_matches_expected",
                "passed": abs(duration_sec - expected_duration_sec) <= dur_tol,
                "detail": f"actual={duration_sec} expected={expected_duration_sec} tol={dur_tol}",
            }
        )
    else:
        checks.append(
            {
                "check": "duration_in_profile_bounds",
                "passed": (profile.min_duration_sec - dur_tol)
                <= duration_sec
                <= (profile.max_duration_sec + dur_tol),
                "detail": (
                    f"actual={duration_sec} bounds=[{profile.min_duration_sec}, {profile.max_duration_sec}]"
                ),
            }
        )

    precision = int(config.math["decimal_precision"])
    video_duration_sec = _extract_stream_duration_sec(video_stream, config)
    audio_duration_sec = _extract_stream_duration_sec(audio_stream, config)
    av_duration_delta_sec: float | None = None

    loudness: dict[str, Any] | None = None
    if require_audio:
        _check_audio_stream(audio_stream, config, checks)
        if video_stream is not None and audio_stream is not None:
            av_sync_tol = float(config.ffmpeg["av_sync_tolerance_sec"])
            if video_duration_sec is None or audio_duration_sec is None:
                checks.append(
                    {
                        "check": "av_stream_duration_sync",
                        "passed": False,
                        "detail": (
                            f"Missing stream duration: video={video_duration_sec} "
                            f"audio={audio_duration_sec} tol={av_sync_tol}"
                        ),
                    }
                )
            else:
                av_duration_delta_sec = abs(video_duration_sec - audio_duration_sec)
                checks.append(
                    {
                        "check": "av_stream_duration_sync",
                        "passed": av_duration_delta_sec <= av_sync_tol,
                        "detail": (
                            f"video={round(video_duration_sec, precision)} "
                            f"audio={round(audio_duration_sec, precision)} "
                            f"delta={round(av_duration_delta_sec, precision)} "
                            f"tol={av_sync_tol}"
                        ),
                    }
                )
        if audio_stream is not None:
            loudness = measure_ebur128(media_path, config)
            i_lufs = loudness["integrated_lufs"]
            tp_dbtp = loudness["true_peak_dbtp"]
            floor_lufs = float(config.audio["loudness_floor_lufs"])
            lufs_ok = (
                i_lufs is not None
                and i_lufs > floor_lufs
                and abs(i_lufs - profile.loudness_target_lufs) <= profile.loudness_tolerance_lu
            )
            tp_ok = tp_dbtp is not None and tp_dbtp <= profile.true_peak_max_dbtp
            checks.append(
                {
                    "check": "ebur128_integrated_loudness",
                    "passed": lufs_ok,
                    "detail": (
                        f"actual={i_lufs} target={profile.loudness_target_lufs} "
                        f"tol={profile.loudness_tolerance_lu}"
                    ),
                }
            )
            checks.append(
                {
                    "check": "ebur128_true_peak",
                    "passed": tp_ok,
                    "detail": f"actual={tp_dbtp} max={profile.true_peak_max_dbtp}",
                }
            )

    contact_sheet_info: dict[str, Any] | None = None
    if contact_sheet_path is not None:
        contact_sheet_info = generate_contact_sheet(
            media_path, contact_sheet_path, duration_sec, config
        )
        checks.append(
            {
                "check": "contact_sheet_png",
                "passed": bool(contact_sheet_info["valid_png_signature"]),
                "detail": contact_sheet_info["path"],
            }
        )

    all_passed = all(bool(item["passed"]) for item in checks)
    return {
        "passed": all_passed,
        "media_path": str(Path(media_path).resolve()),
        "profile_id": profile.profile_id,
        "duration_sec": round(duration_sec, precision),
        "video_duration_sec": round(video_duration_sec, precision) if video_duration_sec is not None else None,
        "audio_duration_sec": round(audio_duration_sec, precision) if audio_duration_sec is not None else None,
        "av_duration_delta_sec": round(av_duration_delta_sec, precision) if av_duration_delta_sec is not None else None,
        "checks": checks,
        "loudness": loudness,
        "contact_sheet_path": contact_sheet_info["path"] if contact_sheet_info else None,
        "contact_sheet": contact_sheet_info,
        "approval_required_before_post": True,
    }
