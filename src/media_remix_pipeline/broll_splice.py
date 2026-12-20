"""Cutaway overlay planner with overlap, bounds, and duration invariants."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .grid_runtime import RemixConfig
from .manifest import SourceClip


class BrollSpliceError(ValueError):
    """Raised when cutaway overlays overlap or violate duration bounds."""


@dataclass(frozen=True)
class CutawayPlanItem:
    """Validated cutaway overlay interval anchored to the primary timeline."""

    clip_id: str
    path: str
    rights_id: str
    source_in_sec: float
    source_out_sec: float
    target_start_sec: float
    target_end_sec: float
    duration_sec: float
    enable_expr: str
    reframe_mode: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "clip_id": self.clip_id,
            "path": self.path,
            "rights_id": self.rights_id,
            "source_in_sec": self.source_in_sec,
            "source_out_sec": self.source_out_sec,
            "target_start_sec": self.target_start_sec,
            "target_end_sec": self.target_end_sec,
            "duration_sec": self.duration_sec,
            "enable_expr": self.enable_expr,
            "reframe_mode": self.reframe_mode,
        }


def validate_and_plan_cutaways(
    cutaways: tuple[SourceClip, ...] | list[SourceClip],
    primary_duration_sec: float,
    config: RemixConfig,
) -> tuple[list[CutawayPlanItem], list[str]]:
    """Validate cutaway duration and non-overlap invariants and return sorted plan."""
    overlap_eps = float(config.broll["overlap_epsilon_sec"])
    min_dur = float(config.broll["min_cutaway_duration_sec"])
    max_dur = float(config.broll["max_cutaway_duration_sec"])
    min_gap = float(config.broll["min_gap_sec"])
    precision = int(config.math["decimal_precision"])
    time_eps = float(config.math["time_epsilon"])

    errors: list[str] = []
    ordered = sorted(cutaways, key=lambda clip: (clip.target_start_sec, clip.clip_id))
    plan: list[CutawayPlanItem] = []

    prev_end: float | None = None
    prev_id = ""
    for clip in ordered:
        dur = clip.duration_sec
        start = clip.target_start_sec
        end = start + dur

        if start < -time_eps:
            errors.append(f"Cutaway {clip.clip_id} starts before timeline zero ({start}).")
        if dur < min_dur - time_eps:
            errors.append(
                f"Cutaway {clip.clip_id} duration {round(dur, precision)} below minimum {min_dur}."
            )
        if dur > max_dur + time_eps:
            errors.append(
                f"Cutaway {clip.clip_id} duration {round(dur, precision)} exceeds maximum {max_dur}."
            )
        if end > primary_duration_sec + time_eps:
            errors.append(
                f"Cutaway {clip.clip_id} ends at {round(end, precision)} past primary duration "
                f"{round(primary_duration_sec, precision)}."
            )
        if prev_end is not None:
            if start < prev_end - overlap_eps:
                errors.append(
                    f"Cutaway {clip.clip_id} ({round(start, precision)}) overlaps {prev_id} "
                    f"(ends {round(prev_end, precision)})."
                )
            elif min_gap > 0.0 and (start - prev_end) < min_gap - time_eps:
                errors.append(
                    f"Cutaway {clip.clip_id} violates minimum gap {min_gap} after {prev_id}."
                )

        prev_end = end
        prev_id = clip.clip_id
        r_start = round(start, precision)
        r_end = round(end, precision)
        plan.append(
            CutawayPlanItem(
                clip_id=clip.clip_id,
                path=clip.path,
                rights_id=clip.rights_id,
                source_in_sec=round(clip.in_sec, precision),
                source_out_sec=round(clip.out_sec, precision),
                target_start_sec=r_start,
                target_end_sec=r_end,
                duration_sec=round(dur, precision),
                enable_expr=f"between(t,{r_start},{r_end})",
                reframe_mode=clip.reframe_mode,
            )
        )

    return plan, errors


def require_valid_cutaways(
    cutaways: tuple[SourceClip, ...] | list[SourceClip],
    primary_duration_sec: float,
    config: RemixConfig,
) -> list[CutawayPlanItem]:
    """Fail-closed wrapper returning validated cutaway plan or raising BrollSpliceError."""
    plan, errors = validate_and_plan_cutaways(cutaways, primary_duration_sec, config)
    if errors:
        raise BrollSpliceError("; ".join(errors))
    return plan
