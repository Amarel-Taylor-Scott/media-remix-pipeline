"""Manifest dataclasses, loader, validator, and timeline planner."""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
from typing import Any

from .grid_runtime import RemixConfig

VALID_CLIP_ROLES = ("primary", "cutaway", "audio_bed")


class ManifestError(ValueError):
    """Raised when a remix manifest is malformed or violates schema constraints."""


@dataclass(frozen=True)
class SourceClip:
    """Single source media segment referenced by a remix manifest."""

    clip_id: str
    path: str
    role: str
    in_sec: float
    out_sec: float
    rights_id: str
    target_start_sec: float = 0.0
    track_index: int = 0
    attribution_title: str = ""
    creator: str = ""
    license_name: str = ""
    source_url: str = ""
    reframe_mode: str | None = None
    focus_x_ratio: float | None = None
    focus_y_ratio: float | None = None
    gain_db: float = 0.0
    has_audio: bool | None = None

    @property
    def duration_sec(self) -> float:
        return self.out_sec - self.in_sec


@dataclass(frozen=True)
class CaptionSegment:
    """Explicit timed caption cue positioned inside the profile caption band."""

    segment_id: str
    start_sec: float
    end_sec: float
    text: str
    speaker: str = ""


@dataclass(frozen=True)
class ChapterMarker:
    """Timeline chapter marker emitted to chapters sidecar file."""

    chapter_id: str
    start_sec: float
    title: str


@dataclass(frozen=True)
class RightsRecord:
    """Auditable rights and attribution record governing one or more clips."""

    rights_id: str
    license_type: str
    status: str
    commercial_use_allowed: bool
    derivatives_allowed: bool
    attribution_required: bool
    attribution_text: str
    creator: str
    source_url: str = ""
    license_url: str = ""
    territory_notes: str = ""
    drm_protected: bool = False
    expires_at: str = ""


@dataclass(frozen=True)
class RemixManifest:
    """Declarative specification for a deterministic local remix build."""

    manifest_id: str
    schema_version: str
    title: str
    profile_id: str
    commercial_intent: bool
    derivative_intent: bool
    output_path: str
    clips: tuple[SourceClip, ...]
    cutaways: tuple[SourceClip, ...]
    audio_bed: SourceClip | None
    captions: tuple[CaptionSegment, ...]
    chapters: tuple[ChapterMarker, ...]
    rights_records: dict[str, RightsRecord]
    grid_cell_id: str | None = None
    reframe_mode: str | None = None
    enable_beat_snap: bool = False
    burn_captions: bool = False
    normalize_loudness: bool = True
    caption_fallback_text: str = ""
    raw_flags: dict[str, Any] | None = None
    base_dir: Path | None = None

    def all_clips(self) -> tuple[SourceClip, ...]:
        """Return every clip governed by rights checking."""
        items: list[SourceClip] = list(self.clips) + list(self.cutaways)
        if self.audio_bed is not None:
            items.append(self.audio_bed)
        return tuple(items)

    def total_primary_duration_sec(self) -> float:
        """Return total duration across primary timeline clips."""
        return sum(clip.duration_sec for clip in self.clips)


def _resolve_clip_path(raw_path: str, base_dir: Path | None) -> str:
    candidate = Path(raw_path)
    if candidate.is_absolute() or base_dir is None:
        return str(candidate)
    return str((base_dir / candidate).resolve())


def _parse_clip(raw: dict[str, Any], default_role: str, base_dir: Path | None) -> SourceClip:
    role = str(raw.get("role", default_role))
    if role not in VALID_CLIP_ROLES:
        raise ManifestError(f"Invalid clip role {role!r} for clip {raw.get('clip_id')!r}.")
    focus_x = raw.get("focus_x_ratio")
    focus_y = raw.get("focus_y_ratio")
    has_audio_val = raw.get("has_audio")
    return SourceClip(
        clip_id=str(raw["clip_id"]),
        path=_resolve_clip_path(str(raw["path"]), base_dir),
        role=role,
        in_sec=float(raw.get("in_sec", 0.0)),
        out_sec=float(raw["out_sec"]),
        rights_id=str(raw.get("rights_id", "")),
        target_start_sec=float(raw.get("target_start_sec", 0.0)),
        track_index=int(raw.get("track_index", 0)),
        attribution_title=str(raw.get("attribution_title", "")),
        creator=str(raw.get("creator", "")),
        license_name=str(raw.get("license_name", "")),
        source_url=str(raw.get("source_url", "")),
        reframe_mode=str(raw["reframe_mode"]) if raw.get("reframe_mode") is not None else None,
        focus_x_ratio=float(focus_x) if focus_x is not None else None,
        focus_y_ratio=float(focus_y) if focus_y is not None else None,
        gain_db=float(raw.get("gain_db", 0.0)),
        has_audio=bool(has_audio_val) if has_audio_val is not None else None,
    )


def _parse_rights(raw_items: Any) -> dict[str, RightsRecord]:
    records: dict[str, RightsRecord] = {}
    items = raw_items.values() if isinstance(raw_items, dict) else raw_items
    for raw in items:
        rid = str(raw["rights_id"])
        if rid in records:
            raise ManifestError(f"Duplicate rights_id {rid!r}.")
        records[rid] = RightsRecord(
            rights_id=rid,
            license_type=str(raw.get("license_type", "")),
            status=str(raw.get("status", "unknown")).strip().lower(),
            commercial_use_allowed=bool(raw.get("commercial_use_allowed", False)),
            derivatives_allowed=bool(raw.get("derivatives_allowed", False)),
            attribution_required=bool(raw.get("attribution_required", True)),
            attribution_text=str(raw.get("attribution_text", "")),
            creator=str(raw.get("creator", "")),
            source_url=str(raw.get("source_url", "")),
            license_url=str(raw.get("license_url", "")),
            territory_notes=str(raw.get("territory_notes", "")),
            drm_protected=bool(raw.get("drm_protected", False)),
            expires_at=str(raw.get("expires_at", "")),
        )
    return records


def manifest_from_dict(raw: dict[str, Any], base_dir: Path | None = None) -> RemixManifest:
    """Parse a RemixManifest from a JSON-compatible dictionary."""
    if not isinstance(raw, dict):
        raise ManifestError("Manifest root must be a JSON object.")

    raw_clips = raw.get("clips", [])
    if not isinstance(raw_clips, list):
        raise ManifestError("Manifest 'clips' must be a list.")
    clips = tuple(_parse_clip(item, "primary", base_dir) for item in raw_clips)

    raw_cutaways = raw.get("cutaways", [])
    if not isinstance(raw_cutaways, list):
        raise ManifestError("Manifest 'cutaways' must be a list.")
    cutaways = tuple(_parse_clip(item, "cutaway", base_dir) for item in raw_cutaways)

    raw_bed = raw.get("audio_bed")
    audio_bed = _parse_clip(raw_bed, "audio_bed", base_dir) if isinstance(raw_bed, dict) else None

    captions = tuple(
        CaptionSegment(
            segment_id=str(item["segment_id"]),
            start_sec=float(item["start_sec"]),
            end_sec=float(item["end_sec"]),
            text=str(item["text"]),
            speaker=str(item.get("speaker", "")),
        )
        for item in raw.get("captions", [])
    )
    chapters = tuple(
        ChapterMarker(
            chapter_id=str(item["chapter_id"]),
            start_sec=float(item["start_sec"]),
            title=str(item["title"]),
        )
        for item in raw.get("chapters", [])
    )
    rights_records = _parse_rights(raw.get("rights_records", []))

    output_raw = str(raw.get("output_path", ""))
    resolved_output = _resolve_clip_path(output_raw, base_dir) if output_raw else ""

    return RemixManifest(
        manifest_id=str(raw["manifest_id"]),
        schema_version=str(raw.get("schema_version", "1.0")),
        title=str(raw.get("title", "")),
        profile_id=str(raw.get("profile_id", "")),
        commercial_intent=bool(raw.get("commercial_intent", False)),
        derivative_intent=bool(raw.get("derivative_intent", True)),
        output_path=resolved_output,
        clips=clips,
        cutaways=cutaways,
        audio_bed=audio_bed,
        captions=captions,
        chapters=chapters,
        rights_records=rights_records,
        grid_cell_id=str(raw["grid_cell_id"]) if raw.get("grid_cell_id") is not None else None,
        reframe_mode=str(raw["reframe_mode"]) if raw.get("reframe_mode") is not None else None,
        enable_beat_snap=bool(raw.get("enable_beat_snap", False)),
        burn_captions=bool(raw.get("burn_captions", False)),
        normalize_loudness=bool(raw.get("normalize_loudness", True)),
        caption_fallback_text=str(raw.get("caption_fallback_text", "")),
        raw_flags=dict(raw),
        base_dir=base_dir,
    )


def load_manifest(path: str | Path) -> RemixManifest:
    """Read and parse a RemixManifest JSON file from disk."""
    manifest_path = Path(path).resolve()
    if not manifest_path.is_file():
        raise ManifestError(f"Manifest file not found: {manifest_path}")
    raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    return manifest_from_dict(raw, base_dir=manifest_path.parent)


def validate_manifest(
    manifest: RemixManifest,
    config: RemixConfig,
    profile_override: str | None = None,
    require_files_exist: bool = False,
) -> list[str]:
    """Validate manifest structure, clip spans, profile, and chapter ordering."""
    errors: list[str] = []
    min_dur = float(config.math["min_positive_duration_sec"])
    eps = float(config.math["time_epsilon"])

    if not manifest.manifest_id.strip():
        errors.append("manifest_id must be non-empty.")
    if len(manifest.clips) == 0:
        errors.append("Manifest must include at least one primary clip.")

    chosen_profile_id = profile_override if profile_override else manifest.profile_id
    try:
        profile = config.get_profile(chosen_profile_id or None)
    except ValueError as exc:
        errors.append(str(exc))
        profile = None

    seen_ids: set[str] = set()
    for clip in manifest.all_clips():
        if not clip.clip_id.strip():
            errors.append("Every clip must have a non-empty clip_id.")
        elif clip.clip_id in seen_ids:
            errors.append(f"Duplicate clip_id {clip.clip_id!r}.")
        else:
            seen_ids.add(clip.clip_id)

        if clip.in_sec < 0.0:
            errors.append(f"Clip {clip.clip_id} has negative in_sec.")
        if clip.duration_sec < min_dur - eps:
            errors.append(f"Clip {clip.clip_id} duration {clip.duration_sec} below minimum {min_dur}.")
        if require_files_exist and not Path(clip.path).is_file():
            errors.append(f"Clip {clip.clip_id} media file missing: {clip.path}")
        if clip.focus_x_ratio is not None and not (0.0 <= clip.focus_x_ratio <= 1.0):
            errors.append(f"Clip {clip.clip_id} focus_x_ratio out of [0.0, 1.0].")
        if clip.focus_y_ratio is not None and not (0.0 <= clip.focus_y_ratio <= 1.0):
            errors.append(f"Clip {clip.clip_id} focus_y_ratio out of [0.0, 1.0].")
        if profile is not None and clip.reframe_mode is not None:
            if clip.reframe_mode not in profile.allowed_reframe_modes:
                errors.append(
                    f"Clip {clip.clip_id} reframe_mode {clip.reframe_mode!r} not allowed by {profile.profile_id}."
                )

    if profile is not None and manifest.reframe_mode is not None:
        if manifest.reframe_mode not in profile.allowed_reframe_modes:
            errors.append(
                f"Manifest reframe_mode {manifest.reframe_mode!r} not allowed by {profile.profile_id}."
            )

    prev_chapter_start = -1.0
    total_dur = manifest.total_primary_duration_sec()
    for chapter in manifest.chapters:
        if not chapter.title.strip():
            errors.append(f"Chapter {chapter.chapter_id} title must be non-empty.")
        if chapter.start_sec < 0.0 or chapter.start_sec > total_dur + eps:
            errors.append(f"Chapter {chapter.chapter_id} start_sec {chapter.start_sec} out of range.")
        if chapter.start_sec < prev_chapter_start - eps:
            errors.append(f"Chapter {chapter.chapter_id} is out of chronological order.")
        prev_chapter_start = chapter.start_sec

    return errors


def build_timeline_plan(
    manifest: RemixManifest,
    config: RemixConfig,
    profile_override: str | None = None,
) -> dict[str, Any]:
    """Build a canonical timeline plan linking primary segments, cuts, and profile."""
    profile = config.get_profile(profile_override or manifest.profile_id or None)
    precision = int(config.math["decimal_precision"])
    cursor = 0.0
    primary_segments: list[dict[str, Any]] = []
    cut_points: list[float] = []

    for clip in manifest.clips:
        start = round(cursor, precision)
        cursor += clip.duration_sec
        end = round(cursor, precision)
        mode = clip.reframe_mode or manifest.reframe_mode or profile.default_reframe_mode
        primary_segments.append(
            {
                "clip_id": clip.clip_id,
                "path": clip.path,
                "rights_id": clip.rights_id,
                "source_in_sec": round(clip.in_sec, precision),
                "source_out_sec": round(clip.out_sec, precision),
                "timeline_start_sec": start,
                "timeline_end_sec": end,
                "duration_sec": round(clip.duration_sec, precision),
                "reframe_mode": mode,
            }
        )
        cut_points.append(end)

    interior_cuts = cut_points[:-1] if len(cut_points) > 1 else []

    return {
        "manifest_id": manifest.manifest_id,
        "title": manifest.title,
        "profile_id": profile.profile_id,
        "grid_cell_id": config.cell_id,
        "width": profile.width,
        "height": profile.height,
        "fps": profile.fps,
        "total_duration_sec": round(cursor, precision),
        "primary_segments": primary_segments,
        "interior_cut_points_sec": interior_cuts,
        "cutaway_count": len(manifest.cutaways),
        "has_audio_bed": manifest.audio_bed is not None,
        "caption_count": len(manifest.captions),
        "approval_required_before_post": True,
    }
