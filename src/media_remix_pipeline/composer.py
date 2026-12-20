"""Deterministic FFmpeg filtergraph builder, disk-space guard, and render runner."""

from __future__ import annotations

from dataclasses import dataclass
import json
import math
from pathlib import Path
import re
import shutil
import subprocess
from typing import Any

from .beat_sync import analyze_beats, snap_cut_times
from .broll_splice import CutawayPlanItem, require_valid_cutaways
from .captions import (
    CaptionError,
    generate_char_timed_segments,
    validate_caption_segments,
    write_caption_artifacts,
)
from .grid_runtime import DeliveryProfile, RemixConfig
from .manifest import CaptionSegment, RemixManifest, SourceClip, validate_manifest
from .reframe import build_reframe_filter
from .rights_gate import RightsReport, enforce_rights_gate


class ComposeError(RuntimeError):
    """Raised when FFmpeg planning or rendering fails."""


class InsufficientDiskSpaceError(ComposeError):
    """Raised when target directory free space is below the configured safety floor."""


@dataclass(frozen=True)
class DiskGuardResult:
    """Disk-space safety check report for a target output directory."""

    passed: bool
    probe_dir: str
    free_bytes: int
    required_bytes: int
    estimated_output_bytes: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "probe_dir": self.probe_dir,
            "free_bytes": self.free_bytes,
            "required_bytes": self.required_bytes,
            "estimated_output_bytes": self.estimated_output_bytes,
        }


def _nearest_existing_dir(target_path: Path) -> Path:
    current = target_path.resolve()
    if current.is_dir():
        return current
    for candidate in (current.parent, *current.parents):
        if candidate.exists():
            return candidate
    return Path.cwd()


def estimate_output_bytes(
    profile: DeliveryProfile,
    duration_sec: float,
    config: RemixConfig,
) -> int:
    """Estimate output file size in bytes from dimensions, fps, bitrate, and duration."""
    if duration_sec <= 0.0:
        return 0
    bppf = float(config.ffmpeg["estimated_video_bppf"])
    overhead = float(config.ffmpeg["video_estimate_overhead_ratio"])
    bits_per_byte = float(config.math["bits_per_byte"])
    kilobit_scale = float(config.math["kilobit_scale"])
    video_bits = profile.width * profile.height * profile.fps * bppf * duration_sec
    audio_bits = profile.audio_bitrate_kbps * kilobit_scale * duration_sec
    return int(math.ceil(((video_bits + audio_bits) / bits_per_byte) * overhead))


def check_disk_space(
    target_path: str | Path,
    config: RemixConfig,
    estimated_output_bytes: int = 0,
    enforce: bool = True,
) -> DiskGuardResult:
    """Check target filesystem free bytes against configured minimum floor and multiplier."""
    bytes_per_mib = int(config.math["bytes_per_mib"])
    min_free_mib = int(config.cell_values["disk_min_free_mib"])
    multiplier = float(config.ffmpeg["disk_safety_multiplier"])
    floor_bytes = min_free_mib * bytes_per_mib
    scaled_estimate = int(math.ceil(max(0, estimated_output_bytes) * multiplier))
    required_bytes = max(floor_bytes, scaled_estimate)

    probe_dir = _nearest_existing_dir(Path(target_path))
    usage = shutil.disk_usage(probe_dir)
    passed = usage.free >= required_bytes
    result = DiskGuardResult(
        passed=passed,
        probe_dir=str(probe_dir),
        free_bytes=int(usage.free),
        required_bytes=required_bytes,
        estimated_output_bytes=max(0, estimated_output_bytes),
    )
    if enforce and not passed:
        raise InsufficientDiskSpaceError(
            f"Refusing render into {probe_dir}: free_bytes={usage.free} < required_bytes={required_bytes}."
        )
    return result


def _escape_filter_path(path: str | Path) -> str:
    raw = str(Path(path).resolve())
    level1 = raw.replace("\\", "\\\\").replace("'", "\\'").replace(":", "\\:")
    return (
        level1.replace("\\", "\\\\")
        .replace("'", "\\'")
        .replace(":", "\\:")
        .replace(",", "\\,")
        .replace(";", "\\;")
        .replace("[", "\\[")
        .replace("]", "\\]")
    )


def _probe_has_audio(media_path: str | Path, config: RemixConfig) -> bool:
    target = Path(media_path)
    if not target.is_file():
        return False
    timeout = int(config.ffmpeg["ffprobe_timeout_sec"])
    argv = [
        "ffprobe",
        "-v",
        "quiet",
        "-select_streams",
        "a",
        "-show_entries",
        "stream=index",
        "-of",
        "json",
        str(target),
    ]
    proc = subprocess.run(argv, capture_output=True, timeout=timeout, check=False)
    if proc.returncode != 0:
        return False
    try:
        data = json.loads(proc.stdout.decode("utf-8"))
    except ValueError:
        return False
    streams = data.get("streams", [])
    return isinstance(streams, list) and len(streams) > 0


def _resolve_captions(
    manifest: RemixManifest,
    profile: DeliveryProfile,
    primary_duration_sec: float,
    config: RemixConfig,
) -> tuple[CaptionSegment, ...]:
    if manifest.captions:
        return manifest.captions
    if manifest.caption_fallback_text.strip():
        return generate_char_timed_segments(
            manifest.caption_fallback_text,
            0.0,
            primary_duration_sec,
            config,
        )
    return ()


def _format_loudnorm_filter(
    profile: DeliveryProfile,
    config: RemixConfig,
    measured: dict[str, str] | None = None,
) -> str:
    target_i = profile.loudness_target_lufs
    target_lra = profile.lra_target_lu
    target_tp = profile.true_peak_max_dbtp
    if measured is None:
        return f"loudnorm=I={target_i}:LRA={target_lra}:TP={target_tp}"
    lin = str(config.ffmpeg["loudnorm_linear_flag"])
    return (
        f"loudnorm=I={target_i}:LRA={target_lra}:TP={target_tp}"
        f":measured_I={measured['input_i']}"
        f":measured_LRA={measured['input_lra']}"
        f":measured_TP={measured['input_tp']}"
        f":measured_thresh={measured['input_thresh']}"
        f":offset={measured['target_offset']}"
        f":linear={lin}"
    )


def _extract_loudnorm_json(stderr_text: str) -> dict[str, str] | None:
    matches = re.findall(r"\{[^{}]*\"input_i\"[^{}]*\}", stderr_text, flags=re.DOTALL)
    if not matches:
        return None
    try:
        parsed = json.loads(matches[-1])
    except ValueError:
        return None
    required_keys = ("input_i", "input_lra", "input_tp", "input_thresh", "target_offset")
    result: dict[str, str] = {}
    for key in required_keys:
        raw_val = parsed.get(key)
        if raw_val is None:
            return None
        sval = str(raw_val).strip()
        if not sval or "inf" in sval.lower() or "nan" in sval.lower():
            return None
        result[key] = sval
    return result


def _build_graph_and_inputs(
    clips: tuple[SourceClip, ...],
    cutaway_plan: list[CutawayPlanItem],
    audio_bed: SourceClip | None,
    primary_duration_sec: float,
    profile: DeliveryProfile,
    manifest: RemixManifest,
    config: RemixConfig,
    ass_path: str | Path | None,
    clip_audio_flags: list[bool],
    measured_loudnorm: dict[str, str] | None = None,
    audio_only_measure: bool = False,
) -> tuple[list[str], str, str, str]:
    input_args: list[str] = []
    filter_parts: list[str] = []
    sr = int(config.audio["output_sample_rate_hz"])
    layout = str(config.audio["output_channel_layout"])
    sar = int(config.reframe["sar_value"])
    precision = int(config.math["time_precision"])
    two_inputs = int(config.math["even_divisor"])
    dropout_t = float(config.audio["dropout_transition_sec"])
    fade_default = float(config.math["audio_fade_default_sec"])
    seek_mode = str(config.cell_values["seek_mode"])
    if seek_mode not in ("accurate", "fast_keyframe"):
        raise ComposeError(f"Unsupported seek_mode {seek_mode!r}.")

    primary_v_labels: list[str] = []
    primary_a_labels: list[str] = []
    for idx, clip in enumerate(clips):
        in_sec = round(clip.in_sec, precision)
        out_sec = round(clip.out_sec, precision)
        dur = round(clip.duration_sec, precision)
        if seek_mode == "accurate":
            input_args.extend(["-i", clip.path])
            v_input_label = f"pv{idx}t"
            if not audio_only_measure:
                filter_parts.append(
                    f"[{idx}:v]trim=start={in_sec}:end={out_sec},setpts=PTS-STARTPTS,"
                    f"fps=fps={profile.fps}[{v_input_label}]"
                )
        else:
            input_args.extend(["-ss", str(in_sec), "-t", str(dur), "-i", clip.path])
            v_input_label = f"pv{idx}t"
            if not audio_only_measure:
                filter_parts.append(
                    f"[{idx}:v]fps=fps={profile.fps},setpts=PTS-STARTPTS[{v_input_label}]"
                )

        if not audio_only_measure:
            mode = clip.reframe_mode or manifest.reframe_mode or profile.default_reframe_mode
            rf_out = f"pv{idx}r"
            rf_res = build_reframe_filter(
                mode=mode,
                profile=profile,
                config=config,
                input_label=v_input_label,
                output_label=rf_out,
                focus_x_ratio=clip.focus_x_ratio,
                focus_y_ratio=clip.focus_y_ratio,
                stream_tag=f"p{idx}",
            )
            filter_parts.append(rf_res["filter"])
            v_final = f"pv{idx}f"
            filter_parts.append(
                f"[{rf_out}]setpts=PTS-STARTPTS,format={profile.pix_fmt},setsar={sar}[{v_final}]"
            )
            primary_v_labels.append(v_final)

        a_final = f"pa{idx}f"
        if clip_audio_flags[idx]:
            if seek_mode == "accurate":
                filter_parts.append(
                    f"[{idx}:a]atrim=start={in_sec}:end={out_sec},asetpts=PTS-STARTPTS,"
                    f"aresample={sr},aformat=sample_fmts=fltp:channel_layouts={layout},"
                    f"volume={clip.gain_db}dB[{a_final}]"
                )
            else:
                filter_parts.append(
                    f"[{idx}:a]atrim=0:{dur},asetpts=PTS-STARTPTS,"
                    f"aresample={sr},aformat=sample_fmts=fltp:channel_layouts={layout},"
                    f"volume={clip.gain_db}dB[{a_final}]"
                )
        else:
            filter_parts.append(
                f"anullsrc=channel_layout={layout}:sample_rate={sr},"
                f"atrim=0:{dur},asetpts=PTS-STARTPTS[{a_final}]"
            )
        primary_a_labels.append(a_final)

    input_cursor = len(clips)
    if len(clips) == 1:
        curr_v = primary_v_labels[0] if not audio_only_measure else ""
        curr_a = primary_a_labels[0]
    else:
        if audio_only_measure:
            a_concat_inputs = "".join(f"[{lbl}]" for lbl in primary_a_labels)
            filter_parts.append(f"{a_concat_inputs}concat=n={len(clips)}:v=0:a=1[a_cat]")
            curr_v = ""
            curr_a = "a_cat"
        else:
            interleaved = "".join(
                f"[{vl}][{al}]" for vl, al in zip(primary_v_labels, primary_a_labels)
            )
            filter_parts.append(f"{interleaved}concat=n={len(clips)}:v=1:a=1[v_cat][a_cat]")
            curr_v = "v_cat"
            curr_a = "a_cat"

    if not audio_only_measure:
        for cw_idx, cw in enumerate(cutaway_plan):
            if seek_mode == "accurate":
                input_args.extend(["-i", cw.path])
                cw_input_label = f"cw{cw_idx}in"
                filter_parts.append(
                    f"[{input_cursor}:v]trim=start={cw.source_in_sec}:end={cw.source_out_sec},"
                    f"setpts=PTS-STARTPTS,fps=fps={profile.fps}[{cw_input_label}]"
                )
            else:
                input_args.extend(
                    [
                        "-ss",
                        str(cw.source_in_sec),
                        "-t",
                        str(cw.duration_sec),
                        "-i",
                        cw.path,
                    ]
                )
                cw_input_label = f"cw{cw_idx}in"
                filter_parts.append(
                    f"[{input_cursor}:v]fps=fps={profile.fps},setpts=PTS-STARTPTS[{cw_input_label}]"
                )
            mode = cw.reframe_mode or manifest.reframe_mode or profile.default_reframe_mode
            cw_rf = f"cw{cw_idx}r"
            rf_res = build_reframe_filter(
                mode=mode,
                profile=profile,
                config=config,
                input_label=cw_input_label,
                output_label=cw_rf,
                stream_tag=f"c{cw_idx}",
            )
            filter_parts.append(rf_res["filter"])
            cw_timed = f"cw{cw_idx}t"
            ov_out = f"ov{cw_idx}"
            filter_parts.append(
                f"[{cw_rf}]setpts=PTS-STARTPTS+{cw.target_start_sec}/TB,"
                f"format={profile.pix_fmt}[{cw_timed}]"
            )
            filter_parts.append(
                f"[{curr_v}][{cw_timed}]overlay=0:0:enable='{cw.enable_expr}':eof_action=pass,"
                f"format={profile.pix_fmt}[{ov_out}]"
            )
            curr_v = ov_out
            input_cursor += 1

        if manifest.burn_captions and ass_path is not None:
            sub_filter = str(config.ffmpeg["subtitle_filter_name"])
            escaped = _escape_filter_path(ass_path)
            filter_parts.append(f"[{curr_v}]{sub_filter}=filename={escaped}[v_sub]")
            curr_v = "v_sub"

    if audio_bed is not None:
        bed_dur = round(primary_duration_sec, precision)
        bed_gain = (
            audio_bed.gain_db
            if audio_bed.gain_db != 0.0
            else float(config.audio["bed_default_gain_db"])
        )
        fade_sec = min(fade_default, bed_dur * float(config.math["half"]))
        fade_out_st = max(0.0, round(bed_dur - fade_sec, precision))
        bed_in = round(audio_bed.in_sec, precision)
        bed_end = round(audio_bed.in_sec + primary_duration_sec, precision)
        if audio_bed.duration_sec < primary_duration_sec:
            input_args.extend(["-stream_loop", "-1"])
        if seek_mode == "accurate":
            input_args.extend(["-i", audio_bed.path])
            filter_parts.append(
                f"[{input_cursor}:a]atrim=start={bed_in}:end={bed_end},asetpts=PTS-STARTPTS,"
                f"aresample={sr},aformat=sample_fmts=fltp:channel_layouts={layout},"
                f"volume={bed_gain}dB,"
                f"afade=t=in:st=0:d={fade_sec},afade=t=out:st={fade_out_st}:d={fade_sec}[bed_a]"
            )
        else:
            input_args.extend(
                [
                    "-ss",
                    str(bed_in),
                    "-t",
                    str(bed_dur),
                    "-i",
                    audio_bed.path,
                ]
            )
            filter_parts.append(
                f"[{input_cursor}:a]atrim=0:{bed_dur},asetpts=PTS-STARTPTS,"
                f"aresample={sr},aformat=sample_fmts=fltp:channel_layouts={layout},"
                f"volume={bed_gain}dB,"
                f"afade=t=in:st=0:d={fade_sec},afade=t=out:st={fade_out_st}:d={fade_sec}[bed_a]"
            )
        filter_parts.append(
            f"[{curr_a}][bed_a]amix=inputs={two_inputs}:duration=first:"
            f"dropout_transition={dropout_t}:normalize=0[a_mix]"
        )
        curr_a = "a_mix"
        input_cursor += 1

    if audio_only_measure:
        ln_expr = _format_loudnorm_filter(profile, config, measured=None)
        filter_parts.append(f"[{curr_a}]{ln_expr}:print_format=json[a_meas]")
        return input_args, ";".join(filter_parts), "", "a_meas"

    if manifest.normalize_loudness:
        ln_expr = _format_loudnorm_filter(profile, config, measured=measured_loudnorm)
        filter_parts.append(
            f"[{curr_a}]{ln_expr},aresample={sr},"
            f"aformat=sample_fmts=fltp:channel_layouts={layout}[a_out]"
        )
        curr_a = "a_out"

    return input_args, ";".join(filter_parts), curr_v, curr_a


def _run_loudnorm_measure_pass(
    clips: tuple[SourceClip, ...],
    audio_bed: SourceClip | None,
    primary_duration_sec: float,
    profile: DeliveryProfile,
    manifest: RemixManifest,
    config: RemixConfig,
    clip_audio_flags: list[bool],
) -> dict[str, str] | None:
    input_args, graph, _, a_label = _build_graph_and_inputs(
        clips=clips,
        cutaway_plan=[],
        audio_bed=audio_bed,
        primary_duration_sec=primary_duration_sec,
        profile=profile,
        manifest=manifest,
        config=config,
        ass_path=None,
        clip_audio_flags=clip_audio_flags,
        audio_only_measure=True,
    )
    timeout = int(config.cell_values["ffmpeg_timeout_sec"])
    argv = [
        "ffmpeg",
        "-nostats",
        "-hide_banner",
        *input_args,
        "-filter_complex",
        graph,
        "-map",
        f"[{a_label}]",
        "-f",
        "null",
        "-",
    ]
    proc = subprocess.run(argv, capture_output=True, timeout=timeout, check=False)
    if proc.returncode != 0:
        return None
    stderr_text = proc.stderr.decode("utf-8", errors="replace")
    return _extract_loudnorm_json(stderr_text)


def build_ffmpeg_plan(
    manifest: RemixManifest,
    output_path: str | Path,
    config: RemixConfig,
    profile_override: str | None = None,
    sidecar_dir: str | Path | None = None,
    measured_loudnorm: dict[str, str] | None = None,
    probe_inputs: bool = False,
    enforce_disk_guard: bool = False,
    extra_rights_flags: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Validate gates and build deterministic FFmpeg argv and filtergraph plan."""
    rights_report: RightsReport = enforce_rights_gate(
        manifest, config, extra_flags=extra_rights_flags
    )
    manifest_errors = validate_manifest(
        manifest,
        config,
        profile_override=profile_override,
        require_files_exist=probe_inputs,
    )
    if manifest_errors:
        raise ComposeError("Manifest validation failed: " + "; ".join(manifest_errors))

    profile = config.get_profile(profile_override or manifest.profile_id or None)
    primary_duration_sec = manifest.total_primary_duration_sec()
    cutaway_plan = require_valid_cutaways(manifest.cutaways, primary_duration_sec, config)

    captions = _resolve_captions(manifest, profile, primary_duration_sec, config)
    if captions:
        cap_errors = validate_caption_segments(
            captions, profile, config, timeline_duration_sec=primary_duration_sec
        )
        if cap_errors:
            raise CaptionError("; ".join(cap_errors))

    beat_summary: dict[str, Any] | None = None
    if manifest.enable_beat_snap and probe_inputs and len(manifest.clips) > 1:
        analysis_source = manifest.audio_bed.path if manifest.audio_bed else manifest.clips[0].path
        beat_analysis = analyze_beats(analysis_source, config)
        cursor = 0.0
        raw_cuts: list[float] = []
        for clip in manifest.clips[:-1]:
            cursor += clip.duration_sec
            raw_cuts.append(cursor)
        snap = snap_cut_times(raw_cuts, beat_analysis.onset_times_sec, primary_duration_sec, config)
        beat_summary = {"analysis": beat_analysis.to_dict(), "snap": snap.to_dict()}

    out_media = Path(output_path).resolve()
    target_sidecar_dir = Path(sidecar_dir).resolve() if sidecar_dir else out_media.parent
    ass_path: Path | None = None
    if captions:
        ass_path = target_sidecar_dir / f"{out_media.stem}.ass"

    clip_audio_flags: list[bool] = []
    for clip in manifest.clips:
        if clip.has_audio is not None:
            clip_audio_flags.append(clip.has_audio)
        elif probe_inputs:
            clip_audio_flags.append(_probe_has_audio(clip.path, config))
        else:
            clip_audio_flags.append(True)

    est_bytes = estimate_output_bytes(profile, primary_duration_sec, config)
    disk_result = check_disk_space(
        out_media,
        config,
        estimated_output_bytes=est_bytes,
        enforce=enforce_disk_guard,
    )

    input_args, graph, v_label, a_label = _build_graph_and_inputs(
        clips=manifest.clips,
        cutaway_plan=cutaway_plan,
        audio_bed=manifest.audio_bed,
        primary_duration_sec=primary_duration_sec,
        profile=profile,
        manifest=manifest,
        config=config,
        ass_path=ass_path,
        clip_audio_flags=clip_audio_flags,
        measured_loudnorm=measured_loudnorm,
        audio_only_measure=False,
    )

    preset = str(config.cell_values["video_preset"])
    sr = int(config.audio["output_sample_rate_hz"])
    ch = int(config.audio["output_channels"])
    gop = max(1, int(round(profile.fps * float(config.ffmpeg["gop_seconds_multiplier"]))))
    argv = [
        "ffmpeg",
        "-y",
        "-hide_banner",
        *input_args,
        "-filter_complex",
        graph,
        "-map",
        f"[{v_label}]",
        "-map",
        f"[{a_label}]",
        "-c:v",
        profile.video_codec,
        "-preset",
        preset,
        "-crf",
        str(profile.video_crf),
        "-g",
        str(gop),
        "-fps_mode",
        "cfr",
        "-r",
        str(profile.fps),
        "-pix_fmt",
        profile.pix_fmt,
        "-c:a",
        profile.audio_codec,
        "-b:a",
        f"{profile.audio_bitrate_kbps}k",
        "-ar",
        str(sr),
        "-ac",
        str(ch),
    ]
    if bool(config.cell_values["enable_faststart"]):
        argv.extend(["-movflags", "+faststart"])
    argv.append(str(out_media))

    return {
        "manifest_id": manifest.manifest_id,
        "profile_id": profile.profile_id,
        "grid_cell_id": config.cell_id,
        "output_path": str(out_media),
        "primary_duration_sec": round(primary_duration_sec, int(config.math["decimal_precision"])),
        "cutaway_plan": [item.to_dict() for item in cutaway_plan],
        "caption_count": len(captions),
        "ass_path": str(ass_path) if ass_path else None,
        "filter_complex": graph,
        "argv": argv,
        "disk_guard": disk_result.to_dict(),
        "rights_report": rights_report.to_dict(),
        "beat_summary": beat_summary,
        "seek_mode": str(config.cell_values["seek_mode"]),
        "loudnorm_mode": str(config.cell_values["loudnorm_mode"]),
        "loudnorm_measured": measured_loudnorm,
        "approval_required_before_post": True,
        "_captions": captions,
        "_clip_audio_flags": clip_audio_flags,
        "_rights_report": rights_report,
    }


def render_remix(
    manifest: RemixManifest,
    output_path: str | Path,
    config: RemixConfig,
    profile_override: str | None = None,
    dry_run: bool = False,
    sidecar_dir: str | Path | None = None,
    extra_rights_flags: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Execute rights-gated, disk-guarded FFmpeg render (or dry-run plan preview)."""
    plan = build_ffmpeg_plan(
        manifest=manifest,
        output_path=output_path,
        config=config,
        profile_override=profile_override,
        sidecar_dir=sidecar_dir,
        measured_loudnorm=None,
        probe_inputs=not dry_run,
        enforce_disk_guard=not dry_run,
        extra_rights_flags=extra_rights_flags,
    )
    captions: tuple[CaptionSegment, ...] = plan.pop("_captions")
    clip_audio_flags: list[bool] = plan.pop("_clip_audio_flags")
    rights_report: RightsReport = plan.pop("_rights_report")

    if dry_run:
        plan["dry_run"] = True
        plan["rendered"] = False
        return plan

    profile = config.get_profile(profile_override or manifest.profile_id or None)
    out_media = Path(output_path).resolve()
    out_media.parent.mkdir(parents=True, exist_ok=True)
    target_sidecar_dir = Path(sidecar_dir).resolve() if sidecar_dir else out_media.parent
    target_sidecar_dir.mkdir(parents=True, exist_ok=True)

    caption_artifacts: dict[str, Any] | None = None
    if captions:
        caption_artifacts = write_caption_artifacts(
            captions,
            profile,
            config,
            target_sidecar_dir / out_media.stem,
        )

    measured: dict[str, str] | None = None
    if manifest.normalize_loudness and str(config.cell_values["loudnorm_mode"]) == "two_pass":
        measured = _run_loudnorm_measure_pass(
            clips=manifest.clips,
            audio_bed=manifest.audio_bed,
            primary_duration_sec=manifest.total_primary_duration_sec(),
            profile=profile,
            manifest=manifest,
            config=config,
            clip_audio_flags=clip_audio_flags,
        )
        if measured is not None:
            plan = build_ffmpeg_plan(
                manifest=manifest,
                output_path=output_path,
                config=config,
                profile_override=profile_override,
                sidecar_dir=sidecar_dir,
                measured_loudnorm=measured,
                probe_inputs=True,
                enforce_disk_guard=True,
                extra_rights_flags=extra_rights_flags,
            )
            plan.pop("_captions", None)
            plan.pop("_clip_audio_flags", None)
            rights_report = plan.pop("_rights_report")

    timeout = int(config.cell_values["ffmpeg_timeout_sec"])
    proc = subprocess.run(plan["argv"], capture_output=True, timeout=timeout, check=False)
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", errors="replace").strip()
        raise ComposeError(f"FFmpeg render failed: {err}")
    if not out_media.is_file() or out_media.stat().st_size == 0:
        raise ComposeError(f"FFmpeg completed without writing non-empty output: {out_media}")

    plan["dry_run"] = False
    plan["rendered"] = True
    plan["output_bytes"] = out_media.stat().st_size
    plan["caption_artifacts"] = caption_artifacts
    plan["rights_report_obj"] = rights_report
    return plan
