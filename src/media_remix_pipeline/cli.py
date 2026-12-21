"""CLI exposing plan, rights-check, beats, render, qc, and doctor subcommands."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any

from .beat_sync import BeatSyncError, analyze_beats, snap_cut_times
from .broll_splice import validate_and_plan_cutaways
from .captions import generate_char_timed_segments, validate_caption_segments
from .composer import ComposeError, render_remix
from .credits_builder import write_credits_bundle
from .doctor import run_doctor
from .grid_runtime import GridConfigError, load_config
from .manifest import ManifestError, build_timeline_plan, load_manifest, validate_manifest
from .otio_export import export_otio_and_edl
from .qc_gate import QCGateError, run_qc
from .rights_gate import RightsGateError, evaluate_rights


def _emit_json(payload: dict[str, Any], output_path: str | None) -> None:
    text = json.dumps(payload, indent=None, sort_keys=False)
    if output_path:
        dest = Path(output_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(text + "\n", encoding="utf-8")
    print(text)


def _cmd_plan(args: argparse.Namespace) -> int:
    manifest = load_manifest(args.manifest)
    config = load_config(args.config_dir, cell_id=manifest.grid_cell_id)
    profile = config.get_profile(args.profile or manifest.profile_id or None)
    errors = validate_manifest(manifest, config, profile_override=args.profile)
    timeline = build_timeline_plan(manifest, config, profile_override=args.profile)
    cutaways, broll_errors = validate_and_plan_cutaways(
        manifest.cutaways, float(timeline["total_duration_sec"]), config
    )
    captions = manifest.captions
    if not captions and manifest.caption_fallback_text.strip():
        captions = generate_char_timed_segments(
            manifest.caption_fallback_text,
            0.0,
            float(timeline["total_duration_sec"]),
            config,
        )
    cap_errors = (
        validate_caption_segments(
            captions, profile, config, timeline_duration_sec=float(timeline["total_duration_sec"])
        )
        if captions
        else []
    )
    rights = evaluate_rights(manifest, config)

    beat_info: dict[str, Any] | None = None
    if args.beat_snap and manifest.clips and Path(manifest.clips[0].path).is_file():
        source_audio = manifest.audio_bed.path if manifest.audio_bed else manifest.clips[0].path
        analysis = analyze_beats(source_audio, config)
        snap = snap_cut_times(
            timeline["interior_cut_points_sec"],
            analysis.onset_times_sec,
            float(timeline["total_duration_sec"]),
            config,
        )
        beat_info = {"analysis": analysis.to_dict(), "snap": snap.to_dict()}

    all_errors = errors + broll_errors + cap_errors
    payload = {
        "valid": len(all_errors) == 0 and rights.passed,
        "validation_errors": all_errors,
        "timeline": timeline,
        "cutaways": [item.to_dict() for item in cutaways],
        "caption_count": len(captions),
        "rights_report": rights.to_dict(),
        "beat_sync": beat_info,
        "approval_required_before_post": True,
    }
    _emit_json(payload, args.output)
    return 0 if payload["valid"] else 1


def _cmd_rights_check(args: argparse.Namespace) -> int:
    manifest = load_manifest(args.manifest)
    config = load_config(args.config_dir, cell_id=manifest.grid_cell_id)
    report = evaluate_rights(manifest, config, as_of_iso=args.as_of)
    payload = report.to_dict()
    _emit_json(payload, args.output)
    return 0 if report.passed else 1


def _cmd_beats(args: argparse.Namespace) -> int:
    config = load_config(args.config_dir)
    analysis = analyze_beats(args.input, config)
    payload: dict[str, Any] = analysis.to_dict()
    if args.cuts:
        raw_cuts = [float(part.strip()) for part in args.cuts.split(",") if part.strip()]
        snap = snap_cut_times(raw_cuts, analysis.onset_times_sec, analysis.duration_sec, config)
        payload["snap"] = snap.to_dict()
    _emit_json(payload, args.output)
    return 0


def _cmd_render(args: argparse.Namespace) -> int:
    manifest = load_manifest(args.manifest)
    config = load_config(args.config_dir, cell_id=manifest.grid_cell_id)
    target_output = args.output or manifest.output_path
    if not target_output:
        raise ComposeError("No output path specified via --output or manifest.output_path.")

    render_result = render_remix(
        manifest=manifest,
        output_path=target_output,
        config=config,
        profile_override=args.profile,
        dry_run=bool(args.dry_run),
        sidecar_dir=args.sidecar_dir,
    )
    rights_report = render_result.pop("rights_report_obj", None)

    if not args.dry_run and not args.skip_qc:
        out_path = Path(target_output).resolve()
        sidecar_base = Path(args.sidecar_dir).resolve() if args.sidecar_dir else out_path.parent
        cs_path = sidecar_base / f"{out_path.stem}.contact_sheet.png"
        qc_report = run_qc(
            media_path=out_path,
            profile_id=render_result["profile_id"],
            config=config,
            contact_sheet_path=cs_path,
            expected_duration_sec=float(render_result["primary_duration_sec"]),
            require_audio=True,
        )
        render_result["qc_report"] = qc_report
        if rights_report is not None:
            credits_info = write_credits_bundle(
                manifest=manifest,
                rights_report=rights_report,
                output_media_path=out_path,
                config=config,
                profile_id=render_result["profile_id"],
                total_duration_sec=float(render_result["primary_duration_sec"]),
                qc_report=qc_report,
                beat_summary=render_result.get("beat_summary"),
                sidecar_dir=sidecar_base,
            )
            render_result["credits"] = credits_info
        render_result["approval_required_before_post"] = True
        _emit_json(render_result, args.receipt)
        return 0 if qc_report["passed"] else 1

    if not args.dry_run and rights_report is not None:
        out_path = Path(target_output).resolve()
        sidecar_base = Path(args.sidecar_dir).resolve() if args.sidecar_dir else out_path.parent
        credits_info = write_credits_bundle(
            manifest=manifest,
            rights_report=rights_report,
            output_media_path=out_path,
            config=config,
            profile_id=render_result["profile_id"],
            total_duration_sec=float(render_result["primary_duration_sec"]),
            qc_report=None,
            beat_summary=render_result.get("beat_summary"),
            sidecar_dir=sidecar_base,
        )
        render_result["credits"] = credits_info

    render_result["approval_required_before_post"] = True
    _emit_json(render_result, args.receipt)
    return 0


def _cmd_qc(args: argparse.Namespace) -> int:
    config = load_config(args.config_dir)
    report = run_qc(
        media_path=args.input,
        profile_id=args.profile,
        config=config,
        contact_sheet_path=args.contact_sheet,
        expected_duration_sec=args.expected_duration,
        require_audio=not bool(args.no_audio),
    )
    _emit_json(report, args.output)
    return 0 if report["passed"] else 1


def _cmd_doctor(args: argparse.Namespace) -> int:
    config = load_config(args.config_dir)
    report = run_doctor(config)
    _emit_json(report, args.output)
    return 0 if report["ok"] else 1


def _cmd_export_otio(args: argparse.Namespace) -> int:
    manifest = load_manifest(args.manifest)
    config = load_config(args.config_dir, cell_id=manifest.grid_cell_id)
    receipt = export_otio_and_edl(
        manifest=manifest,
        config=config,
        otio_output_path=args.output,
        edl_output_path=args.edl_out,
        profile_override=args.profile,
        otio_grid_path=args.otio_grid,
    )
    _emit_json(receipt, args.receipt)
    return 0


def build_parser() -> argparse.ArgumentParser:
    """Build argument parser for media-remix-pipeline CLI."""
    parser = argparse.ArgumentParser(
        prog="media-remix-pipeline",
        description="Rights-gated, grid-configured local FFmpeg media remix pipeline.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_plan = sub.add_parser("plan", help="Validate manifest and emit canonical timeline plan.")
    p_plan.add_argument("--manifest", required=True)
    p_plan.add_argument("--profile", default=None)
    p_plan.add_argument("--config-dir", default=None)
    p_plan.add_argument("--beat-snap", action="store_true")
    p_plan.add_argument("--output", default=None)
    p_plan.set_defaults(func=_cmd_plan)

    p_rights = sub.add_parser("rights-check", help="Run fail-closed rights and attribution gate.")
    p_rights.add_argument("--manifest", required=True)
    p_rights.add_argument("--as-of", default=None)
    p_rights.add_argument("--config-dir", default=None)
    p_rights.add_argument("--output", default=None)
    p_rights.set_defaults(func=_cmd_rights_check)

    p_beats = sub.add_parser("beats", help="Detect audio onsets via FFmpeg PCM decode and snap cuts.")
    p_beats.add_argument("--input", required=True)
    p_beats.add_argument("--cuts", default=None)
    p_beats.add_argument("--config-dir", default=None)
    p_beats.add_argument("--output", default=None)
    p_beats.set_defaults(func=_cmd_beats)

    p_render = sub.add_parser("render", help="Render manifest with FFmpeg (or --dry-run argv preview).")
    p_render.add_argument("--manifest", required=True)
    p_render.add_argument("--output", default=None)
    p_render.add_argument("--profile", default=None)
    p_render.add_argument("--config-dir", default=None)
    p_render.add_argument("--sidecar-dir", default=None)
    p_render.add_argument("--receipt", default=None)
    p_render.add_argument("--dry-run", action="store_true")
    p_render.add_argument("--skip-qc", action="store_true")
    p_render.set_defaults(func=_cmd_render)

    p_qc = sub.add_parser("qc", help="Run ffprobe, EBU R128 loudness check, and contact sheet QC.")
    p_qc.add_argument("--input", required=True)
    p_qc.add_argument("--profile", required=True)
    p_qc.add_argument("--contact-sheet", default=None)
    p_qc.add_argument("--expected-duration", type=float, default=None)
    p_qc.add_argument("--no-audio", action="store_true")
    p_qc.add_argument("--config-dir", default=None)
    p_qc.add_argument("--output", default=None)
    p_qc.set_defaults(func=_cmd_qc)

    p_doctor = sub.add_parser(
        "doctor",
        help="Check ffmpeg/ffprobe binaries, required encoders, and filters.",
    )
    p_doctor.add_argument("--config-dir", default=None)
    p_doctor.add_argument("--output", default=None)
    p_doctor.set_defaults(func=_cmd_doctor)

    p_otio = sub.add_parser(
        "export-otio",
        help="Export a rights-gated OpenTimelineIO (.otio) timeline and optional CMX 3600 EDL.",
    )
    p_otio.add_argument("--manifest", required=True)
    p_otio.add_argument("--output", required=True, help="Destination .otio JSON path")
    p_otio.add_argument("--edl-out", default=None, help="Optional destination .edl path")
    p_otio.add_argument("--profile", default=None)
    p_otio.add_argument("--config-dir", default=None)
    p_otio.add_argument("--otio-grid", default=None)
    p_otio.add_argument("--receipt", default=None)
    p_otio.set_defaults(func=_cmd_export_otio)

    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint returning 0 on pass and 1 on error or gate rejection."""
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except (
        BeatSyncError,
        GridConfigError,
        ManifestError,
        RightsGateError,
        ComposeError,
        QCGateError,
        ValueError,
    ) as exc:
        print(json.dumps({"error": type(exc).__name__, "message": str(exc)}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
