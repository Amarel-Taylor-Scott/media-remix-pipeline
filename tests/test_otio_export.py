"""Tests for pure-stdlib OpenTimelineIO (.otio) exporter and CMX 3600 EDL builder/validator."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from media_remix_pipeline.cli import main as cli_main
from media_remix_pipeline.grid_runtime import load_config
from media_remix_pipeline.manifest import (
    CaptionSegment,
    ChapterMarker,
    RemixManifest,
    RightsRecord,
    SourceClip,
)
from media_remix_pipeline.otio_export import (
    build_cmx3600_edl,
    build_otio_timeline,
    export_otio_and_edl,
    validate_cmx3600_edl,
    validate_otio_timeline,
)
from media_remix_pipeline.rights_gate import RightsGateError


def _sample_manifest(*, rights_status: str = "approved") -> RemixManifest:
    rights = RightsRecord(
        rights_id="R-001",
        license_type="CC-BY-4.0",
        status=rights_status,
        commercial_use_allowed=True,
        derivatives_allowed=True,
        attribution_required=True,
        attribution_text="Studio Demo Asset (CC-BY-4.0)",
        creator="Studio Demo",
        source_url="https://example.org/asset-1",
    )
    return RemixManifest(
        manifest_id="M-OTIO-001",
        schema_version="1.0",
        title="Studio Assembly Cut",
        profile_id="landscape_standard_16x9",
        commercial_intent=True,
        derivative_intent=True,
        output_path="out.mp4",
        clips=(
            SourceClip(
                clip_id="clip_alpha",
                path="/media/alpha.mp4",
                role="primary",
                in_sec=1.0,
                out_sec=5.0,
                rights_id="R-001",
                creator="Studio Demo",
                license_name="CC-BY-4.0",
            ),
            SourceClip(
                clip_id="clip_beta",
                path="/media/beta.mp4",
                role="primary",
                in_sec=2.0,
                out_sec=8.0,
                rights_id="R-001",
                creator="Studio Demo",
                license_name="CC-BY-4.0",
            ),
        ),
        cutaways=(
            SourceClip(
                clip_id="broll_01",
                path="/media/cutaway.mp4",
                role="cutaway",
                in_sec=0.0,
                out_sec=2.0,
                rights_id="R-001",
                target_start_sec=3.0,
            ),
        ),
        audio_bed=SourceClip(
            clip_id="bed_01",
            path="/media/bed.wav",
            role="audio_bed",
            in_sec=0.0,
            out_sec=10.0,
            rights_id="R-001",
            gain_db=-14.0,
        ),
        captions=(
            CaptionSegment(segment_id="cap_1", start_sec=0.5, end_sec=2.5, text="Opening beat"),
        ),
        chapters=(
            ChapterMarker(chapter_id="ch_1", start_sec=0.0, title="Intro"),
            ChapterMarker(chapter_id="ch_2", start_sec=4.0, title="Main"),
        ),
        rights_records={"R-001": rights},
    )


def test_otio_timeline_build_and_tamper_detection() -> None:
    cfg = load_config()
    manifest = _sample_manifest()
    doc = build_otio_timeline(manifest, cfg)
    check = validate_otio_timeline(doc)

    assert check["valid"] is True
    assert check["track_count"] == 3
    assert check["clip_count"] == 4
    assert doc["OTIO_SCHEMA"] == "Timeline.1"
    assert doc["metadata"]["draft_only"] is True
    assert doc["metadata"]["approval_required_before_post"] is True

    # Determinism check
    assert doc == build_otio_timeline(manifest, cfg)

    # Tamper detection
    bad = copy.deepcopy(doc)
    bad["OTIO_SCHEMA"] = "Timeline.999"
    bad["tracks"]["children"][0]["children"][0]["source_range"]["duration"]["value"] = -5.0
    bad_check = validate_otio_timeline(bad)
    assert bad_check["valid"] is False
    assert "invalid_otio_timeline_schema" in bad_check["errors"]
    assert "invalid_source_range:0:0" in bad_check["errors"]


def test_cmx3600_edl_build_and_validation() -> None:
    cfg = load_config()
    manifest = _sample_manifest()
    edl = build_cmx3600_edl(manifest, cfg)
    check = validate_cmx3600_edl(edl, fps=30.0)

    assert check["valid"] is True
    assert check["event_count"] == 2
    assert check["total_record_frames"] == 300
    assert "TITLE: Studio Assembly Cut" in edl
    assert "00:00:01:00 00:00:05:00 00:00:00:00 00:00:04:00" in edl

    # Tamper detection catches duration mismatch and missing headers
    bad_edl = "001  CLIPALPH V     C        00:00:01:00 00:00:05:00 00:00:00:00 00:00:09:00\n"
    bad_check = validate_cmx3600_edl(bad_edl, fps=30.0)
    assert bad_check["valid"] is False
    assert "missing_title_header" in bad_check["errors"]
    assert "missing_fcm_header" in bad_check["errors"]
    assert any("source_record_duration_mismatch" in e for e in bad_check["errors"])


def test_export_otio_rights_gate_and_cli(tmp_path: Path, capsys) -> None:
    cfg = load_config()

    # Fail-closed rights gate blocks unapproved manifest
    denied = _sample_manifest(rights_status="pending")
    with pytest.raises(RightsGateError):
        export_otio_and_edl(denied, cfg, otio_output_path=tmp_path / "blocked.otio")

    # Approved export succeeds via API and CLI
    otio_file = tmp_path / "cut.otio"
    edl_file = tmp_path / "cut.edl"
    receipt = export_otio_and_edl(
        _sample_manifest(),
        cfg,
        otio_output_path=otio_file,
        edl_output_path=edl_file,
    )
    assert otio_file.is_file()
    assert edl_file.is_file()
    assert receipt["otio_validation"]["valid"] is True
    assert receipt["edl_validation"]["valid"] is True
    assert receipt["approval_required_before_post"] is True

    # Write manifest JSON and invoke CLI export-otio
    manifest_json = tmp_path / "project.json"
    manifest_json.write_text(
        json.dumps(
            {
                "manifest_id": "M-CLI-01",
                "schema_version": "1.0",
                "title": "CLI Cut",
                "profile_id": "landscape_standard_16x9",
                "commercial_intent": True,
                "derivative_intent": True,
                "output_path": str(tmp_path / "out.mp4"),
                "clips": [
                    {
                        "clip_id": "c1",
                        "path": "/media/c1.mp4",
                        "role": "primary",
                        "in_sec": 0.0,
                        "out_sec": 3.0,
                        "rights_id": "R1",
                    }
                ],
                "rights_records": [
                    {
                        "rights_id": "R1",
                        "license_type": "CC0-1.0",
                        "status": "approved",
                        "commercial_use_allowed": True,
                        "derivatives_allowed": True,
                        "attribution_required": False,
                        "attribution_text": "",
                        "creator": "Owner",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    cli_otio = tmp_path / "cli_out.otio"
    cli_edl = tmp_path / "cli_out.edl"
    rc = cli_main(
        [
            "export-otio",
            "--manifest",
            str(manifest_json),
            "--output",
            str(cli_otio),
            "--edl-out",
            str(cli_edl),
        ]
    )
    assert rc == 0
    out_payload = json.loads(capsys.readouterr().out)
    assert out_payload["otio_validation"]["valid"] is True
    assert out_payload["edl_validation"]["valid"] is True
    assert cli_otio.is_file()
    assert cli_edl.is_file()
