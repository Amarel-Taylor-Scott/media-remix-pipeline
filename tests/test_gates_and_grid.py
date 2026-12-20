"""Tests for AST numeric gate, domain-agnostic naming gate, em-dash check, and grid runtime."""

from __future__ import annotations

from pathlib import Path
import json

import pytest

from media_remix_pipeline.gates import (
    run_all_gates,
    scan_domain_agnostic_naming,
    scan_zero_hardcoded_values,
)
from media_remix_pipeline.grid_runtime import (
    GridConfigError,
    GridLedger,
    load_config,
    propose_expanded_axis,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
SKILL_PATH = Path("/home/username/.agents/skills/media-remix-pipeline/SKILL.md")


def test_repo_passes_ast_and_naming_gates() -> None:
    config = load_config(REPO_ROOT / "config")
    report = run_all_gates(REPO_ROOT, config)
    assert report["passed"], json.dumps(report, indent=2)


def test_ast_gate_rejects_magic_numeric_literal(tmp_path: Path) -> None:
    bad_src = tmp_path / "src"
    bad_src.mkdir()
    (bad_src / "sample.py").write_text("VALUE = 42\n", encoding="utf-8")
    result = scan_zero_hardcoded_values(bad_src)
    assert not result["passed"]
    assert result["violation_count"] == 1
    assert result["violations"][0]["value"] == "42"


def test_ast_gate_allows_identities_and_booleans(tmp_path: Path) -> None:
    ok_src = tmp_path / "src"
    ok_src.mkdir()
    (ok_src / "sample.py").write_text(
        "A = 0\nB = 1\nC = -1\nD = 0.0\nE = 1.0\nF = True\nG = False\n",
        encoding="utf-8",
    )
    result = scan_zero_hardcoded_values(ok_src)
    assert result["passed"]


def test_naming_gate_rejects_forbidden_tokens(tmp_path: Path) -> None:
    config = load_config(REPO_ROOT / "config")
    src = tmp_path / "src"
    src.mkdir()
    (src / "sample.py").write_text(
        'def youtube_export():\n    return "real_estate"\n',
        encoding="utf-8",
    )
    result = scan_domain_agnostic_naming(tmp_path, config)
    assert not result["passed"]
    tokens = {item["forbidden_token"] for item in result["violations"]}
    assert "youtube" in tokens


def test_no_em_dashes_in_repo_or_skill() -> None:
    em_dash = "\u2014"
    checked: list[Path] = []
    for rel in ("README.md", "pyproject.toml", ".github/workflows/ci.yml"):
        checked.append(REPO_ROOT / rel)
    for subdir in ("src", "config", "tests"):
        for item in (REPO_ROOT / subdir).rglob("*"):
            if item.is_file() and item.suffix in (".py", ".json", ".md"):
                checked.append(item)
    if SKILL_PATH.is_file():
        checked.append(SKILL_PATH)

    offenders = [str(p) for p in checked if em_dash in p.read_text(encoding="utf-8")]
    assert offenders == [], f"Em dashes found in: {offenders}"


def test_grid_ledger_blocks_unverified_promotion() -> None:
    config = load_config(REPO_ROOT / "config")
    ledger = GridLedger(
        lifecycle_order=config.ledger.lifecycle_order,
        entries=({"cell_id": "cell_draft", "stage": "evaluated", "evidence": "pending"},),
    )
    assert not ledger.can_promote("cell_draft")
    with pytest.raises(GridConfigError):
        ledger.require_promotable("cell_draft")
    assert config.ledger.can_promote(config.cell_id)


def test_grid_constraints_and_bounds_enforced(tmp_path: Path) -> None:
    grid_doc = json.loads((REPO_ROOT / "config" / "remix_grid.json").read_text(encoding="utf-8"))
    profiles_text = (REPO_ROOT / "config" / "platform_profiles.json").read_text(encoding="utf-8")
    grid_doc["cells"]["cell_balanced_local_v1"]["values"]["beat_hop_ms"] = 80
    grid_doc["cells"]["cell_balanced_local_v1"]["values"]["beat_window_ms"] = 40
    (tmp_path / "remix_grid.json").write_text(json.dumps(grid_doc), encoding="utf-8")
    (tmp_path / "platform_profiles.json").write_text(profiles_text, encoding="utf-8")
    with pytest.raises(GridConfigError, match="hop_lte_window"):
        load_config(tmp_path)


def test_propose_expanded_axis_on_boundary_hit() -> None:
    config = load_config(REPO_ROOT / "config")
    axis = config.axes["blur_luma_radius"]
    expanded = propose_expanded_axis(config, "blur_luma_radius", axis.high)
    assert expanded["expanded"] is True
    assert expanded["generation"] == config.generation + 1
    assert expanded["high"] > axis.high
