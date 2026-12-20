"""Environment doctor checking FFmpeg/FFprobe binaries, encoders, and filters."""

from __future__ import annotations

import re
import shutil
import subprocess
from typing import Any

from . import __version__
from .grid_runtime import RemixConfig

_ENCODER_LINE_PATTERN = re.compile(r"^\s*[VAS][.A-Z]+\s+([A-Za-z0-9_+-]+)\s+")
_FILTER_LINE_PATTERN = re.compile(r"^\s*[.A-Z]+\s+([A-Za-z0-9_]+)\s+[AVN|]+->[AVN|]+\b")


def _parse_names(output: str, pattern: re.Pattern[str]) -> set[str]:
    names: set[str] = set()
    for line in output.splitlines():
        match = pattern.match(line)
        if match:
            names.add(match.group(1))
    return names


def _run_probe_cmd(argv: list[str], timeout_sec: int) -> tuple[int, str, str]:
    try:
        proc = subprocess.run(argv, capture_output=True, timeout=timeout_sec, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        return -1, "", str(exc)
    stdout_text = proc.stdout.decode("utf-8", errors="replace")
    stderr_text = proc.stderr.decode("utf-8", errors="replace")
    return proc.returncode, stdout_text, stderr_text


def _binary_version(binary_path: str, timeout_sec: int) -> str | None:
    code, stdout_text, stderr_text = _run_probe_cmd([binary_path, "-version"], timeout_sec)
    if code != 0:
        return None
    combined = stdout_text.strip() or stderr_text.strip()
    if not combined:
        return None
    return combined.splitlines()[0].strip()


def run_doctor(config: RemixConfig) -> dict[str, Any]:
    """Inspect local FFmpeg/FFprobe binaries, required encoders, and filters."""
    timeout_sec = int(config.ffmpeg["ffprobe_timeout_sec"])
    required_binaries = [str(item) for item in config.ffmpeg["doctor_required_binaries"]]
    required_encoders = [str(item) for item in config.ffmpeg["doctor_required_encoders"]]
    required_filters = [str(item) for item in config.ffmpeg["doctor_required_filters"]]
    optional_filters = [str(item) for item in config.ffmpeg["doctor_optional_filters"]]

    binaries: dict[str, dict[str, Any]] = {}
    missing_required: list[str] = []
    warnings: list[str] = []

    for binary in required_binaries:
        found = shutil.which(binary)
        if found:
            binaries[binary] = {
                "available": True,
                "path": found,
                "version": _binary_version(found, timeout_sec),
            }
        else:
            binaries[binary] = {
                "available": False,
                "path": None,
                "version": None,
            }
            missing_required.append(f"binary:{binary}")

    available_encoders: set[str] = set()
    available_filters: set[str] = set()
    ffmpeg_path = binaries.get("ffmpeg", {}).get("path")
    if isinstance(ffmpeg_path, str) and ffmpeg_path:
        enc_code, enc_out, _ = _run_probe_cmd([ffmpeg_path, "-hide_banner", "-encoders"], timeout_sec)
        if enc_code == 0:
            available_encoders = _parse_names(enc_out, _ENCODER_LINE_PATTERN)
        else:
            warnings.append("Failed to query ffmpeg encoders via '-encoders'.")

        flt_code, flt_out, _ = _run_probe_cmd([ffmpeg_path, "-hide_banner", "-filters"], timeout_sec)
        if flt_code == 0:
            available_filters = _parse_names(flt_out, _FILTER_LINE_PATTERN)
        else:
            warnings.append("Failed to query ffmpeg filters via '-filters'.")

    req_enc_report: dict[str, dict[str, bool]] = {}
    for encoder in required_encoders:
        present = encoder in available_encoders
        req_enc_report[encoder] = {"available": present}
        if not present:
            missing_required.append(f"encoder:{encoder}")

    req_flt_report: dict[str, dict[str, bool]] = {}
    for flt in required_filters:
        present = flt in available_filters
        req_flt_report[flt] = {"available": present}
        if not present:
            missing_required.append(f"filter:{flt}")

    opt_flt_report: dict[str, dict[str, Any]] = {}
    for flt in optional_filters:
        present = flt in available_filters
        warning_msg: str | None = None
        if not present:
            warning_msg = (
                f"Optional filter '{flt}' is unavailable; caption burn-in requires a libass-enabled FFmpeg build."
            )
            warnings.append(warning_msg)
        opt_flt_report[flt] = {"available": present, "warning": warning_msg}

    return {
        "ok": len(missing_required) == 0,
        "pipeline_version": __version__,
        "binaries": binaries,
        "required_encoders": req_enc_report,
        "required_filters": req_flt_report,
        "optional_filters": opt_flt_report,
        "missing_required": missing_required,
        "warnings": warnings,
        "approval_required_before_post": True,
    }
