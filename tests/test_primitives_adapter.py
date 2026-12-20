"""Standalone and live-parity tests for the optional media_primitives adapter."""

from __future__ import annotations

import importlib
from pathlib import Path
from typing import Any

import pytest

from media_remix_pipeline.composer import _escape_filter_path, build_ffmpeg_plan
from media_remix_pipeline.grid_runtime import load_config
from media_remix_pipeline.manifest import manifest_from_dict
from media_remix_pipeline.primitives_adapter import (
    check_escape_parity,
    escape_filter_path,
    fallback_escape_filter_path,
    is_media_primitives_available,
    validate_filtergraph_ordering,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
SIBLING_MEDIA_PRIMITIVES_SRC = REPO_ROOT.parent / "media-primitives" / "src"

VALID_GRAPH = "[0:a]atrim=start=0:end=2,asetpts=PTS-STARTPTS,aresample=48000[a_out]"
SWAPPED_GRAPH = "[0:a]aresample=48000,atrim=start=0:end=2,asetpts=PTS-STARTPTS[a_out]"
MISSING_ASETPTS_GRAPH = "[0:a]atrim=start=0:end=2,aresample=48000[a_out]"
NO_ATRIM_GRAPH = "[0:a]aresample=48000[a_out]"
UNBALANCED_GRAPH = "[0:a]atrim=start=0:end=2,asetpts=PTS-STARTPTS[a_out"


def _block_media_primitives(monkeypatch: pytest.MonkeyPatch) -> None:
    real_import = importlib.import_module

    def _guarded(name: str, package: str | None = None) -> Any:
        if name == "media_primitives" or name.startswith("media_primitives."):
            raise ModuleNotFoundError("No module named 'media_primitives'")
        return real_import(name, package)

    monkeypatch.setattr(importlib, "import_module", _guarded)


def test_standalone_fallback_without_media_primitives(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _block_media_primitives(monkeypatch)
    assert is_media_primitives_available() is False

    tricky_path = tmp_path / "it's,test[1];a:b.ass"
    assert escape_filter_path(tricky_path) == _escape_filter_path(tricky_path)
    assert fallback_escape_filter_path(tricky_path) == _escape_filter_path(tricky_path)

    parity = check_escape_parity(tricky_path)
    assert parity["available"] is False
    assert parity["equal"] is None
    assert parity["primitives_escaped"] is None
    assert parity["fallback_escaped"] == _escape_filter_path(tricky_path)

    with pytest.raises(ValueError):
        fallback_escape_filter_path("bad\x00path.ass", resolve=False)

    ok_res = validate_filtergraph_ordering(VALID_GRAPH, require_atrim_with_aresample=True)
    assert ok_res["backend"] == "stdlib_fallback"
    assert ok_res["valid"] is True
    assert ok_res["audio_chain_count"] == 1

    swapped = validate_filtergraph_ordering(SWAPPED_GRAPH)
    assert swapped["valid"] is False
    assert {d["code"] for d in swapped["diagnostics"]} == {"ERR_ARESAMPLE_BEFORE_ATRIM"}

    missing_asetpts = validate_filtergraph_ordering(MISSING_ASETPTS_GRAPH)
    assert missing_asetpts["valid"] is False
    assert {d["code"] for d in missing_asetpts["diagnostics"]} == {"ERR_ATRIM_MISSING_ASETPTS"}

    no_atrim_warn = validate_filtergraph_ordering(NO_ATRIM_GRAPH, require_atrim_with_aresample=False)
    assert no_atrim_warn["valid"] is True
    assert {d["code"] for d in no_atrim_warn["diagnostics"]} == {"WARN_ARESAMPLE_WITHOUT_ATRIM"}

    no_atrim_err = validate_filtergraph_ordering(NO_ATRIM_GRAPH, require_atrim_with_aresample=True)
    assert no_atrim_err["valid"] is False
    assert {d["code"] for d in no_atrim_err["diagnostics"]} == {"ERR_MISSING_ATRIM"}

    unbalanced = validate_filtergraph_ordering(UNBALANCED_GRAPH)
    assert unbalanced["valid"] is False
    assert "ERR_UNBALANCED_BRACKETS" in {d["code"] for d in unbalanced["diagnostics"]}

    empty = validate_filtergraph_ordering("   ")
    assert empty["valid"] is False
    assert {d["code"] for d in empty["diagnostics"]} == {"ERR_EMPTY_GRAPH"}


def test_live_parity_with_media_primitives(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    if not SIBLING_MEDIA_PRIMITIVES_SRC.is_dir():
        pytest.skip("Sibling media-primitives checkout not present in isolated environment")
    monkeypatch.syspath_prepend(str(SIBLING_MEDIA_PRIMITIVES_SRC))
    mp = importlib.import_module("media_primitives")

    assert is_media_primitives_available() is True

    test_paths = [
        tmp_path / "it's,test[1];a:b.ass",
        tmp_path / "dir_with space" / "sub:name,v[2];end.ass",
    ]
    for path in test_paths:
        parity = check_escape_parity(path)
        assert parity["available"] is True
        assert parity["equal"] is True
        assert escape_filter_path(path) == mp.escape_filter_path(path)

    for raw_graph, require_flag in (
        (VALID_GRAPH, True),
        (SWAPPED_GRAPH, False),
        (MISSING_ASETPTS_GRAPH, False),
        (NO_ATRIM_GRAPH, False),
        (NO_ATRIM_GRAPH, True),
        (UNBALANCED_GRAPH, False),
        ("   ", False),
    ):
        adapter_res = validate_filtergraph_ordering(
            raw_graph,
            require_atrim_with_aresample=require_flag,
        )
        direct_res = mp.validate_filtergraph(
            raw_graph,
            require_atrim_with_aresample=require_flag,
        ).to_dict()
        assert adapter_res["backend"] == "media_primitives"
        assert adapter_res["valid"] == direct_res["valid"]
        assert adapter_res["chain_count"] == direct_res["chain_count"]
        assert adapter_res["audio_chain_count"] == direct_res["audio_chain_count"]
        assert [d["code"] for d in adapter_res["diagnostics"]] == [
            d["code"] for d in direct_res["diagnostics"]
        ]

    # Also validate a real filtergraph generated by build_ffmpeg_plan.
    config = load_config(REPO_ROOT / "config")
    manifest = manifest_from_dict(
        {
            "manifest_id": "parity_smoke",
            "title": "Parity Smoke Test",
            "profile_id": "compact_preview_9x16",
            "commercial_intent": False,
            "derivative_intent": True,
            "burn_captions": True,
            "normalize_loudness": False,
            "caption_fallback_text": "hello world",
            "clips": [
                {
                    "clip_id": "c1",
                    "path": str(tmp_path / "clip.mp4"),
                    "in_sec": 0.0,
                    "out_sec": 2.0,
                    "rights_id": "r1",
                    "has_audio": True,
                }
            ],
            "rights_records": [
                {
                    "rights_id": "r1",
                    "license_type": "cc0_1_0",
                    "status": "approved",
                    "commercial_use_allowed": True,
                    "derivatives_allowed": True,
                    "attribution_required": False,
                    "attribution_text": "",
                    "creator": "Synthetic Generator",
                }
            ],
        }
    )
    plan = build_ffmpeg_plan(
        manifest,
        tmp_path / "out,it's[1];a:b.mp4",
        config,
        probe_inputs=False,
        enforce_disk_guard=False,
    )
    plan_check = validate_filtergraph_ordering(
        plan["filter_complex"],
        require_atrim_with_aresample=True,
    )
    assert plan_check["valid"] is True, plan_check
