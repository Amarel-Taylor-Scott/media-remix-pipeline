"""SRT and ASS caption generators constrained to a non-overlapping caption band."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .grid_runtime import DeliveryProfile, RemixConfig
from .manifest import CaptionSegment
from .reframe import NormalizedRect, validate_safe_zone


class CaptionError(ValueError):
    """Raised when caption timing, wrapping, or safe-band checks fail."""


def _wrap_text(text: str, max_chars_per_line: int) -> list[str]:
    words = text.split()
    if not words:
        return []
    lines: list[str] = []
    current = words[0]
    for word in words[1:]:
        candidate = f"{current} {word}"
        if len(candidate) <= max_chars_per_line:
            current = candidate
        else:
            lines.append(current)
            current = word
    lines.append(current)
    return lines


def generate_char_timed_segments(
    text: str,
    start_sec: float,
    end_sec: float,
    config: RemixConfig,
) -> tuple[CaptionSegment, ...]:
    """Deterministic character-proportional caption timing fallback."""
    cleaned = " ".join(text.split())
    if not cleaned:
        return ()
    total_span = end_sec - start_sec
    if total_span <= 0.0:
        raise CaptionError("Caption fallback span must be positive.")

    max_chars = int(config.captions["max_chars_per_line"])
    max_lines = int(config.captions["max_lines_per_cue"])
    min_cue = float(config.captions["min_cue_duration_sec"])
    precision = int(config.math["time_precision"])

    lines = _wrap_text(cleaned, max_chars)
    chunks: list[str] = []
    idx = 0
    while idx < len(lines):
        group = lines[idx : idx + max_lines]
        chunks.append("\n".join(group))
        idx += max_lines

    char_weights = [max(1, len(chunk.replace("\n", " "))) for chunk in chunks]
    total_weight = float(sum(char_weights))
    segments: list[CaptionSegment] = []
    cursor = start_sec

    for cue_idx, (chunk, weight) in enumerate(zip(chunks, char_weights)):
        if cue_idx == len(chunks) - 1:
            cue_end = end_sec
        else:
            share = total_span * (float(weight) / total_weight)
            remaining_cues = len(chunks) - cue_idx - 1
            max_allowed_end = end_sec - (min_cue * float(remaining_cues))
            cue_end = min(max_allowed_end, max(cursor + min_cue, cursor + share))
            if cue_end <= cursor:
                cue_end = cursor + (total_span / float(len(chunks)))
        cue_number = cue_idx + 1
        segments.append(
            CaptionSegment(
                segment_id=f"cap_{cue_number}",
                start_sec=round(cursor, precision),
                end_sec=round(cue_end, precision),
                text=chunk,
            )
        )
        cursor = cue_end

    return tuple(segments)


def validate_caption_band(profile: DeliveryProfile, config: RemixConfig) -> list[str]:
    """Verify the profile caption band lies inside safe margins and avoids subject band."""
    eps = float(config.reframe["safe_zone_epsilon"])
    cb = profile.caption_band
    pb = profile.primary_subject_band
    rect = NormalizedRect(
        left=cb.left_ratio,
        top=cb.top_ratio,
        right=cb.right_ratio,
        bottom=cb.bottom_ratio,
    )
    errors = validate_safe_zone(rect, profile, config)
    if cb.top_ratio < pb.bottom_ratio - eps:
        errors.append(
            f"Caption band top {cb.top_ratio} overlaps primary subject bottom {pb.bottom_ratio}."
        )
    return errors


def validate_caption_segments(
    segments: tuple[CaptionSegment, ...] | list[CaptionSegment],
    profile: DeliveryProfile,
    config: RemixConfig,
    timeline_duration_sec: float | None = None,
) -> list[str]:
    """Validate caption band geometry, cue timing, non-overlap, and line budgets."""
    errors = validate_caption_band(profile, config)
    eps = float(config.captions["overlap_epsilon_sec"])
    max_chars = int(config.captions["max_chars_per_line"])
    max_lines = int(config.captions["max_lines_per_cue"])
    max_dur = float(config.captions["max_cue_duration_sec"])

    prev_end: float | None = None
    prev_id = ""
    for seg in segments:
        if not seg.text.strip():
            errors.append(f"Caption {seg.segment_id} text is empty.")
        if seg.start_sec < -eps:
            errors.append(f"Caption {seg.segment_id} starts before zero.")
        if seg.end_sec <= seg.start_sec + eps:
            errors.append(f"Caption {seg.segment_id} end_sec must exceed start_sec.")
        if timeline_duration_sec is not None and seg.end_sec > timeline_duration_sec + eps:
            errors.append(
                f"Caption {seg.segment_id} ends past timeline duration {timeline_duration_sec}."
            )
        if (seg.end_sec - seg.start_sec) > max_dur + eps:
            errors.append(f"Caption {seg.segment_id} exceeds max_cue_duration_sec {max_dur}.")
        if prev_end is not None and seg.start_sec < prev_end - eps:
            errors.append(f"Caption {seg.segment_id} overlaps previous cue {prev_id}.")
        lines = seg.text.splitlines()
        if len(lines) > max_lines:
            errors.append(f"Caption {seg.segment_id} exceeds max_lines_per_cue {max_lines}.")
        for line in lines:
            if len(line) > max_chars:
                errors.append(
                    f"Caption {seg.segment_id} line length {len(line)} exceeds max_chars_per_line {max_chars}."
                )
        prev_end = seg.end_sec
        prev_id = seg.segment_id
    return errors


def _format_srt_timestamp(seconds: float, config: RemixConfig) -> str:
    ms_per_sec = int(config.math["ms_per_sec"])
    sec_per_min = int(config.math["seconds_per_minute"])
    sec_per_hr = int(config.math["seconds_per_hour"])
    total_ms = max(0, int(round(seconds * float(ms_per_sec))))
    hours = total_ms // (sec_per_hr * ms_per_sec)
    rem = total_ms % (sec_per_hr * ms_per_sec)
    minutes = rem // (sec_per_min * ms_per_sec)
    rem = rem % (sec_per_min * ms_per_sec)
    secs = rem // ms_per_sec
    millis = rem % ms_per_sec
    hw = int(config.captions["srt_hour_digits"])
    mw = int(config.captions["srt_minute_digits"])
    sw = int(config.captions["srt_second_digits"])
    msw = int(config.captions["srt_ms_digits"])
    return f"{hours:0{hw}d}:{minutes:0{mw}d}:{secs:0{sw}d},{millis:0{msw}d}"


def _format_ass_timestamp(seconds: float, config: RemixConfig) -> str:
    cs_per_sec = int(config.math["centiseconds_per_sec"])
    sec_per_min = int(config.math["seconds_per_minute"])
    sec_per_hr = int(config.math["seconds_per_hour"])
    total_cs = max(0, int(round(seconds * float(cs_per_sec))))
    hours = total_cs // (sec_per_hr * cs_per_sec)
    rem = total_cs % (sec_per_hr * cs_per_sec)
    minutes = rem // (sec_per_min * cs_per_sec)
    rem = rem % (sec_per_min * cs_per_sec)
    secs = rem // cs_per_sec
    cs = rem % cs_per_sec
    mw = int(config.captions["srt_minute_digits"])
    sw = int(config.captions["srt_second_digits"])
    csw = int(config.captions["ass_cs_digits"])
    return f"{hours}:{minutes:0{mw}d}:{secs:0{sw}d}.{cs:0{csw}d}"


def _escape_ass_text(text: str) -> str:
    return text.replace("\\", "\\\\").replace("{", "\\{").replace("}", "\\}").replace("\n", "\\N")


def generate_srt(
    segments: tuple[CaptionSegment, ...] | list[CaptionSegment],
    config: RemixConfig,
) -> str:
    """Render caption segments as deterministic SRT subtitle text."""
    blocks: list[str] = []
    for idx, seg in enumerate(segments):
        cue_num = idx + 1
        start_s = _format_srt_timestamp(seg.start_sec, config)
        end_s = _format_srt_timestamp(seg.end_sec, config)
        blocks.append(f"{cue_num}\n{start_s} --> {end_s}\n{seg.text}\n")
    return "\n".join(blocks)


def generate_ass(
    segments: tuple[CaptionSegment, ...] | list[CaptionSegment],
    profile: DeliveryProfile,
    config: RemixConfig,
) -> str:
    """Render caption segments as ASS script anchored strictly inside profile.caption_band."""
    band_errors = validate_caption_band(profile, config)
    if band_errors:
        raise CaptionError("; ".join(band_errors))

    cap_cfg = config.captions
    cb = profile.caption_band
    margin_left = int(round(cb.left_ratio * float(profile.width)))
    margin_right = int(round((1.0 - cb.right_ratio) * float(profile.width)))
    margin_vertical = int(round((1.0 - cb.bottom_ratio) * float(profile.height)))
    font_size = max(
        int(cap_cfg["min_font_size_px"]),
        int(round(float(profile.height) * float(cap_cfg["font_size_height_ratio"]))),
    )
    font_name = str(cap_cfg["font_name"])
    outline_px = int(cap_cfg["outline_px"])
    shadow_px = int(cap_cfg["shadow_px"])
    align = int(cap_cfg["ass_alignment_bottom_center"])
    border_style = int(cap_cfg["ass_border_style"])
    scale_pct = int(cap_cfg["ass_scale_percent"])
    bold_flag = int(cap_cfg["ass_bold_flag"])
    italic_flag = int(cap_cfg["ass_italic_flag"])
    pri = str(cap_cfg["primary_colour_ass"])
    sec = str(cap_cfg["secondary_colour_ass"])
    out_col = str(cap_cfg["outline_colour_ass"])
    back_col = str(cap_cfg["back_colour_ass"])

    header = [
        "[Script Info]",
        "ScriptType: v4.00+",
        f"PlayResX: {profile.width}",
        f"PlayResY: {profile.height}",
        "WrapStyle: 0",
        "ScaledBorderAndShadow: yes",
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, "
        "BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, "
        "BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        (
            f"Style: CaptionBand,{font_name},{font_size},{pri},{sec},{out_col},{back_col},"
            f"{bold_flag},{italic_flag},0,0,{scale_pct},{scale_pct},0,0,"
            f"{border_style},{outline_px},{shadow_px},{align},{margin_left},{margin_right},{margin_vertical},1"
        ),
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    for seg in segments:
        start_s = _format_ass_timestamp(seg.start_sec, config)
        end_s = _format_ass_timestamp(seg.end_sec, config)
        speaker = seg.speaker.replace(",", " ")
        escaped = _escape_ass_text(seg.text)
        header.append(f"Dialogue: 0,{start_s},{end_s},CaptionBand,{speaker},0,0,0,,{escaped}")
    return "\n".join(header) + "\n"


def write_caption_artifacts(
    segments: tuple[CaptionSegment, ...] | list[CaptionSegment],
    profile: DeliveryProfile,
    config: RemixConfig,
    stem_path: str | Path,
) -> dict[str, Any]:
    """Write both .srt and .ass caption sidecar files and return paths metadata."""
    base = Path(stem_path)
    base.parent.mkdir(parents=True, exist_ok=True)
    srt_path = base.with_suffix(".srt")
    ass_path = base.with_suffix(".ass")
    srt_path.write_text(generate_srt(segments, config), encoding="utf-8")
    ass_path.write_text(generate_ass(segments, profile, config), encoding="utf-8")
    return {
        "srt_path": str(srt_path),
        "ass_path": str(ass_path),
        "cue_count": len(segments),
        "caption_band": {
            "top_ratio": profile.caption_band.top_ratio,
            "bottom_ratio": profile.caption_band.bottom_ratio,
            "left_ratio": profile.caption_band.left_ratio,
            "right_ratio": profile.caption_band.right_ratio,
        },
    }
