"""Configuration Settings Grid loader, bounds clamping, and lifecycle ledger."""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
from typing import Any

DEFAULT_CONFIG_ENV_VAR = "MEDIA_REMIX_CONFIG_DIR"
GRID_FILENAME = "remix_grid.json"
PROFILES_FILENAME = "platform_profiles.json"
GRID_LEVEL_INDEX = 1


class GridConfigError(ValueError):
    """Raised when configuration grid or profile validation fails."""


@dataclass(frozen=True)
class ParameterBounds:
    """Declarative bounds for a single NodeGrid parameter axis."""

    axis_name: str
    kind: str
    default: Any
    choices: tuple[Any, ...] = ()
    low: float | int | None = None
    high: float | int | None = None
    step: float | int | None = None

    def clamp_and_validate(self, value: Any) -> Any:
        """Validate value against axis kind and bounds."""
        if self.kind == "boolean":
            if not isinstance(value, bool):
                raise GridConfigError(f"Axis {self.axis_name} requires a boolean value.")
            return value
        if self.kind == "choice":
            if value not in self.choices:
                raise GridConfigError(
                    f"Axis {self.axis_name} value {value!r} not in choices {list(self.choices)!r}."
                )
            return value
        if self.kind == "integer_range":
            if isinstance(value, bool) or not isinstance(value, int):
                raise GridConfigError(f"Axis {self.axis_name} requires an integer value.")
            assert self.low is not None and self.high is not None
            if value < self.low or value > self.high:
                raise GridConfigError(
                    f"Axis {self.axis_name} value {value} outside [{self.low}, {self.high}]."
                )
            return value
        if self.kind == "float_range":
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise GridConfigError(f"Axis {self.axis_name} requires a numeric value.")
            fval = float(value)
            assert self.low is not None and self.high is not None
            if fval < float(self.low) or fval > float(self.high):
                raise GridConfigError(
                    f"Axis {self.axis_name} value {fval} outside [{self.low}, {self.high}]."
                )
            return fval
        raise GridConfigError(f"Unsupported axis kind {self.kind!r} for {self.axis_name}.")


@dataclass(frozen=True)
class SafeZone:
    """Normalized edge margins describing the usable canvas region."""

    top_margin_ratio: float
    bottom_margin_ratio: float
    left_margin_ratio: float
    right_margin_ratio: float


@dataclass(frozen=True)
class VerticalBand:
    """Normalized vertical span measured from top edge [0.0, 1.0]."""

    top_ratio: float
    bottom_ratio: float


@dataclass(frozen=True)
class CaptionBand:
    """Normalized rectangular caption band measured from top-left [0.0, 1.0]."""

    top_ratio: float
    bottom_ratio: float
    left_ratio: float
    right_ratio: float


@dataclass(frozen=True)
class DeliveryProfile:
    """Aspect, timing, safe-zone, loudness, and encoding profile."""

    profile_id: str
    label: str
    width: int
    height: int
    aspect_ratio_num: int
    aspect_ratio_den: int
    fps: float
    min_duration_sec: float
    max_duration_sec: float
    safe_zone: SafeZone
    primary_subject_band: VerticalBand
    caption_band: CaptionBand
    loudness_target_lufs: float
    loudness_tolerance_lu: float
    true_peak_max_dbtp: float
    lra_target_lu: float
    video_crf: int
    audio_bitrate_kbps: int
    video_codec: str
    audio_codec: str
    pix_fmt: str
    default_reframe_mode: str
    allowed_reframe_modes: tuple[str, ...]


@dataclass(frozen=True)
class GridLedger:
    """Tracks configuration cell lifecycle stages and blocks unverified promotion."""

    lifecycle_order: tuple[str, ...]
    entries: tuple[dict[str, str], ...]

    def highest_stage(self, cell_id: str) -> str | None:
        """Return the furthest recorded lifecycle stage for cell_id."""
        order_index = {name: idx for idx, name in enumerate(self.lifecycle_order)}
        best_idx = -1
        best_stage: str | None = None
        for entry in self.entries:
            if entry.get("cell_id") != cell_id:
                continue
            stage = entry.get("stage", "")
            idx = order_index.get(stage, -1)
            if idx > best_idx:
                best_idx = idx
                best_stage = stage
        return best_stage

    def can_promote(self, cell_id: str) -> bool:
        """Only allow promotion once a cell has reached verified or promoted."""
        stage = self.highest_stage(cell_id)
        if stage is None or "verified" not in self.lifecycle_order:
            return False
        order_index = {name: idx for idx, name in enumerate(self.lifecycle_order)}
        return order_index.get(stage, -1) >= order_index["verified"]

    def require_promotable(self, cell_id: str) -> None:
        """Raise GridConfigError if cell_id lacks verified evidence."""
        if not self.can_promote(cell_id):
            raise GridConfigError(
                f"Grid cell {cell_id!r} cannot be promoted before reaching verified stage."
            )


@dataclass(frozen=True)
class RemixConfig:
    """Resolved grid cell, primitives dictionary, and delivery profiles."""

    schema_id: str
    generation: int
    cell_id: str
    cell_values: dict[str, Any]
    axes: dict[str, ParameterBounds]
    constraints: tuple[dict[str, str], ...]
    ledger: GridLedger
    primitives: dict[str, dict[str, Any]]
    profiles: dict[str, DeliveryProfile]
    default_profile_id: str

    @property
    def math(self) -> dict[str, Any]:
        return self.primitives["math"]

    @property
    def audio(self) -> dict[str, Any]:
        return self.primitives["audio"]

    @property
    def broll(self) -> dict[str, Any]:
        return self.primitives["broll"]

    @property
    def captions(self) -> dict[str, Any]:
        return self.primitives["captions"]

    @property
    def reframe(self) -> dict[str, Any]:
        return self.primitives["reframe"]

    @property
    def ffmpeg(self) -> dict[str, Any]:
        return self.primitives["ffmpeg"]

    @property
    def rights(self) -> dict[str, Any]:
        return self.primitives["rights"]

    @property
    def governance(self) -> dict[str, Any]:
        return self.primitives["governance"]

    def get_profile(self, profile_id: str | None = None) -> DeliveryProfile:
        """Fetch a delivery profile by ID or return the configured default."""
        chosen = profile_id if profile_id else self.default_profile_id
        if chosen not in self.profiles:
            raise GridConfigError(f"Unknown delivery profile {chosen!r}.")
        return self.profiles[chosen]


def resolve_config_dir(config_dir: str | Path | None = None) -> Path:
    """Resolve configuration directory from explicit path, env var, or repo root."""
    if config_dir is not None:
        return Path(config_dir).resolve()
    env_val = os.environ.get(DEFAULT_CONFIG_ENV_VAR)
    if env_val:
        return Path(env_val).resolve()
    package_dir = Path(__file__).resolve().parent
    pkg_candidate = package_dir / "config"
    if (pkg_candidate / GRID_FILENAME).is_file():
        return pkg_candidate
    src_dir = package_dir.parent
    repo_root = src_dir.parent
    return repo_root / "config"


def _load_json_dict(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise GridConfigError(f"Missing configuration file: {path}")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise GridConfigError(f"Configuration file {path} must contain a JSON object.")
    return data


def _build_axes(raw_axes: dict[str, Any]) -> dict[str, ParameterBounds]:
    axes: dict[str, ParameterBounds] = {}
    for axis_name, spec in raw_axes.items():
        if not isinstance(spec, dict):
            raise GridConfigError(f"Axis spec for {axis_name!r} must be an object.")
        axes[axis_name] = ParameterBounds(
            axis_name=axis_name,
            kind=str(spec["kind"]),
            default=spec.get("default"),
            choices=tuple(spec.get("choices", ())),
            low=spec.get("low"),
            high=spec.get("high"),
            step=spec.get("step"),
        )
    return axes


def _check_constraints(
    values: dict[str, Any],
    constraints: tuple[dict[str, str], ...],
) -> None:
    for item in constraints:
        left_key = item["left"]
        right_key = item["right"]
        op = item["op"]
        left_val = values[left_key]
        right_val = values[right_key]
        ok = True
        if op == "lte":
            ok = left_val <= right_val
        elif op == "lt":
            ok = left_val < right_val
        elif op == "gte":
            ok = left_val >= right_val
        elif op == "gt":
            ok = left_val > right_val
        else:
            raise GridConfigError(f"Unsupported constraint operator {op!r}.")
        if not ok:
            raise GridConfigError(
                f"Constraint {item.get('id', '')} failed: {left_key}={left_val} {op} {right_key}={right_val}."
            )


def _validate_profile(profile: DeliveryProfile, primitives: dict[str, dict[str, Any]]) -> None:
    even_divisor = int(primitives["math"]["even_divisor"])
    min_dim = int(primitives["reframe"]["min_dimension_px"])
    max_dim = int(primitives["reframe"]["max_dimension_px"])
    eps = float(primitives["reframe"]["safe_zone_epsilon"])

    if profile.width < min_dim or profile.width > max_dim:
        raise GridConfigError(f"Profile {profile.profile_id} width {profile.width} out of range.")
    if profile.height < min_dim or profile.height > max_dim:
        raise GridConfigError(f"Profile {profile.profile_id} height {profile.height} out of range.")
    if profile.width % even_divisor != 0 or profile.height % even_divisor != 0:
        raise GridConfigError(
            f"Profile {profile.profile_id} dimensions must be divisible by {even_divisor}."
        )
    if profile.fps <= 0.0:
        raise GridConfigError(f"Profile {profile.profile_id} fps must be positive.")
    if profile.min_duration_sec < 0.0 or profile.max_duration_sec < profile.min_duration_sec:
        raise GridConfigError(f"Profile {profile.profile_id} duration bounds invalid.")
    if profile.default_reframe_mode not in profile.allowed_reframe_modes:
        raise GridConfigError(
            f"Profile {profile.profile_id} default_reframe_mode not in allowed_reframe_modes."
        )

    sz = profile.safe_zone
    usable_top = sz.top_margin_ratio
    usable_bottom = 1.0 - sz.bottom_margin_ratio
    usable_left = sz.left_margin_ratio
    usable_right = 1.0 - sz.right_margin_ratio
    if usable_top >= usable_bottom or usable_left >= usable_right:
        raise GridConfigError(f"Profile {profile.profile_id} safe_zone leaves no usable canvas.")

    pb = profile.primary_subject_band
    cb = profile.caption_band
    if pb.top_ratio < usable_top - eps or pb.bottom_ratio > usable_bottom + eps:
        raise GridConfigError(f"Profile {profile.profile_id} primary_subject_band outside safe_zone.")
    if pb.top_ratio >= pb.bottom_ratio:
        raise GridConfigError(f"Profile {profile.profile_id} primary_subject_band inverted.")
    if cb.top_ratio < usable_top - eps or cb.bottom_ratio > usable_bottom + eps:
        raise GridConfigError(f"Profile {profile.profile_id} caption_band outside vertical safe_zone.")
    if cb.left_ratio < usable_left - eps or cb.right_ratio > usable_right + eps:
        raise GridConfigError(f"Profile {profile.profile_id} caption_band outside horizontal safe_zone.")
    if cb.top_ratio >= cb.bottom_ratio or cb.left_ratio >= cb.right_ratio:
        raise GridConfigError(f"Profile {profile.profile_id} caption_band inverted.")
    if cb.top_ratio < pb.bottom_ratio - eps:
        raise GridConfigError(
            f"Profile {profile.profile_id} caption_band overlaps primary_subject_band."
        )


def _load_profiles(
    raw_profiles_doc: dict[str, Any],
    primitives: dict[str, dict[str, Any]],
) -> tuple[str, dict[str, DeliveryProfile]]:
    default_id = str(raw_profiles_doc["default_profile_id"])
    raw_map = raw_profiles_doc["profiles"]
    if not isinstance(raw_map, dict) or len(raw_map) == 0:
        raise GridConfigError("platform_profiles.json must define at least one profile.")

    profiles: dict[str, DeliveryProfile] = {}
    for pid, spec in raw_map.items():
        sz_raw = spec["safe_zone"]
        pb_raw = spec["primary_subject_band"]
        cb_raw = spec["caption_band"]
        profile = DeliveryProfile(
            profile_id=str(spec["profile_id"]),
            label=str(spec["label"]),
            width=int(spec["width"]),
            height=int(spec["height"]),
            aspect_ratio_num=int(spec["aspect_ratio_num"]),
            aspect_ratio_den=int(spec["aspect_ratio_den"]),
            fps=float(spec["fps"]),
            min_duration_sec=float(spec["min_duration_sec"]),
            max_duration_sec=float(spec["max_duration_sec"]),
            safe_zone=SafeZone(
                top_margin_ratio=float(sz_raw["top_margin_ratio"]),
                bottom_margin_ratio=float(sz_raw["bottom_margin_ratio"]),
                left_margin_ratio=float(sz_raw["left_margin_ratio"]),
                right_margin_ratio=float(sz_raw["right_margin_ratio"]),
            ),
            primary_subject_band=VerticalBand(
                top_ratio=float(pb_raw["top_ratio"]),
                bottom_ratio=float(pb_raw["bottom_ratio"]),
            ),
            caption_band=CaptionBand(
                top_ratio=float(cb_raw["top_ratio"]),
                bottom_ratio=float(cb_raw["bottom_ratio"]),
                left_ratio=float(cb_raw["left_ratio"]),
                right_ratio=float(cb_raw["right_ratio"]),
            ),
            loudness_target_lufs=float(spec["loudness_target_lufs"]),
            loudness_tolerance_lu=float(spec["loudness_tolerance_lu"]),
            true_peak_max_dbtp=float(spec["true_peak_max_dbtp"]),
            lra_target_lu=float(spec["lra_target_lu"]),
            video_crf=int(spec["video_crf"]),
            audio_bitrate_kbps=int(spec["audio_bitrate_kbps"]),
            video_codec=str(spec["video_codec"]),
            audio_codec=str(spec["audio_codec"]),
            pix_fmt=str(spec["pix_fmt"]),
            default_reframe_mode=str(spec["default_reframe_mode"]),
            allowed_reframe_modes=tuple(str(item) for item in spec["allowed_reframe_modes"]),
        )
        if pid != profile.profile_id:
            raise GridConfigError(f"Profile key {pid!r} does not match profile_id {profile.profile_id!r}.")
        _validate_profile(profile, primitives)
        profiles[pid] = profile

    if default_id not in profiles:
        raise GridConfigError(f"Default profile {default_id!r} missing from profiles map.")
    return default_id, profiles


def load_config(
    config_dir: str | Path | None = None,
    cell_id: str | None = None,
) -> RemixConfig:
    """Load, validate, and resolve the active Configuration Settings Grid cell and profiles."""
    resolved_dir = resolve_config_dir(config_dir)
    grid_doc = _load_json_dict(resolved_dir / GRID_FILENAME)
    profiles_doc = _load_json_dict(resolved_dir / PROFILES_FILENAME)

    axes = _build_axes(grid_doc["axes"])
    constraints = tuple(grid_doc.get("constraints", ()))
    ledger = GridLedger(
        lifecycle_order=tuple(str(item) for item in grid_doc["lifecycle_order"]),
        entries=tuple(dict(item) for item in grid_doc.get("ledger", ())),
    )
    cells = grid_doc["cells"]
    chosen_cell_id = cell_id if cell_id else str(grid_doc["active_cell_id"])
    if chosen_cell_id not in cells:
        raise GridConfigError(f"Unknown grid cell {chosen_cell_id!r}.")

    raw_values = cells[chosen_cell_id]["values"]
    resolved_values: dict[str, Any] = {}
    for axis_name, bounds in axes.items():
        candidate = raw_values.get(axis_name, bounds.default)
        resolved_values[axis_name] = bounds.clamp_and_validate(candidate)
    _check_constraints(resolved_values, constraints)

    primitives = grid_doc["primitives"]
    default_profile_id, profiles = _load_profiles(profiles_doc, primitives)

    return RemixConfig(
        schema_id=str(grid_doc["schema_id"]),
        generation=int(grid_doc["generation"]),
        cell_id=chosen_cell_id,
        cell_values=resolved_values,
        axes=axes,
        constraints=constraints,
        ledger=ledger,
        primitives=primitives,
        profiles=profiles,
        default_profile_id=default_profile_id,
    )


def propose_expanded_axis(
    config: RemixConfig,
    axis_name: str,
    observed_optimum: float | int,
) -> dict[str, Any]:
    """Emit a next-generation axis spec when empirical optima saturate a bound."""
    if axis_name not in config.axes:
        raise GridConfigError(f"Unknown axis {axis_name!r}.")
    bounds = config.axes[axis_name]
    if bounds.kind not in ("integer_range", "float_range"):
        return {
            "expanded": False,
            "generation": config.generation,
            "axis_name": axis_name,
            "reason": "non_numeric_axis",
        }
    assert bounds.low is not None and bounds.high is not None
    step = bounds.step if bounds.step is not None else 1
    new_low = bounds.low
    new_high = bounds.high
    expanded = False
    if observed_optimum <= bounds.low:
        candidate = bounds.low - step
        new_low = max(0, candidate) if bounds.low >= 0 else candidate
        expanded = new_low != bounds.low
    elif observed_optimum >= bounds.high:
        new_high = bounds.high + step
        expanded = True
    return {
        "expanded": expanded,
        "generation": config.generation + (GRID_LEVEL_INDEX if expanded else 0),
        "axis_name": axis_name,
        "low": new_low,
        "high": new_high,
        "step": step,
        "observed_optimum": observed_optimum,
    }
