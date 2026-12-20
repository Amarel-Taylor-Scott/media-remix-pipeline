"""Attribution file, chapters sidecar, and SHA-256 build receipt generator."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from .grid_runtime import RemixConfig
from .manifest import ChapterMarker, RemixManifest
from .rights_gate import RightsReport


def sha256_file(path: str | Path, config: RemixConfig) -> str:
    """Compute lowercase SHA-256 hex digest of a file in configured chunks."""
    chunk_size = int(config.ffmpeg["hash_chunk_bytes"])
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        while True:
            chunk = handle.read(chunk_size)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _format_chapter_timestamp(seconds: float, include_hours: bool, config: RemixConfig) -> str:
    sec_per_min = int(config.math["seconds_per_minute"])
    sec_per_hr = int(config.math["seconds_per_hour"])
    digits = int(config.captions["srt_minute_digits"])
    total_sec = max(0, int(round(seconds)))
    hours = total_sec // sec_per_hr
    rem = total_sec % sec_per_hr
    minutes = rem // sec_per_min
    secs = rem % sec_per_min
    if include_hours:
        return f"{hours:0{digits}d}:{minutes:0{digits}d}:{secs:0{digits}d}"
    return f"{minutes:0{digits}d}:{secs:0{digits}d}"


def build_attribution_text(manifest: RemixManifest, rights_report: RightsReport) -> str:
    """Render deterministic plain-text attribution credits for all verified clips."""
    lines = [
        f"Attribution Credits: {manifest.title or manifest.manifest_id}",
        f"Manifest ID: {manifest.manifest_id}",
        f"Rights Gate Passed: {rights_report.passed}",
        "",
    ]
    sorted_clips = sorted(manifest.all_clips(), key=lambda clip: clip.clip_id)
    for clip in sorted_clips:
        record = manifest.rights_records.get(clip.rights_id)
        if record is None:
            continue
        title = clip.attribution_title or clip.clip_id
        lines.append(f"- [{clip.role}] {title} ({clip.clip_id})")
        lines.append(f"  Creator: {record.creator or clip.creator}")
        lines.append(f"  License: {record.license_type}")
        if record.attribution_text:
            lines.append(f"  Credit: {record.attribution_text}")
        if record.source_url or clip.source_url:
            lines.append(f"  Source: {record.source_url or clip.source_url}")
        if record.license_url:
            lines.append(f"  License URL: {record.license_url}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def build_chapters_text(
    chapters: tuple[ChapterMarker, ...] | list[ChapterMarker],
    total_duration_sec: float,
    config: RemixConfig,
    default_intro_title: str = "Start",
) -> str:
    """Render deterministic chapter timestamp lines starting at 00:00."""
    sec_per_hr = float(config.math["seconds_per_hour"])
    include_hours = total_duration_sec >= sec_per_hr
    ordered = sorted(chapters, key=lambda item: item.start_sec)
    if not ordered or ordered[0].start_sec > float(config.math["time_epsilon"]):
        ordered = [ChapterMarker(chapter_id="ch_start", start_sec=0.0, title=default_intro_title)] + ordered
    lines: list[str] = []
    for item in ordered:
        stamp = _format_chapter_timestamp(item.start_sec, include_hours, config)
        lines.append(f"{stamp} {item.title}")
    return "\n".join(lines) + "\n"


def write_credits_bundle(
    manifest: RemixManifest,
    rights_report: RightsReport,
    output_media_path: str | Path,
    config: RemixConfig,
    profile_id: str,
    total_duration_sec: float,
    qc_report: dict[str, Any] | None = None,
    beat_summary: dict[str, Any] | None = None,
    sidecar_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Write ATTRIBUTION.txt, <stem>.chapters.txt, and <stem>.receipt.json."""
    media_path = Path(output_media_path).resolve()
    target_dir = Path(sidecar_dir).resolve() if sidecar_dir else media_path.parent
    target_dir.mkdir(parents=True, exist_ok=True)
    stem = media_path.stem

    attribution_path = target_dir / "ATTRIBUTION.txt"
    chapters_path = target_dir / f"{stem}.chapters.txt"
    receipt_path = target_dir / f"{stem}.receipt.json"

    attribution_path.write_text(build_attribution_text(manifest, rights_report), encoding="utf-8")
    chapters_path.write_text(
        build_chapters_text(manifest.chapters, total_duration_sec, config),
        encoding="utf-8",
    )

    media_sha = sha256_file(media_path, config) if media_path.is_file() else ""
    contact_sheet_sha = ""
    if qc_report and qc_report.get("contact_sheet_path"):
        cs_path = Path(str(qc_report["contact_sheet_path"]))
        if cs_path.is_file():
            contact_sheet_sha = sha256_file(cs_path, config)

    receipt: dict[str, Any] = {
        "generated_by": "media-remix-pipeline",
        "manifest_id": manifest.manifest_id,
        "profile_id": profile_id,
        "grid_cell_id": config.cell_id,
        "output_media_path": str(media_path),
        "output_media_sha256": media_sha,
        "attribution_path": str(attribution_path),
        "chapters_path": str(chapters_path),
        "contact_sheet_sha256": contact_sheet_sha,
        "rights_report": rights_report.to_dict(),
        "beat_summary": beat_summary,
        "qc_report": qc_report,
        "approval_required_before_post": True,
    }
    indent_spaces = int(config.math["even_divisor"])
    receipt_path.write_text(
        json.dumps(receipt, indent=indent_spaces, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return {
        "attribution_path": str(attribution_path),
        "chapters_path": str(chapters_path),
        "receipt_path": str(receipt_path),
        "output_media_sha256": media_sha,
        "approval_required_before_post": True,
    }
