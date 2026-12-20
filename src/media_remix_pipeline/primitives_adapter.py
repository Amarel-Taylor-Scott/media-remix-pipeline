"""Optional media_primitives bridge for filter path escaping and audio chain checks."""

from __future__ import annotations

import importlib
from pathlib import Path
from typing import Any

from .composer import _escape_filter_path as _composer_escape_filter_path

_OPTIONAL_MODULE = "media_primitives"
_EXEMPT_ARESAMPLE_PREDECESSORS = frozenset({"loudnorm", "anullsrc", "aevalsrc", "sine"})


def _load_media_primitives() -> Any | None:
    try:
        return importlib.import_module(_OPTIONAL_MODULE)
    except ImportError:
        return None


def is_media_primitives_available() -> bool:
    """Return True when the optional media_primitives package can be imported."""
    return _load_media_primitives() is not None


def _apply_two_pass_escape(raw: str) -> str:
    if not raw or "\x00" in raw:
        raise ValueError("Filter path must be non-empty and contain no NUL bytes")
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


def fallback_escape_filter_path(path: str | Path, *, resolve: bool = True) -> str:
    """Apply the pipeline's standalone two-pass FFmpeg filtergraph path escaping."""
    if resolve:
        raw = str(Path(path).resolve())
        if not raw or "\x00" in raw:
            raise ValueError("Filter path must be non-empty and contain no NUL bytes")
        return _composer_escape_filter_path(path)
    return _apply_two_pass_escape(str(path))


def escape_filter_path(path: str | Path, *, resolve: bool = True) -> str:
    """Escape a filtergraph path via media_primitives when installed, else standalone fallback."""
    mp = _load_media_primitives()
    if mp is not None:
        return str(mp.escape_filter_path(path, resolve=resolve))
    return fallback_escape_filter_path(path, resolve=resolve)


def check_escape_parity(path: str | Path, *, resolve: bool = True) -> dict[str, Any]:
    """Compare standalone two-pass filter path escaping against media_primitives."""
    fallback_escaped = fallback_escape_filter_path(path, resolve=resolve)
    mp = _load_media_primitives()
    if mp is None:
        return {
            "available": False,
            "equal": None,
            "fallback_escaped": fallback_escaped,
            "primitives_escaped": None,
        }
    primitives_escaped = str(mp.escape_filter_path(path, resolve=resolve))
    return {
        "available": True,
        "equal": fallback_escaped == primitives_escaped,
        "fallback_escaped": fallback_escaped,
        "primitives_escaped": primitives_escaped,
    }


def _split_unescaped(text: str, delimiter: str) -> list[str]:
    parts: list[str] = []
    buf: list[str] = []
    in_single_quote = False
    escaped = False
    for ch in text:
        if escaped:
            buf.append(ch)
            escaped = False
            continue
        if ch == "\\" and not in_single_quote:
            buf.append(ch)
            escaped = True
            continue
        if ch == "'":
            in_single_quote = not in_single_quote
            buf.append(ch)
            continue
        if ch == delimiter and not in_single_quote:
            parts.append("".join(buf))
            buf = []
            continue
        buf.append(ch)
    parts.append("".join(buf))
    return parts


def _brackets_balanced(chain: str) -> bool:
    depth = 0
    in_single_quote = False
    escaped = False
    for ch in chain:
        if escaped:
            escaped = False
            continue
        if ch == "\\" and not in_single_quote:
            escaped = True
            continue
        if ch == "'":
            in_single_quote = not in_single_quote
            continue
        if not in_single_quote:
            if ch == "[":
                depth += 1
            elif ch == "]":
                depth -= 1
                if depth < 0:
                    return False
    return depth == 0 and not in_single_quote


def _strip_pad_labels(token: str) -> str:
    text = token.strip()
    while text.startswith("["):
        end = text.find("]")
        if end < 0:
            break
        text = text[end + 1 :].lstrip()
    while text.endswith("]"):
        start = text.rfind("[")
        if start < 0:
            break
        if start > 0 and text[start - 1] == "\\":
            break
        text = text[:start].rstrip()
    return text


def _extract_filter_name(token: str) -> str:
    body = _strip_pad_labels(token)
    if not body:
        return ""
    return body.split("=", 1)[0].strip().lower()


def _fallback_validate_filtergraph(
    graph: str,
    *,
    require_atrim_with_aresample: bool,
) -> dict[str, Any]:
    if not isinstance(graph, str) or not graph.strip():
        return {
            "valid": False,
            "chain_count": 0,
            "audio_chain_count": 0,
            "diagnostics": [
                {
                    "code": "ERR_EMPTY_GRAPH",
                    "severity": "error",
                    "message": "Filtergraph string must be non-empty.",
                    "chain_index": -1,
                    "detail": "",
                }
            ],
            "backend": "stdlib_fallback",
        }

    chains = [chunk.strip() for chunk in _split_unescaped(graph, ";") if chunk.strip()]
    if not chains:
        return {
            "valid": False,
            "chain_count": 0,
            "audio_chain_count": 0,
            "diagnostics": [
                {
                    "code": "ERR_EMPTY_GRAPH",
                    "severity": "error",
                    "message": "Filtergraph contains no active filter chains.",
                    "chain_index": -1,
                    "detail": "",
                }
            ],
            "backend": "stdlib_fallback",
        }

    diagnostics: list[dict[str, Any]] = []
    audio_chain_count = 0
    for idx, chain in enumerate(chains):
        if not _brackets_balanced(chain):
            diagnostics.append(
                {
                    "code": "ERR_UNBALANCED_BRACKETS",
                    "severity": "error",
                    "message": "Unbalanced unescaped brackets or unclosed quote in filter chain.",
                    "chain_index": idx,
                    "detail": chain,
                }
            )
        filters = [
            name
            for name in (_extract_filter_name(tok) for tok in _split_unescaped(chain, ","))
            if name
        ]
        has_atrim = "atrim" in filters
        has_aresample = "aresample" in filters
        if has_atrim or has_aresample:
            audio_chain_count += 1

        if has_atrim and has_aresample:
            if filters.index("aresample") < filters.index("atrim"):
                diagnostics.append(
                    {
                        "code": "ERR_ARESAMPLE_BEFORE_ATRIM",
                        "severity": "error",
                        "message": "aresample must appear after atrim so trim bounds apply in source timebase.",
                        "chain_index": idx,
                        "detail": ",".join(filters),
                    }
                )

        if has_atrim:
            after_atrim = filters[filters.index("atrim") + 1 :]
            if "asetpts" not in after_atrim:
                diagnostics.append(
                    {
                        "code": "ERR_ATRIM_MISSING_ASETPTS",
                        "severity": "error",
                        "message": "atrim must be followed by asetpts=PTS-STARTPTS in the same chain.",
                        "chain_index": idx,
                        "detail": ",".join(filters),
                    }
                )

        if has_aresample and not has_atrim:
            preceding = set(filters[: filters.index("aresample")])
            if not (preceding & _EXEMPT_ARESAMPLE_PREDECESSORS):
                if require_atrim_with_aresample:
                    diagnostics.append(
                        {
                            "code": "ERR_MISSING_ATRIM",
                            "severity": "error",
                            "message": "aresample requires a preceding atrim in this chain.",
                            "chain_index": idx,
                            "detail": ",".join(filters),
                        }
                    )
                else:
                    diagnostics.append(
                        {
                            "code": "WARN_ARESAMPLE_WITHOUT_ATRIM",
                            "severity": "warning",
                            "message": "aresample present without preceding atrim or exempt generator.",
                            "chain_index": idx,
                            "detail": ",".join(filters),
                        }
                    )

    has_error = any(item["severity"] == "error" for item in diagnostics)
    return {
        "valid": not has_error,
        "chain_count": len(chains),
        "audio_chain_count": audio_chain_count,
        "diagnostics": diagnostics,
        "backend": "stdlib_fallback",
    }


def validate_filtergraph_ordering(
    graph: str,
    *,
    require_atrim_with_aresample: bool = False,
) -> dict[str, Any]:
    """Validate bracket balance and atrim-before-aresample ordering on a filtergraph."""
    mp = _load_media_primitives()
    if mp is not None:
        result = mp.validate_filtergraph(
            graph,
            require_atrim_with_aresample=require_atrim_with_aresample,
        ).to_dict()
        result["backend"] = "media_primitives"
        return result
    return _fallback_validate_filtergraph(
        graph,
        require_atrim_with_aresample=require_atrim_with_aresample,
    )
