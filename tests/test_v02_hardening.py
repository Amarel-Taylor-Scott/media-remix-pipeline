"""Unit and real FFmpeg E2E tests for v0.2.0 hardening changes."""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
from typing import Any

import pytest

from media_remix_pipeline import __version__
from media_remix_pipeline.cli import main as cli_main
from media_remix_pipeline.composer import render_remix
from media_remix_pipeline import doctor as doctor_mod
from media_remix_pipeline.grid_runtime import GridConfigError, load_config
from media_remix_pipeline.manifest import manifest_from_dict
from media_remix_pipeline import qc_gate as qc_mod

REPO_ROOT = Path(__file__).resolve().parents[1]


def _make_long_gop_clip(
    output_path: Path,
    color: str,
    freq_hz: float,
    video_duration_sec: float,
    audio_duration_sec: float | None = None,
    gop: int = 120,
) -> None:
    a_dur = video_duration_sec if audio_duration_sec is None else audio_duration_sec
    mono_expr = f"0.3*sin(2*PI*{freq_hz}*t)"
    argv = [
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-v",
        "error",
        "-f",
        "lavfi",
        "-i",
        f"color=c={color}:s=180x320:r=15:d={video_duration_sec}",
        "-f",
        "lavfi",
        "-i",
        f"aevalsrc={mono_expr}|{mono_expr}:s=48000:d={a_dur}:c=stereo",
        "-c:v",
        "libx264",
        "-preset",
        "ultrafast",
        "-g",
        str(gop),
        "-keyint_min",
        str(gop),
        "-sc_threshold",
        "0",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        "-b:a",
        "128k",
        str(output_path),
    ]
    proc = subprocess.run(argv, capture_output=True, timeout=30, check=False)
    assert proc.returncode == 0, proc.stderr.decode("utf-8", errors="replace")


def _sample_manifest_dict(
    clip_path: str,
    cutaway_path: str,
    bed_path: str,
    grid_cell_id: str,
    normalize_loudness: bool = True,
) -> dict[str, Any]:
    return {
        "manifest_id": "m_v02_seek_01",
        "title": "Seek Mode Check",
        "profile_id": "compact_preview_9x16",
        "grid_cell_id": grid_cell_id,
        "commercial_intent": False,
        "derivative_intent": True,
        "reframe_mode": "crop_center",
        "normalize_loudness": normalize_loudness,
        "clips": [
            {
                "clip_id": "main_1",
                "path": clip_path,
                "role": "primary",
                "in_sec": 1.133,
                "out_sec": 2.633,
                "rights_id": "r_cc0",
            }
        ],
        "cutaways": [
            {
                "clip_id": "cw_1",
                "path": cutaway_path,
                "role": "cutaway",
                "in_sec": 0.4,
                "out_sec": 1.0,
                "target_start_sec": 0.3,
                "rights_id": "r_cc0",
            }
        ],
        "audio_bed": {
            "clip_id": "bed_1",
            "path": bed_path,
            "role": "audio_bed",
            "in_sec": 0.2,
            "out_sec": 1.0,
            "gain_db": -18.0,
            "rights_id": "r_cc0",
        },
        "rights_records": [
            {
                "rights_id": "r_cc0",
                "license_type": "cc0_1_0",
                "status": "approved",
                "commercial_use_allowed": True,
                "derivatives_allowed": True,
                "attribution_required": False,
                "attribution_text": "",
                "creator": "Local Fixture Generator",
                "drm_protected": False,
            }
        ],
    }


def _write_modified_config(tmp_path: Path, mutator: Any) -> Path:
    grid_doc = json.loads((REPO_ROOT / "config" / "remix_grid.json").read_text(encoding="utf-8"))
    profiles_text = (REPO_ROOT / "config" / "platform_profiles.json").read_text(encoding="utf-8")
    mutator(grid_doc)
    cfg_dir = tmp_path / "cfg"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "remix_grid.json").write_text(json.dumps(grid_doc), encoding="utf-8")
    (cfg_dir / "platform_profiles.json").write_text(profiles_text, encoding="utf-8")
    return cfg_dir


def test_seek_mode_grid_axis_and_validation(tmp_path: Path) -> None:
    assert __version__ == "0.2.0"
    default_cfg = load_config(REPO_ROOT / "config")
    axis = default_cfg.axes["seek_mode"]
    assert axis.kind == "choice"
    assert axis.default == "accurate"
    assert axis.choices == ("accurate", "fast_keyframe")
    assert default_cfg.cell_values["seek_mode"] == "accurate"

    fast_cfg = load_config(REPO_ROOT / "config", cell_id="cell_fast_preview_v1")
    assert fast_cfg.cell_values["seek_mode"] == "fast_keyframe"

    bad_cfg_dir = _write_modified_config(
        tmp_path,
        lambda doc: doc["cells"]["cell_balanced_local_v1"]["values"].__setitem__("seek_mode", "approximate"),
    )
    with pytest.raises(GridConfigError, match="seek_mode"):
        load_config(bad_cfg_dir)


def test_composer_dry_run_accurate_vs_fast_keyframe(tmp_path: Path) -> None:
    acc_cfg = load_config(REPO_ROOT / "config", cell_id="cell_balanced_local_v1")
    fast_cfg = load_config(REPO_ROOT / "config", cell_id="cell_fast_preview_v1")

    acc_manifest = manifest_from_dict(
        _sample_manifest_dict(
            str(tmp_path / "src.mp4"),
            str(tmp_path / "cw.mp4"),
            str(tmp_path / "bed.mp4"),
            "cell_balanced_local_v1",
        )
    )
    acc_plan = render_remix(acc_manifest, tmp_path / "acc.mp4", acc_cfg, dry_run=True)
    assert acc_plan["seek_mode"] == "accurate"
    assert "-ss" not in acc_plan["argv"]
    assert "-t" not in acc_plan["argv"]
    assert "-stream_loop" in acc_plan["argv"]
    graph = acc_plan["filter_complex"]
    assert "trim=start=1.133:end=2.633,setpts=PTS-STARTPTS" in graph
    assert "atrim=start=1.133:end=2.633,asetpts=PTS-STARTPTS" in graph
    assert "trim=start=0.4:end=1.0,setpts=PTS-STARTPTS" in graph
    assert "atrim=start=0.2:end=1.7,asetpts=PTS-STARTPTS" in graph

    fast_manifest = manifest_from_dict(
        _sample_manifest_dict(
            str(tmp_path / "src.mp4"),
            str(tmp_path / "cw.mp4"),
            str(tmp_path / "bed.mp4"),
            "cell_fast_preview_v1",
        )
    )
    fast_plan = render_remix(fast_manifest, tmp_path / "fast.mp4", fast_cfg, dry_run=True)
    assert fast_plan["seek_mode"] == "fast_keyframe"
    assert "-ss" in fast_plan["argv"]
    assert "-t" in fast_plan["argv"]
    assert "trim=start=" not in fast_plan["filter_complex"]
    assert "atrim=start=" not in fast_plan["filter_complex"]


def test_real_ffmpeg_long_gop_accurate_and_fast_keyframe(tmp_path: Path) -> None:
    src = tmp_path / "long_gop.mp4"
    cw = tmp_path / "cw.mp4"
    bed = tmp_path / "bed.mp4"
    _make_long_gop_clip(src, "0x1565c0", 440.0, 4.0, gop=120)
    _make_long_gop_clip(cw, "0xc62828", 659.25, 1.5, gop=120)
    _make_long_gop_clip(bed, "0x2e7d32", 220.0, 1.2, gop=120)

    acc_cfg = load_config(REPO_ROOT / "config", cell_id="cell_balanced_local_v1")
    acc_out = tmp_path / "acc_out.mp4"
    acc_manifest = manifest_from_dict(
        _sample_manifest_dict(str(src), str(cw), str(bed), "cell_balanced_local_v1")
    )
    acc_res = render_remix(acc_manifest, acc_out, acc_cfg, dry_run=False)
    assert acc_res["seek_mode"] == "accurate"
    assert acc_out.is_file() and acc_out.stat().st_size > 0
    acc_qc = qc_mod.run_qc(acc_out, "compact_preview_9x16", acc_cfg, expected_duration_sec=1.5)
    assert acc_qc["passed"] is True, json.dumps(acc_qc, indent=2)
    assert acc_qc["video_duration_sec"] is not None
    assert acc_qc["audio_duration_sec"] is not None
    assert abs(acc_qc["video_duration_sec"] - 1.5) <= float(acc_cfg.ffmpeg["av_sync_tolerance_sec"])
    assert acc_qc["av_duration_delta_sec"] <= float(acc_cfg.ffmpeg["av_sync_tolerance_sec"])

    fast_cfg = load_config(REPO_ROOT / "config", cell_id="cell_fast_preview_v1")
    fast_out = tmp_path / "fast_out.mp4"
    fast_manifest = manifest_from_dict(
        _sample_manifest_dict(str(src), str(cw), str(bed), "cell_fast_preview_v1")
    )
    fast_res = render_remix(fast_manifest, fast_out, fast_cfg, dry_run=False)
    assert fast_res["seek_mode"] == "fast_keyframe"
    assert "-ss" in fast_res["argv"]
    assert fast_out.is_file() and fast_out.stat().st_size > 0
    fast_qc = qc_mod.run_qc(fast_out, "compact_preview_9x16", fast_cfg, expected_duration_sec=1.5)
    check_map = {item["check"]: item for item in fast_qc["checks"]}
    assert "av_stream_duration_sync" in check_map


def test_qc_av_stream_duration_sync_pass_fail_and_missing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = load_config(REPO_ROOT / "config")
    mismatched = tmp_path / "mismatch.mp4"
    _make_long_gop_clip(mismatched, "0x3949ab", 330.0, 2.0, audio_duration_sec=1.4, gop=30)

    fail_report = qc_mod.run_qc(mismatched, "compact_preview_9x16", config, expected_duration_sec=2.0)
    assert fail_report["passed"] is False
    fail_checks = {item["check"]: item for item in fail_report["checks"]}
    assert fail_checks["av_stream_duration_sync"]["passed"] is False
    assert fail_report["av_duration_delta_sec"] is not None
    assert fail_report["av_duration_delta_sec"] > float(config.ffmpeg["av_sync_tolerance_sec"])

    # Loosening av_sync_tolerance_sec via config grid flips the check to pass.
    loose_cfg_dir = _write_modified_config(
        tmp_path,
        lambda doc: doc["primitives"]["ffmpeg"].__setitem__("av_sync_tolerance_sec", 0.8),
    )
    loose_cfg = load_config(loose_cfg_dir)
    loose_report = qc_mod.run_qc(mismatched, "compact_preview_9x16", loose_cfg, expected_duration_sec=2.0)
    loose_checks = {item["check"]: item for item in loose_report["checks"]}
    assert loose_checks["av_stream_duration_sync"]["passed"] is True

    # require_audio=False skips the A/V duration consistency check.
    no_audio_report = qc_mod.run_qc(
        mismatched,
        "compact_preview_9x16",
        config,
        expected_duration_sec=2.0,
        require_audio=False,
    )
    assert not any(item["check"] == "av_stream_duration_sync" for item in no_audio_report["checks"])

    # Missing stream duration fails closed.
    monkeypatch.setattr(
        qc_mod,
        "probe_media",
        lambda _path, _cfg: {
            "format": {"duration": "2.0"},
            "streams": [
                {
                    "codec_type": "video",
                    "codec_name": "h264",
                    "width": 180,
                    "height": 320,
                    "pix_fmt": "yuv420p",
                    "avg_frame_rate": "15/1",
                },
                {
                    "codec_type": "audio",
                    "codec_name": "aac",
                    "sample_rate": "48000",
                    "channels": 2,
                    "duration": "2.0",
                },
            ],
        },
    )
    monkeypatch.setattr(
        qc_mod,
        "measure_ebur128",
        lambda _path, _cfg: {"integrated_lufs": -14.0, "lra_lu": 3.0, "true_peak_dbtp": -2.0},
    )
    missing_report = qc_mod.run_qc(mismatched, "compact_preview_9x16", config, expected_duration_sec=2.0)
    missing_checks = {item["check"]: item for item in missing_report["checks"]}
    assert missing_checks["av_stream_duration_sync"]["passed"] is False
    assert missing_report["passed"] is False

    # DURATION tag fallback passes when within av_sync_tolerance_sec.
    monkeypatch.setattr(
        qc_mod,
        "probe_media",
        lambda _path, _cfg: {
            "format": {"duration": "2.0"},
            "streams": [
                {
                    "codec_type": "video",
                    "codec_name": "h264",
                    "width": 180,
                    "height": 320,
                    "pix_fmt": "yuv420p",
                    "avg_frame_rate": "15/1",
                    "tags": {"DURATION": "00:00:02.000000000"},
                },
                {
                    "codec_type": "audio",
                    "codec_name": "aac",
                    "sample_rate": "48000",
                    "channels": 2,
                    "tags": {"DURATION": "00:00:01.970000000"},
                },
            ],
        },
    )
    tag_report = qc_mod.run_qc(mismatched, "compact_preview_9x16", config, expected_duration_sec=2.0)
    assert tag_report["passed"] is True
    assert tag_report["av_duration_delta_sec"] == 0.03


def test_doctor_cli_real_and_graceful_warnings(capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    rc = cli_main(["doctor"])
    out = capsys.readouterr().out
    assert rc == 0, out
    payload = json.loads(out)
    assert payload["ok"] is True
    assert payload["pipeline_version"] == "0.2.0"
    assert payload["binaries"]["ffmpeg"]["available"] is True
    assert payload["binaries"]["ffprobe"]["available"] is True
    assert payload["required_encoders"]["libx264"]["available"] is True
    for flt in ("loudnorm", "ebur128", "boxblur"):
        assert payload["required_filters"][flt]["available"] is True
    assert "ass" in payload["optional_filters"]
    assert "subtitles" in payload["optional_filters"]
    assert payload["missing_required"] == []
    assert payload["approval_required_before_post"] is True

    # Missing optional subtitle filters emit warnings while keeping ok=True and rc=0.
    def _fake_probe_no_subs(argv: list[str], _timeout: int) -> tuple[int, str, str]:
        if "-version" in argv:
            return 0, "ffmpeg version test", ""
        if "-encoders" in argv:
            return 0, " V....D libx264 H.264\n", ""
        if "-filters" in argv:
            return (
                0,
                " ... loudnorm A->A loudness\n ... ebur128 A->N meter\n T.. boxblur V->V blur\n",
                "",
            )
        return 1, "", "unexpected"

    monkeypatch.setattr(doctor_mod, "_run_probe_cmd", _fake_probe_no_subs)
    rc = cli_main(["doctor"])
    warn_payload = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert warn_payload["ok"] is True
    assert warn_payload["optional_filters"]["ass"]["available"] is False
    assert warn_payload["optional_filters"]["subtitles"]["available"] is False
    assert len(warn_payload["warnings"]) == 2
    assert warn_payload["missing_required"] == []

    # Missing required encoder and filter returns rc=1 and ok=False.
    def _fake_probe_missing_req(argv: list[str], _timeout: int) -> tuple[int, str, str]:
        if "-version" in argv:
            return 0, "ffmpeg version test", ""
        if "-encoders" in argv:
            return 0, " V....D mpeg4 MPEG-4\n", ""
        if "-filters" in argv:
            return 0, " ... loudnorm A->A loudness\n ... ebur128 A->N meter\n", ""
        return 1, "", "unexpected"

    monkeypatch.setattr(doctor_mod, "_run_probe_cmd", _fake_probe_missing_req)
    rc = cli_main(["doctor"])
    fail_payload = json.loads(capsys.readouterr().out)
    assert rc == 1
    assert fail_payload["ok"] is False
    assert "encoder:libx264" in fail_payload["missing_required"]
    assert "filter:boxblur" in fail_payload["missing_required"]

    # Missing ffmpeg binary fails closed with rc=1.
    monkeypatch.setattr(shutil, "which", lambda name: None if name == "ffmpeg" else "/usr/bin/ffprobe")
    rc = cli_main(["doctor"])
    bin_payload = json.loads(capsys.readouterr().out)
    assert rc == 1
    assert bin_payload["ok"] is False
    assert "binary:ffmpeg" in bin_payload["missing_required"]
