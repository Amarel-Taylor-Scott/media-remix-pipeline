"""Pure-stdlib OpenTimelineIO (.otio Timeline.1) exporter and CMX 3600 EDL builder/validator."""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
import re
from typing import Any, Mapping

from .grid_runtime import RemixConfig
from .manifest import RemixManifest
from .rights_gate import RightsGateError, evaluate_rights

_REEL_SAFE_RE = re.compile(r"[^A-Za-z0-9]+")
_TC_RE = re.compile(r"^(\d+):(\d+):(\d+):(\d+)$")
_EVENT_NUM_RE = re.compile(r"^\d+$")


def default_otio_grid_path() -> Path:
    """Resolve config/otio_export_grid.json from installed package or repository root."""
    pkg_candidate = Path(__file__).resolve().parent / "config" / "otio_export_grid.json"
    if pkg_candidate.is_file():
        return pkg_candidate
    return Path(__file__).resolve().parent.parent.parent / "config" / "otio_export_grid.json"


def load_otio_export_config(grid_path: str | Path | None = None) -> dict[str, Any]:
    """Load export_constants from otio_export_grid.json."""
    target = Path(grid_path).resolve() if grid_path else default_otio_grid_path()
    raw = json.loads(target.read_text(encoding="utf-8"))
    consts = raw.get("export_constants")
    if not isinstance(consts, dict):
        raise ValueError("Missing export_constants in otio_export_grid.json")
    return dict(consts)


def seconds_to_rational_time(
    seconds: float,
    rate: float,
    otio_cfg: Mapping[str, Any],
) -> dict[str, Any]:
    """Convert seconds at frame rate into an OpenTimelineIO RationalTime.1 object."""
    decimals = int(otio_cfg["round_decimals"])
    return {
        "OTIO_SCHEMA": str(otio_cfg["otio_rational_time_schema"]),
        "rate": float(rate),
        "value": round(float(seconds) * float(rate), decimals),
    }


def _time_range(
    start_sec: float,
    duration_sec: float,
    rate: float,
    otio_cfg: Mapping[str, Any],
) -> dict[str, Any]:
    return {
        "OTIO_SCHEMA": str(otio_cfg["otio_time_range_schema"]),
        "start_time": seconds_to_rational_time(start_sec, rate, otio_cfg),
        "duration": seconds_to_rational_time(duration_sec, rate, otio_cfg),
    }


def seconds_to_smpte_tc(
    seconds: float,
    fps: float,
    otio_cfg: Mapping[str, Any],
) -> str:
    """Format non-negative seconds into non-drop-frame SMPTE HH:MM:SS:FF timecode."""
    if seconds < 0.0:
        raise ValueError("seconds must be non-negative")
    int_fps = max(1, int(round(fps)))
    total_frames = int(round(float(seconds) * float(int_fps)))
    sec_per_min = int(otio_cfg["seconds_per_minute"])
    min_per_hr = int(otio_cfg["minutes_per_hour"])
    digits = int(otio_cfg["tc_digits"])

    frames = total_frames % int_fps
    total_sec = total_frames // int_fps
    secs = total_sec % sec_per_min
    total_min = total_sec // sec_per_min
    mins = total_min % min_per_hr
    hours = total_min // min_per_hr
    return (
        f"{hours:0{digits}d}:{mins:0{digits}d}:"
        f"{secs:0{digits}d}:{frames:0{digits}d}"
    )


def smpte_tc_to_frames(
    tc: str,
    fps: float,
    otio_cfg: Mapping[str, Any],
) -> int:
    """Parse HH:MM:SS:FF SMPTE timecode into an integer frame index."""
    match = _TC_RE.fullmatch(tc.strip())
    if not match:
        raise ValueError(f"Invalid SMPTE timecode format: {tc!r}")
    int_fps = max(1, int(round(fps)))
    sec_per_min = int(otio_cfg["seconds_per_minute"])
    sec_per_hr = int(otio_cfg["seconds_per_hour"])
    min_per_hr = int(otio_cfg["minutes_per_hour"])

    h_str, m_str, s_str, f_str = match.groups()
    hours = int(h_str)
    mins = int(m_str)
    secs = int(s_str)
    frames = int(f_str)
    if mins >= min_per_hr or secs >= sec_per_min or frames >= int_fps:
        raise ValueError(f"SMPTE timecode component out of range for {int_fps} fps: {tc!r}")
    total_sec = (hours * sec_per_hr) + (mins * sec_per_min) + secs
    return (total_sec * int_fps) + frames


def build_otio_timeline(
    manifest: RemixManifest,
    config: RemixConfig,
    *,
    profile_override: str | None = None,
    otio_grid_path: str | Path | None = None,
) -> dict[str, Any]:
    """Build a pure-stdlib OpenTimelineIO Timeline.1 JSON document from a RemixManifest."""
    otio_cfg = load_otio_export_config(otio_grid_path)
    profile = config.get_profile(profile_override or manifest.profile_id or None)
    fps = float(getattr(profile, "fps", otio_cfg["default_fps"]))

    v1_children: list[dict[str, Any]] = []
    for clip in manifest.clips:
        v1_children.append(
            {
                "OTIO_SCHEMA": str(otio_cfg["otio_clip_schema"]),
                "name": clip.clip_id,
                "source_range": _time_range(clip.in_sec, clip.duration_sec, fps, otio_cfg),
                "media_reference": {
                    "OTIO_SCHEMA": str(otio_cfg["otio_external_ref_schema"]),
                    "target_url": clip.path,
                    "metadata": {
                        "rights_id": clip.rights_id,
                        "role": clip.role,
                        "creator": clip.creator,
                        "license_name": clip.license_name,
                    },
                },
                "markers": [],
                "metadata": {"gain_db": float(clip.gain_db)},
            }
        )

    v1_markers: list[dict[str, Any]] = []
    for ch in manifest.chapters:
        v1_markers.append(
            {
                "OTIO_SCHEMA": str(otio_cfg["otio_marker_schema"]),
                "name": ch.title,
                "color": str(otio_cfg["marker_color_chapter"]),
                "marked_range": _time_range(ch.start_sec, 0.0, fps, otio_cfg),
                "metadata": {"chapter_id": ch.chapter_id},
            }
        )
    for cap in manifest.captions:
        v1_markers.append(
            {
                "OTIO_SCHEMA": str(otio_cfg["otio_marker_schema"]),
                "name": cap.segment_id,
                "color": str(otio_cfg["marker_color_caption"]),
                "marked_range": _time_range(
                    cap.start_sec,
                    max(0.0, cap.end_sec - cap.start_sec),
                    fps,
                    otio_cfg,
                ),
                "metadata": {"text": cap.text, "speaker": cap.speaker},
            }
        )

    tracks: list[dict[str, Any]] = [
        {
            "OTIO_SCHEMA": str(otio_cfg["otio_track_schema"]),
            "name": "V1_Primary",
            "kind": "Video",
            "children": v1_children,
            "markers": v1_markers,
            "metadata": {},
        }
    ]

    if manifest.cutaways:
        v2_children: list[dict[str, Any]] = []
        cursor_sec = 0.0
        for cut in sorted(manifest.cutaways, key=lambda c: c.target_start_sec):
            gap_dur = cut.target_start_sec - cursor_sec
            if gap_dur > 0.0:
                v2_children.append(
                    {
                        "OTIO_SCHEMA": str(otio_cfg["otio_gap_schema"]),
                        "name": "Gap",
                        "source_range": _time_range(0.0, gap_dur, fps, otio_cfg),
                        "metadata": {},
                    }
                )
                cursor_sec += gap_dur
            v2_children.append(
                {
                    "OTIO_SCHEMA": str(otio_cfg["otio_clip_schema"]),
                    "name": cut.clip_id,
                    "source_range": _time_range(cut.in_sec, cut.duration_sec, fps, otio_cfg),
                    "media_reference": {
                        "OTIO_SCHEMA": str(otio_cfg["otio_external_ref_schema"]),
                        "target_url": cut.path,
                        "metadata": {"rights_id": cut.rights_id, "role": cut.role},
                    },
                    "markers": [],
                    "metadata": {},
                }
            )
            cursor_sec += cut.duration_sec
        tracks.append(
            {
                "OTIO_SCHEMA": str(otio_cfg["otio_track_schema"]),
                "name": "V2_Cutaways",
                "kind": "Video",
                "children": v2_children,
                "markers": [],
                "metadata": {},
            }
        )

    if manifest.audio_bed is not None:
        bed = manifest.audio_bed
        tracks.append(
            {
                "OTIO_SCHEMA": str(otio_cfg["otio_track_schema"]),
                "name": "A1_Bed",
                "kind": "Audio",
                "children": [
                    {
                        "OTIO_SCHEMA": str(otio_cfg["otio_clip_schema"]),
                        "name": bed.clip_id,
                        "source_range": _time_range(bed.in_sec, bed.duration_sec, fps, otio_cfg),
                        "media_reference": {
                            "OTIO_SCHEMA": str(otio_cfg["otio_external_ref_schema"]),
                            "target_url": bed.path,
                            "metadata": {"rights_id": bed.rights_id, "role": bed.role},
                        },
                        "markers": [],
                        "metadata": {"gain_db": float(bed.gain_db)},
                    }
                ],
                "markers": [],
                "metadata": {},
            }
        )

    timeline: dict[str, Any] = {
        "OTIO_SCHEMA": str(otio_cfg["otio_timeline_schema"]),
        "name": manifest.title,
        "global_start_time": seconds_to_rational_time(0.0, fps, otio_cfg),
        "tracks": {
            "OTIO_SCHEMA": str(otio_cfg["otio_stack_schema"]),
            "name": "tracks",
            "children": tracks,
            "metadata": {},
        },
        "metadata": {
            "schema_id": "universal.otio_timeline_export.v1",
            "manifest_id": manifest.manifest_id,
            "profile_id": str(getattr(profile, "profile_id", manifest.profile_id)),
            "fps": fps,
            "draft_only": True,
            "approval_required_before_post": True,
        },
    }
    hash_chars = int(otio_cfg["hash_prefix_chars"])
    canonical = json.dumps(timeline, sort_keys=True, separators=(",", ":")).encode("utf-8")
    timeline["metadata"]["timeline_hash"] = hashlib.sha256(canonical).hexdigest()[:hash_chars]
    return timeline


def validate_otio_timeline(
    doc: Mapping[str, Any],
    *,
    otio_grid_path: str | Path | None = None,
) -> dict[str, Any]:
    """Validate OpenTimelineIO Timeline.1 schema, tracks, clips, references, and rational times."""
    otio_cfg = load_otio_export_config(otio_grid_path)
    errors: list[str] = []

    if doc.get("OTIO_SCHEMA") != otio_cfg["otio_timeline_schema"]:
        errors.append("invalid_otio_timeline_schema")

    tracks_stack = doc.get("tracks")
    if not isinstance(tracks_stack, Mapping) or tracks_stack.get("OTIO_SCHEMA") != otio_cfg["otio_stack_schema"]:
        errors.append("invalid_otio_tracks_stack")
        track_list: list[Any] = []
    else:
        track_list = list(tracks_stack.get("children") or [])

    if not track_list:
        errors.append("empty_tracks_stack")

    clip_count = 0
    for t_idx, track in enumerate(track_list):
        if track.get("OTIO_SCHEMA") != otio_cfg["otio_track_schema"]:
            errors.append(f"invalid_track_schema:{t_idx}")
            continue
        if track.get("kind") not in ("Video", "Audio"):
            errors.append(f"invalid_track_kind:{t_idx}")
        for c_idx, child in enumerate(track.get("children") or []):
            schema = child.get("OTIO_SCHEMA")
            sr = child.get("source_range") or {}
            st = sr.get("start_time") or {}
            du = sr.get("duration") or {}
            rate = float(du.get("rate", 0.0))
            dur_val = float(du.get("value", 0.0))
            start_val = float(st.get("value", -1.0))
            if rate <= 0.0 or dur_val <= 0.0 or start_val < 0.0:
                errors.append(f"invalid_source_range:{t_idx}:{c_idx}")
            if schema == otio_cfg["otio_clip_schema"]:
                clip_count += 1
                ref = child.get("media_reference") or {}
                if ref.get("OTIO_SCHEMA") != otio_cfg["otio_external_ref_schema"]:
                    errors.append(f"invalid_media_ref_schema:{t_idx}:{c_idx}")
                if not str(ref.get("target_url", "")).strip():
                    errors.append(f"missing_target_url:{t_idx}:{c_idx}")
            elif schema != otio_cfg["otio_gap_schema"]:
                errors.append(f"unknown_track_child_schema:{t_idx}:{c_idx}")

    return {
        "valid": not errors,
        "errors": errors,
        "track_count": len(track_list),
        "clip_count": clip_count,
    }


def _reel_name(clip_id: str, max_chars: int) -> str:
    cleaned = _REEL_SAFE_RE.sub("", clip_id).upper()
    if not cleaned:
        return "AX"
    return cleaned[:max_chars]


def build_cmx3600_edl(
    manifest: RemixManifest,
    config: RemixConfig,
    *,
    profile_override: str | None = None,
    otio_grid_path: str | Path | None = None,
) -> str:
    """Build a deterministic non-drop-frame CMX 3600 EDL for primary clips."""
    otio_cfg = load_otio_export_config(otio_grid_path)
    profile = config.get_profile(profile_override or manifest.profile_id or None)
    fps = float(getattr(profile, "fps", otio_cfg["default_fps"]))
    title_max = int(otio_cfg["edl_title_max_chars"])
    event_digits = int(otio_cfg["edl_event_digits"])
    reel_max = int(otio_cfg["reel_max_chars"])

    safe_title = " ".join(manifest.title.split())[:title_max] or "UNTITLED"
    lines: list[str] = [
        f"TITLE: {safe_title}",
        "FCM: NON-DROP FRAME",
        "",
    ]

    rec_cursor_sec = 0.0
    event_num = 1
    for clip in manifest.clips:
        src_in = seconds_to_smpte_tc(clip.in_sec, fps, otio_cfg)
        src_out = seconds_to_smpte_tc(clip.out_sec, fps, otio_cfg)
        rec_in = seconds_to_smpte_tc(rec_cursor_sec, fps, otio_cfg)
        rec_out = seconds_to_smpte_tc(rec_cursor_sec + clip.duration_sec, fps, otio_cfg)
        reel = _reel_name(clip.clip_id, reel_max)
        lines.append(
            f"{event_num:0{event_digits}d}  {reel:<{reel_max}} V     C        "
            f"{src_in} {src_out} {rec_in} {rec_out}"
        )
        lines.append(f"* FROM CLIP NAME: {clip.clip_id}")
        lines.append(f"* SOURCE FILE: {clip.path}")
        lines.append("")
        rec_cursor_sec += clip.duration_sec
        event_num += 1

    return "\n".join(lines)


def validate_cmx3600_edl(
    edl_text: str,
    *,
    fps: float,
    otio_grid_path: str | Path | None = None,
) -> dict[str, Any]:
    """Parse and validate CMX 3600 EDL header, event sequence, SMPTE timecodes, and duration parity."""
    otio_cfg = load_otio_export_config(otio_grid_path)
    min_tokens = int(otio_cfg["edl_min_tokens"])
    idx_si = int(otio_cfg["edl_src_in_index"])
    idx_so = int(otio_cfg["edl_src_out_index"])
    idx_ri = int(otio_cfg["edl_rec_in_index"])
    idx_ro = int(otio_cfg["edl_rec_out_index"])
    frame_tol = int(otio_cfg["edl_frame_tolerance"])

    errors: list[str] = []
    has_title = False
    has_fcm = False
    prev_event = 0
    prev_rec_out = 0
    event_count = 0

    for line_no, raw_line in enumerate(edl_text.splitlines(), start=1):
        line = raw_line.strip()
        if not line or line.startswith("*"):
            continue
        if line.startswith("TITLE:"):
            has_title = True
            continue
        if line.startswith("FCM:"):
            has_fcm = True
            continue
        parts = line.split()
        if not _EVENT_NUM_RE.fullmatch(parts[0]):
            continue
        if len(parts) < min_tokens:
            errors.append(f"malformed_event_line:{line_no}")
            continue
        event_num = int(parts[0])
        if event_num <= prev_event:
            errors.append(f"non_monotonic_event_number:{line_no}")
        prev_event = event_num
        event_count += 1

        try:
            si = smpte_tc_to_frames(parts[idx_si], fps, otio_cfg)
            so = smpte_tc_to_frames(parts[idx_so], fps, otio_cfg)
            ri = smpte_tc_to_frames(parts[idx_ri], fps, otio_cfg)
            ro = smpte_tc_to_frames(parts[idx_ro], fps, otio_cfg)
        except ValueError as exc:
            errors.append(f"invalid_timecode:{line_no}:{exc}")
            continue

        if so <= si:
            errors.append(f"non_positive_source_duration:{line_no}")
        if ro <= ri:
            errors.append(f"non_positive_record_duration:{line_no}")
        if ri < prev_rec_out:
            errors.append(f"overlapping_record_timecode:{line_no}")
        if abs((so - si) - (ro - ri)) > frame_tol:
            errors.append(f"source_record_duration_mismatch:{line_no}")
        prev_rec_out = ro

    if not has_title:
        errors.append("missing_title_header")
    if not has_fcm:
        errors.append("missing_fcm_header")
    if event_count == 0:
        errors.append("no_edl_events")

    return {
        "valid": not errors,
        "errors": errors,
        "event_count": event_count,
        "total_record_frames": prev_rec_out,
    }


def export_otio_and_edl(
    manifest: RemixManifest,
    config: RemixConfig,
    *,
    otio_output_path: str | Path,
    edl_output_path: str | Path | None = None,
    profile_override: str | None = None,
    otio_grid_path: str | Path | None = None,
) -> dict[str, Any]:
    """Run fail-closed rights gate, build/validate OTIO + optional CMX 3600 EDL, and write outputs."""
    rights_report = evaluate_rights(manifest, config)
    if not rights_report.passed:
        raise RightsGateError(
            f"Rights gate rejected OTIO/EDL export: {rights_report.violations}"
        )

    otio_cfg = load_otio_export_config(otio_grid_path)
    indent = int(otio_cfg["json_indent_spaces"])
    profile = config.get_profile(profile_override or manifest.profile_id or None)
    fps = float(getattr(profile, "fps", otio_cfg["default_fps"]))

    otio_doc = build_otio_timeline(
        manifest,
        config,
        profile_override=profile_override,
        otio_grid_path=otio_grid_path,
    )
    otio_check = validate_otio_timeline(otio_doc, otio_grid_path=otio_grid_path)
    if not otio_check["valid"]:
        raise ValueError(f"OTIO validation failed: {otio_check['errors']}")

    otio_dest = Path(otio_output_path).resolve()
    otio_dest.parent.mkdir(parents=True, exist_ok=True)
    otio_raw = json.dumps(otio_doc, indent=indent if indent > 0 else None, sort_keys=True) + "\n"
    otio_dest.write_text(otio_raw, encoding="utf-8")

    receipt: dict[str, Any] = {
        "schema_id": "universal.otio_edl_export_receipt.v1",
        "manifest_id": manifest.manifest_id,
        "otio_output_path": str(otio_dest),
        "otio_sha256": hashlib.sha256(otio_raw.encode("utf-8")).hexdigest(),
        "timeline_hash": str(otio_doc["metadata"]["timeline_hash"]),
        "otio_validation": otio_check,
        "rights_passed": True,
        "approval_required_before_post": True,
    }

    if edl_output_path is not None:
        edl_text = build_cmx3600_edl(
            manifest,
            config,
            profile_override=profile_override,
            otio_grid_path=otio_grid_path,
        )
        edl_check = validate_cmx3600_edl(edl_text, fps=fps, otio_grid_path=otio_grid_path)
        if not edl_check["valid"]:
            raise ValueError(f"CMX 3600 EDL validation failed: {edl_check['errors']}")
        edl_dest = Path(edl_output_path).resolve()
        edl_dest.parent.mkdir(parents=True, exist_ok=True)
        edl_dest.write_text(edl_text, encoding="utf-8")
        receipt["edl_output_path"] = str(edl_dest)
        receipt["edl_sha256"] = hashlib.sha256(edl_text.encode("utf-8")).hexdigest()
        receipt["edl_validation"] = edl_check

    return receipt
