"""Mechanical AST numeric-literal and domain-agnostic naming conformance gates."""

from __future__ import annotations

import ast
import json
from pathlib import Path
import re
from typing import Any

from .grid_runtime import RemixConfig

ALLOWED_NUMERIC_IDENTITIES = frozenset({0, 1, -1, 0.0, 1.0})
IDENTIFIER_TOKEN_PATTERN = re.compile(r"[A-Za-z0-9]+")


def _extract_tokens(text: str) -> list[str]:
    lowered = text.lower()
    raw_parts = IDENTIFIER_TOKEN_PATTERN.findall(lowered)
    tokens: list[str] = []
    for part in raw_parts:
        tokens.append(part)
    # Also retain camelCase split parts
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", text)
    for part in IDENTIFIER_TOKEN_PATTERN.findall(spaced.lower()):
        if part not in tokens:
            tokens.append(part)
    return tokens


def scan_zero_hardcoded_values(src_root: str | Path) -> dict[str, Any]:
    """Scan Python modules under src_root for disallowed numeric literals."""
    root = Path(src_root)
    violations: list[dict[str, Any]] = []
    scanned_files: list[str] = []

    for py_file in sorted(root.rglob("*.py")):
        scanned_files.append(str(py_file))
        source = py_file.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant):
                val = node.value
                if isinstance(val, bool):
                    continue
                if isinstance(val, complex):
                    violations.append(
                        {
                            "file": str(py_file),
                            "line": getattr(node, "lineno", 0),
                            "col": getattr(node, "col_offset", 0),
                            "value": repr(val),
                            "kind": "complex_literal",
                        }
                    )
                    continue
                if isinstance(val, (int, float)) and val not in ALLOWED_NUMERIC_IDENTITIES:
                    violations.append(
                        {
                            "file": str(py_file),
                            "line": getattr(node, "lineno", 0),
                            "col": getattr(node, "col_offset", 0),
                            "value": repr(val),
                            "kind": "magic_numeric_literal",
                        }
                    )

    return {
        "gate": "zero_hardcoded_values_ast",
        "passed": len(violations) == 0,
        "scanned_files": scanned_files,
        "violation_count": len(violations),
        "violations": violations,
    }


def _check_name_against_forbidden(
    label: str,
    forbidden: set[str],
    location: str,
    violations: list[dict[str, Any]],
) -> None:
    lowered = label.lower()
    tokens = set(_extract_tokens(label))
    for banned in sorted(forbidden):
        if "_" in banned:
            if banned in lowered:
                violations.append(
                    {
                        "location": location,
                        "identifier": label,
                        "forbidden_token": banned,
                    }
                )
        elif banned in tokens:
            violations.append(
                {
                    "location": location,
                    "identifier": label,
                    "forbidden_token": banned,
                }
            )


def scan_domain_agnostic_naming(
    repo_root: str | Path,
    config: RemixConfig,
) -> dict[str, Any]:
    """Check filenames, JSON schema/profile IDs, and Python AST names and strings."""
    root = Path(repo_root)
    brand_tokens = {str(t).lower() for t in config.governance.get("forbidden_brand_tokens", ())}
    domain_tokens = {str(t).lower() for t in config.governance.get("forbidden_domain_tokens", ())}
    all_forbidden = brand_tokens | domain_tokens
    violations: list[dict[str, Any]] = []
    scanned_paths: list[str] = []

    for subdir in ("src", "config", "tests"):
        base = root / subdir
        if not base.exists():
            continue
        for item in sorted(base.rglob("*")):
            if "__pycache__" in item.parts or item.suffix == ".pyc":
                continue
            rel = str(item.relative_to(root))
            scanned_paths.append(rel)
            _check_name_against_forbidden(item.stem, all_forbidden, f"path:{rel}", violations)

            if item.suffix == ".py":
                tree = ast.parse(item.read_text(encoding="utf-8"), filename=rel)
                for node in ast.walk(tree):
                    if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                        _check_name_against_forbidden(
                            node.name,
                            all_forbidden,
                            f"symbol:{rel}:{node.lineno}",
                            violations,
                        )
                    if subdir == "src" and isinstance(node, ast.Constant) and isinstance(node.value, str):
                        _check_name_against_forbidden(
                            node.value,
                            brand_tokens,
                            f"src_string:{rel}:{getattr(node, 'lineno', 0)}",
                            violations,
                        )
            elif item.suffix == ".json":
                doc = json.loads(item.read_text(encoding="utf-8"))
                if isinstance(doc, dict):
                    schema_id = doc.get("schema_id")
                    if isinstance(schema_id, str):
                        _check_name_against_forbidden(
                            schema_id,
                            all_forbidden,
                            f"schema_id:{rel}",
                            violations,
                        )
                    profiles_map = doc.get("profiles")
                    if isinstance(profiles_map, dict):
                        for pid in profiles_map:
                            _check_name_against_forbidden(
                                str(pid),
                                all_forbidden,
                                f"profile_id:{rel}",
                                violations,
                            )

    return {
        "gate": "domain_agnostic_naming",
        "passed": len(violations) == 0,
        "scanned_count": len(scanned_paths),
        "violation_count": len(violations),
        "violations": violations,
    }


def run_all_gates(repo_root: str | Path, config: RemixConfig) -> dict[str, Any]:
    """Run both mechanical conformance gates and return combined status."""
    root = Path(repo_root)
    ast_report = scan_zero_hardcoded_values(root / "src")
    naming_report = scan_domain_agnostic_naming(root, config)
    return {
        "passed": ast_report["passed"] and naming_report["passed"],
        "gates": [ast_report, naming_report],
    }
