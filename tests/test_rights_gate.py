"""Fail-closed tests for rights_gate."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from media_remix_pipeline.grid_runtime import load_config
from media_remix_pipeline.manifest import manifest_from_dict
from media_remix_pipeline.rights_gate import (
    RightsGateBypassForbiddenError,
    RightsGateError,
    enforce_rights_gate,
    evaluate_rights,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


def _base_manifest_dict(**overrides: Any) -> dict[str, Any]:
    doc: dict[str, Any] = {
        "manifest_id": "m_rights_01",
        "title": "Rights Test",
        "profile_id": "compact_preview_9x16",
        "commercial_intent": True,
        "derivative_intent": True,
        "clips": [
            {
                "clip_id": "clip_a",
                "path": "/tmp/a.mp4",
                "role": "primary",
                "in_sec": 0.0,
                "out_sec": 2.0,
                "rights_id": "r_ok",
            }
        ],
        "rights_records": [
            {
                "rights_id": "r_ok",
                "license_type": "cc_by_4_0",
                "status": "approved",
                "commercial_use_allowed": True,
                "derivatives_allowed": True,
                "attribution_required": True,
                "attribution_text": "Audio and visuals by Studio Sample under CC BY 4.0",
                "creator": "Studio Sample",
                "source_url": "https://example.invalid/source-a",
                "drm_protected": False,
            }
        ],
    }
    doc.update(overrides)
    return doc


def test_approved_rights_pass() -> None:
    config = load_config(REPO_ROOT / "config")
    manifest = manifest_from_dict(_base_manifest_dict())
    report = evaluate_rights(manifest, config, as_of_iso="2026-12-20")
    assert report.passed
    assert report.approval_count == 1
    assert len(report.required_attributions) == 1


@pytest.mark.parametrize(
    "mutator,expected_code",
    [
        (lambda d: d["clips"][0].update({"rights_id": ""}), "missing_rights_id"),
        (lambda d: d["clips"][0].update({"rights_id": "r_absent"}), "missing_rights_record"),
        (lambda d: d["rights_records"][0].update({"status": "pending"}), "status_not_approved"),
        (lambda d: d["rights_records"][0].update({"drm_protected": True}), "drm_protected_source"),
        (lambda d: d["rights_records"][0].update({"commercial_use_allowed": False}), "commercial_use_disallowed"),
        (lambda d: d["rights_records"][0].update({"derivatives_allowed": False}), "derivatives_disallowed"),
        (lambda d: d["rights_records"][0].update({"attribution_text": ""}), "missing_attribution_text"),
        (lambda d: d["rights_records"][0].update({"creator": ""}), "missing_creator"),
        (lambda d: d["rights_records"][0].update({"license_type": "unknown"}), "invalid_license_type"),
        (lambda d: d["rights_records"][0].update({"expires_at": "2026-01-01"}), "rights_expired"),
    ],
)
def test_rights_gate_fails_closed(mutator: Any, expected_code: str) -> None:
    config = load_config(REPO_ROOT / "config")
    doc = _base_manifest_dict()
    mutator(doc)
    manifest = manifest_from_dict(doc)
    report = evaluate_rights(manifest, config, as_of_iso="2026-12-20")
    assert not report.passed
    codes = {item.code for item in report.violations}
    assert expected_code in codes
    with pytest.raises(RightsGateError):
        enforce_rights_gate(manifest, config, as_of_iso="2026-12-20")


def test_non_commercial_allows_non_commercial_license() -> None:
    config = load_config(REPO_ROOT / "config")
    doc = _base_manifest_dict(commercial_intent=False)
    doc["rights_records"][0]["commercial_use_allowed"] = False
    manifest = manifest_from_dict(doc)
    assert evaluate_rights(manifest, config).passed


def test_silent_bypass_flags_forbidden() -> None:
    config = load_config(REPO_ROOT / "config")
    doc = _base_manifest_dict(skip_rights_check=True)
    manifest = manifest_from_dict(doc)
    with pytest.raises(RightsGateBypassForbiddenError):
        evaluate_rights(manifest, config)

    clean = manifest_from_dict(_base_manifest_dict())
    with pytest.raises(RightsGateBypassForbiddenError):
        enforce_rights_gate(clean, config, extra_flags={"bypass_rights": True})
