"""Real end-to-end synthetic FFmpeg fixture render, ffprobe, EBU R128 QC, and credits test."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess

from media_remix_pipeline.cli import main as cli_main
from media_remix_pipeline.credits_builder import sha256_file
from media_remix_pipeline.grid_runtime import load_config

REPO_ROOT = Path(__file__).resolve().parents[1]


def _make_synthetic_clip(
    output_path: Path,
    color: str,
    freq_hz: float,
    duration_sec: float,
    pulsed: bool = False,
) -> None:
    if pulsed:
        pulse = "abs(sin(PI*t))"
        mono_expr = f"0.4*sin(2*PI*{freq_hz}*t)*(0.15+0.85*{pulse}*{pulse}*{pulse}*{pulse})"
    else:
        mono_expr = f"0.3*sin(2*PI*{freq_hz}*t)"
    audio_expr = f"{mono_expr}|{mono_expr}"
    argv = [
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-v",
        "error",
        "-f",
        "lavfi",
        "-i",
        f"color=c={color}:s=320x180:r=15:d={duration_sec}",
        "-f",
        "lavfi",
        "-i",
        f"aevalsrc={audio_expr}:s=48000:d={duration_sec}:c=stereo",
        "-c:v",
        "libx264",
        "-preset",
        "ultrafast",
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


def test_end_to_end_synthetic_render_qc_and_credits(tmp_path: Path, capsys) -> None:
    config = load_config(REPO_ROOT / "config")
    clip1 = tmp_path / "clip1.mp4"
    clip2 = tmp_path / "clip2.mp4"
    cutaway = tmp_path / "cutaway.mp4"
    _make_synthetic_clip(clip1, "0x1f4e79", 440.0, 2.0, pulsed=True)
    _make_synthetic_clip(clip2, "0x2e7d32", 523.25, 2.0, pulsed=True)
    _make_synthetic_clip(cutaway, "0xc62828", 659.25, 0.8, pulsed=False)

    out_mp4 = tmp_path / "rendered" / "sample_remix.mp4"
    receipt_json = tmp_path / "rendered" / "cli_render.json"
    manifest_path = tmp_path / "manifest.json"
    manifest_doc = {
        "manifest_id": "m_e2e_synthetic_01",
        "title": "Synthetic E2E Remix",
        "profile_id": "compact_preview_9x16",
        "commercial_intent": True,
        "derivative_intent": True,
        "reframe_mode": "blurred_pad_card",
        "enable_beat_snap": True,
        "burn_captions": True,
        "normalize_loudness": True,
        "caption_fallback_text": "Synthetic end to end test caption line.",
        "clips": [
            {
                "clip_id": "src_one",
                "path": str(clip1),
                "role": "primary",
                "in_sec": 0.0,
                "out_sec": 2.0,
                "rights_id": "r_syn",
                "attribution_title": "Blue Tone Clip",
            },
            {
                "clip_id": "src_two",
                "path": str(clip2),
                "role": "primary",
                "in_sec": 0.0,
                "out_sec": 2.0,
                "rights_id": "r_syn",
                "attribution_title": "Green Tone Clip",
            },
        ],
        "cutaways": [
            {
                "clip_id": "cw_red",
                "path": str(cutaway),
                "role": "cutaway",
                "in_sec": 0.0,
                "out_sec": 0.6,
                "target_start_sec": 1.2,
                "rights_id": "r_syn",
                "reframe_mode": "crop_center",
            }
        ],
        "chapters": [
            {"chapter_id": "ch0", "start_sec": 0.0, "title": "Opening Tone"},
            {"chapter_id": "ch1", "start_sec": 2.0, "title": "Second Tone"},
        ],
        "rights_records": [
            {
                "rights_id": "r_syn",
                "license_type": "cc_by_4_0",
                "status": "approved",
                "commercial_use_allowed": True,
                "derivatives_allowed": True,
                "attribution_required": True,
                "attribution_text": "Synthetic test signal generated locally under CC BY 4.0",
                "creator": "Local Fixture Generator",
                "source_url": "https://example.invalid/synthetic",
                "drm_protected": False,
            }
        ],
    }
    manifest_path.write_text(json.dumps(manifest_doc, indent=2), encoding="utf-8")

    rc = cli_main(["rights-check", "--manifest", str(manifest_path)])
    assert rc == 0
    capsys.readouterr()

    rc = cli_main(["plan", "--manifest", str(manifest_path), "--beat-snap"])
    assert rc == 0
    plan_out = json.loads(capsys.readouterr().out)
    assert plan_out["valid"] is True
    assert plan_out["timeline"]["total_duration_sec"] == 4.0

    rc = cli_main(["beats", "--input", str(clip1), "--cuts", "0.95"])
    assert rc == 0
    beats_out = json.loads(capsys.readouterr().out)
    assert beats_out["onset_count"] >= 1

    rc = cli_main(["render", "--manifest", str(manifest_path), "--output", str(out_mp4), "--dry-run"])
    assert rc == 0
    dry_out = json.loads(capsys.readouterr().out)
    assert dry_out["dry_run"] is True
    assert not out_mp4.exists()

    rc = cli_main(
        [
            "render",
            "--manifest",
            str(manifest_path),
            "--output",
            str(out_mp4),
            "--receipt",
            str(receipt_json),
        ]
    )
    render_stdout = capsys.readouterr().out
    assert rc == 0, render_stdout
    render_out = json.loads(render_stdout)
    assert render_out["rendered"] is True
    assert out_mp4.is_file() and out_mp4.stat().st_size > 0

    qc = render_out["qc_report"]
    assert qc["passed"] is True, json.dumps(qc, indent=2)
    assert qc["approval_required_before_post"] is True

    cs_path = Path(qc["contact_sheet_path"])
    assert cs_path.is_file()
    assert qc["contact_sheet"]["valid_png_signature"] is True

    sidecar_dir = out_mp4.parent
    assert (sidecar_dir / "ATTRIBUTION.txt").is_file()
    assert (sidecar_dir / "sample_remix.chapters.txt").is_file()
    assert (sidecar_dir / "sample_remix.srt").is_file()
    assert (sidecar_dir / "sample_remix.ass").is_file()
    saved_receipt = json.loads((sidecar_dir / "sample_remix.receipt.json").read_text(encoding="utf-8"))
    assert saved_receipt["approval_required_before_post"] is True
    assert saved_receipt["output_media_sha256"] == sha256_file(out_mp4, config)

    # Verify standalone qc command also succeeds
    standalone_cs = tmp_path / "standalone_sheet.png"
    rc = cli_main(
        [
            "qc",
            "--input",
            str(out_mp4),
            "--profile",
            "compact_preview_9x16",
            "--expected-duration",
            "4.0",
            "--contact-sheet",
            str(standalone_cs),
        ]
    )
    assert rc == 0
    standalone_qc = json.loads(capsys.readouterr().out)
    assert standalone_qc["passed"] is True
    assert standalone_cs.is_file()

    # Verify denied rights blocks render cleanly and writes no output file
    denied_doc = json.loads(json.dumps(manifest_doc))
    denied_doc["rights_records"][0]["status"] = "denied"
    denied_manifest = tmp_path / "denied_manifest.json"
    denied_manifest.write_text(json.dumps(denied_doc), encoding="utf-8")
    blocked_out = tmp_path / "should_not_exist.mp4"
    rc = cli_main(["render", "--manifest", str(denied_manifest), "--output", str(blocked_out)])
    assert rc == 1
    assert not blocked_out.exists()


def test_split_stack_reframe_renders_real_ffmpeg(tmp_path: Path, capsys) -> None:
    clip = tmp_path / "wide.mp4"
    _make_synthetic_clip(clip, "0x3949ab", 330.0, 1.5, pulsed=False)
    out_mp4 = tmp_path / "split_out.mp4"
    manifest_path = tmp_path / "split_manifest.json"
    manifest_doc = {
        "manifest_id": "m_e2e_split_01",
        "title": "Split Stack Check",
        "profile_id": "compact_preview_9x16",
        "commercial_intent": False,
        "derivative_intent": True,
        "reframe_mode": "split_stack",
        "normalize_loudness": True,
        "clips": [
            {
                "clip_id": "s1",
                "path": str(clip),
                "in_sec": 0.0,
                "out_sec": 1.5,
                "rights_id": "r_cc0",
            }
        ],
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
    manifest_path.write_text(json.dumps(manifest_doc), encoding="utf-8")
    rc = cli_main(["render", "--manifest", str(manifest_path), "--output", str(out_mp4)])
    stdout = capsys.readouterr().out
    assert rc == 0, stdout
    payload = json.loads(stdout)
    assert payload["qc_report"]["passed"] is True
    assert payload["qc_report"]["approval_required_before_post"] is True
    assert out_mp4.is_file() and out_mp4.stat().st_size > 0

