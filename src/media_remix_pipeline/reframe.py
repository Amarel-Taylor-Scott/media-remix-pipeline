"""Aspect reframe planner (crop_center, blurred_pad_card, split_stack) and safe-zone checks."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .grid_runtime import DeliveryProfile, RemixConfig

SUPPORTED_REFRAME_MODES = ("crop_center", "blurred_pad_card", "split_stack")


class ReframeError(ValueError):
    """Raised when reframe geometry or mode selection is invalid."""


@dataclass(frozen=True)
class NormalizedRect:
    """Normalized rectangle [0.0, 1.0] measured from top-left canvas corner."""

    left: float
    top: float
    right: float
    bottom: float


def _align_even(value: int, config: RemixConfig) -> int:
    divisor = int(config.math["even_divisor"])
    min_dim = int(config.reframe["min_dimension_px"])
    aligned = max(divisor, (value // divisor) * divisor)
    return max(min_dim, aligned) if value >= min_dim else aligned


def validate_safe_zone(
    rect: NormalizedRect,
    profile: DeliveryProfile,
    config: RemixConfig,
) -> list[str]:
    """Validate that a normalized rectangle lies inside profile safe-zone margins."""
    eps = float(config.reframe["safe_zone_epsilon"])
    sz = profile.safe_zone
    usable_left = sz.left_margin_ratio
    usable_right = 1.0 - sz.right_margin_ratio
    usable_top = sz.top_margin_ratio
    usable_bottom = 1.0 - sz.bottom_margin_ratio
    violations: list[str] = []

    if rect.left >= rect.right or rect.top >= rect.bottom:
        violations.append("Rectangle bounds are inverted or zero-area.")
    if rect.left < usable_left - eps:
        violations.append(f"Left edge {rect.left} intrudes past safe left {usable_left}.")
    if rect.right > usable_right + eps:
        violations.append(f"Right edge {rect.right} intrudes past safe right {usable_right}.")
    if rect.top < usable_top - eps:
        violations.append(f"Top edge {rect.top} intrudes past safe top {usable_top}.")
    if rect.bottom > usable_bottom + eps:
        violations.append(f"Bottom edge {rect.bottom} intrudes past safe bottom {usable_bottom}.")
    return violations


def build_reframe_filter(
    mode: str,
    profile: DeliveryProfile,
    config: RemixConfig,
    input_label: str,
    output_label: str,
    focus_x_ratio: float | None = None,
    focus_y_ratio: float | None = None,
    secondary_label: str | None = None,
    stream_tag: str = "rf0",
) -> dict[str, Any]:
    """Build deterministic FFmpeg filtergraph chain for a target reframe mode."""
    if mode not in SUPPORTED_REFRAME_MODES:
        raise ReframeError(f"Unsupported reframe mode {mode!r}.")
    if mode not in profile.allowed_reframe_modes:
        raise ReframeError(
            f"Reframe mode {mode!r} is disallowed by profile {profile.profile_id}."
        )

    width = profile.width
    height = profile.height
    half = float(config.math["half"])
    fx = half if focus_x_ratio is None else max(0.0, min(1.0, float(focus_x_ratio)))
    fy = half if focus_y_ratio is None else max(0.0, min(1.0, float(focus_y_ratio)))
    sar = int(config.reframe["sar_value"])
    flags = str(config.reframe["scale_flags"])
    pad_color = str(config.reframe["pad_color"])
    pix_fmt = profile.pix_fmt

    if mode == "crop_center":
        x_expr = f"(iw-ow)*{fx}"
        y_expr = f"(ih-oh)*{fy}"
        chain = (
            f"[{input_label}]"
            f"scale=w={width}:h={height}:force_original_aspect_ratio=increase:flags={flags},"
            f"crop=w={width}:h={height}:x='{x_expr}':y='{y_expr}',"
            f"setsar={sar},format={pix_fmt}"
            f"[{output_label}]"
        )
        return {
            "mode": mode,
            "filter": chain,
            "width": width,
            "height": height,
            "focus_x_ratio": fx,
            "focus_y_ratio": fy,
        }

    if mode == "blurred_pad_card":
        even_div = int(config.math["even_divisor"])
        split_count = int(config.reframe["split_half_count"])
        raw_luma_r = int(config.cell_values["blur_luma_radius"])
        raw_chroma_r = int(config.reframe["boxblur_chroma_radius"])
        max_luma_r = max(1, (min(width, height) // even_div) - 1)
        max_chroma_r = max(1, (min(width, height) // (even_div * even_div)) - 1)
        luma_r = min(raw_luma_r, max_luma_r)
        luma_p = int(config.cell_values["blur_luma_power"])
        chroma_r = min(raw_chroma_r, max_chroma_r)
        chroma_p = int(config.reframe["boxblur_chroma_power"])
        fit_ratio = float(config.reframe["foreground_fit_ratio"])
        fg_w = _align_even(int(round(width * fit_ratio)), config)
        fg_h = _align_even(int(round(height * fit_ratio)), config)
        bg_in = f"{stream_tag}_bgin"
        fg_in = f"{stream_tag}_fgin"
        bg_out = f"{stream_tag}_bg"
        fg_out = f"{stream_tag}_fg"
        chain = (
            f"[{input_label}]split={split_count}[{bg_in}][{fg_in}];"
            f"[{bg_in}]scale=w={width}:h={height}:force_original_aspect_ratio=increase:flags={flags},"
            f"crop=w={width}:h={height},boxblur={luma_r}:{luma_p}:{chroma_r}:{chroma_p},"
            f"setsar={sar},format={pix_fmt}[{bg_out}];"
            f"[{fg_in}]scale=w={fg_w}:h={fg_h}:force_original_aspect_ratio=decrease:flags={flags},"
            f"setsar={sar},format={pix_fmt}[{fg_out}];"
            f"[{bg_out}][{fg_out}]overlay=(W-w)*{half}:(H-h)*{half},format={pix_fmt}[{output_label}]"
        )
        return {
            "mode": mode,
            "filter": chain,
            "width": width,
            "height": height,
            "foreground_box": {"width": fg_w, "height": fg_h},
        }

    # split_stack mode
    split_count = int(config.reframe["split_half_count"])
    even_div = int(config.math["even_divisor"])
    half_h = ((height // split_count) // even_div) * even_div
    top_in = f"{stream_tag}_topin"
    bot_in = f"{stream_tag}_botin"
    top_out = f"{stream_tag}_top"
    bot_out = f"{stream_tag}_bot"
    stacked = f"{stream_tag}_stk"
    if secondary_label is not None:
        split_prefix = ""
        top_src = input_label
        bot_src = secondary_label
    else:
        split_prefix = f"[{input_label}]split={split_count}[{top_in}][{bot_in}];"
        top_src = top_in
        bot_src = bot_in

    chain = (
        f"{split_prefix}"
        f"[{top_src}]scale=w={width}:h={half_h}:force_original_aspect_ratio=increase:flags={flags},"
        f"crop=w={width}:h={half_h}:x='(iw-ow)*{fx}':y='0',setsar={sar},format={pix_fmt}[{top_out}];"
        f"[{bot_src}]scale=w={width}:h={half_h}:force_original_aspect_ratio=increase:flags={flags},"
        f"crop=w={width}:h={half_h}:x='(iw-ow)*{fx}':y='(ih-oh)',setsar={sar},format={pix_fmt}[{bot_out}];"
        f"[{top_out}][{bot_out}]vstack=inputs={split_count}[{stacked}];"
        f"[{stacked}]pad=w={width}:h={height}:x=0:y=0:color={pad_color},setsar={sar},format={pix_fmt}[{output_label}]"
    )
    return {
        "mode": mode,
        "filter": chain,
        "width": width,
        "height": height,
        "panel_height": half_h,
    }
