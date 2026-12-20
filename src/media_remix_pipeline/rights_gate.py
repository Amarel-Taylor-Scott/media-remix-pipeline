"""Fail-closed rights, license, commercial, derivative, and attribution gate."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Any

from .grid_runtime import RemixConfig
from .manifest import RemixManifest, RightsRecord


class RightsGateError(PermissionError):
    """Raised when rights verification fails closed."""


class RightsGateBypassForbiddenError(RightsGateError):
    """Raised when any caller or manifest attempts to silently bypass rights gating."""


@dataclass(frozen=True)
class RightsViolation:
    """Single fail-closed rights gate violation."""

    clip_id: str
    rights_id: str
    code: str
    message: str

    def to_dict(self) -> dict[str, str]:
        return {
            "clip_id": self.clip_id,
            "rights_id": self.rights_id,
            "code": self.code,
            "message": self.message,
        }


@dataclass(frozen=True)
class RightsReport:
    """Structured result of checking every clip referenced by a manifest."""

    passed: bool
    checked_clip_ids: tuple[str, ...]
    approval_count: int
    violations: tuple[RightsViolation, ...]
    required_attributions: tuple[dict[str, str], ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "checked_clip_ids": list(self.checked_clip_ids),
            "approval_count": self.approval_count,
            "violation_count": len(self.violations),
            "violations": [item.to_dict() for item in self.violations],
            "required_attributions": list(self.required_attributions),
        }


def _reject_bypass_attempts(
    manifest: RemixManifest,
    config: RemixConfig,
    extra_flags: dict[str, Any] | None,
) -> None:
    forbidden_keys = {str(k).lower() for k in config.rights.get("forbidden_bypass_keys", ())}
    for source_name, mapping in (("manifest", manifest.raw_flags), ("options", extra_flags)):
        if not mapping:
            continue
        for key, value in mapping.items():
            if str(key).lower() in forbidden_keys and bool(value):
                raise RightsGateBypassForbiddenError(
                    f"Silent rights-gate bypass is forbidden ({source_name} key {key!r})."
                )


def _parse_iso_date(value: str) -> date | None:
    cleaned = value.strip()
    if not cleaned:
        return None
    if "T" in cleaned:
        return datetime.fromisoformat(cleaned.replace("Z", "+00:00")).date()
    return date.fromisoformat(cleaned)


def _check_single_record(
    clip_id: str,
    rights_id: str,
    record: RightsRecord,
    manifest: RemixManifest,
    allowed_statuses: set[str],
    forbidden_licenses: set[str],
    as_of: date,
) -> list[RightsViolation]:
    violations: list[RightsViolation] = []
    license_key = record.license_type.strip().lower()

    if not license_key or license_key in forbidden_licenses:
        violations.append(
            RightsViolation(
                clip_id=clip_id,
                rights_id=rights_id,
                code="invalid_license_type",
                message=f"License type {record.license_type!r} is missing or disallowed.",
            )
        )
    if record.status not in allowed_statuses:
        violations.append(
            RightsViolation(
                clip_id=clip_id,
                rights_id=rights_id,
                code="status_not_approved",
                message=f"Rights status {record.status!r} is not approved.",
            )
        )
    if record.drm_protected:
        violations.append(
            RightsViolation(
                clip_id=clip_id,
                rights_id=rights_id,
                code="drm_protected_source",
                message="DRM-protected sources are rejected; no bypass is permitted.",
            )
        )
    if manifest.commercial_intent and not record.commercial_use_allowed:
        violations.append(
            RightsViolation(
                clip_id=clip_id,
                rights_id=rights_id,
                code="commercial_use_disallowed",
                message="Commercial use is not permitted by this rights record.",
            )
        )
    if manifest.derivative_intent and not record.derivatives_allowed:
        violations.append(
            RightsViolation(
                clip_id=clip_id,
                rights_id=rights_id,
                code="derivatives_disallowed",
                message="Derivative remixing is not permitted by this rights record.",
            )
        )
    if record.attribution_required:
        if not record.attribution_text.strip():
            violations.append(
                RightsViolation(
                    clip_id=clip_id,
                    rights_id=rights_id,
                    code="missing_attribution_text",
                    message="Attribution is required but attribution_text is empty.",
                )
            )
        if not record.creator.strip():
            violations.append(
                RightsViolation(
                    clip_id=clip_id,
                    rights_id=rights_id,
                    code="missing_creator",
                    message="Attribution is required but creator is empty.",
                )
            )
    if record.expires_at.strip():
        try:
            expiry = _parse_iso_date(record.expires_at)
        except ValueError:
            violations.append(
                RightsViolation(
                    clip_id=clip_id,
                    rights_id=rights_id,
                    code="invalid_expiry_date",
                    message=f"Invalid expires_at date: {record.expires_at!r}.",
                )
            )
        else:
            if expiry is not None and expiry < as_of:
                violations.append(
                    RightsViolation(
                        clip_id=clip_id,
                        rights_id=rights_id,
                        code="rights_expired",
                        message=f"Rights expired on {expiry.isoformat()}.",
                    )
                )
    return violations


def evaluate_rights(
    manifest: RemixManifest,
    config: RemixConfig,
    as_of_iso: str | None = None,
    extra_flags: dict[str, Any] | None = None,
) -> RightsReport:
    """Evaluate all clips in manifest against strict fail-closed rights rules."""
    _reject_bypass_attempts(manifest, config, extra_flags)

    allowed_statuses = {str(s).lower() for s in config.rights.get("allowed_statuses", ())}
    forbidden_licenses = {str(s).lower() for s in config.rights.get("forbidden_license_tokens", ())}
    as_of = _parse_iso_date(as_of_iso) if as_of_iso else datetime.now(timezone.utc).date()
    assert as_of is not None

    all_clips = manifest.all_clips()
    if len(all_clips) == 0:
        return RightsReport(
            passed=False,
            checked_clip_ids=(),
            approval_count=0,
            violations=(
                RightsViolation(
                    clip_id="",
                    rights_id="",
                    code="no_clips",
                    message="Manifest contains no clips to authorize.",
                ),
            ),
            required_attributions=(),
        )

    violations: list[RightsViolation] = []
    required_attributions: list[dict[str, str]] = []
    checked_ids: list[str] = []
    approved = 0

    for clip in all_clips:
        checked_ids.append(clip.clip_id)
        if not clip.rights_id.strip():
            violations.append(
                RightsViolation(
                    clip_id=clip.clip_id,
                    rights_id="",
                    code="missing_rights_id",
                    message="Clip does not reference a rights_id.",
                )
            )
            continue
        record = manifest.rights_records.get(clip.rights_id)
        if record is None:
            violations.append(
                RightsViolation(
                    clip_id=clip.clip_id,
                    rights_id=clip.rights_id,
                    code="missing_rights_record",
                    message=f"Referenced rights_id {clip.rights_id!r} not found.",
                )
            )
            continue

        clip_violations = _check_single_record(
            clip_id=clip.clip_id,
            rights_id=clip.rights_id,
            record=record,
            manifest=manifest,
            allowed_statuses=allowed_statuses,
            forbidden_licenses=forbidden_licenses,
            as_of=as_of,
        )
        if clip_violations:
            violations.extend(clip_violations)
        else:
            approved += 1
            if record.attribution_required:
                required_attributions.append(
                    {
                        "clip_id": clip.clip_id,
                        "rights_id": record.rights_id,
                        "creator": record.creator,
                        "license_type": record.license_type,
                        "attribution_text": record.attribution_text,
                        "source_url": record.source_url,
                    }
                )

    return RightsReport(
        passed=len(violations) == 0,
        checked_clip_ids=tuple(checked_ids),
        approval_count=approved,
        violations=tuple(violations),
        required_attributions=tuple(required_attributions),
    )


def enforce_rights_gate(
    manifest: RemixManifest,
    config: RemixConfig,
    as_of_iso: str | None = None,
    extra_flags: dict[str, Any] | None = None,
) -> RightsReport:
    """Fail-closed enforcement wrapper raising RightsGateError on any violation."""
    report = evaluate_rights(manifest, config, as_of_iso=as_of_iso, extra_flags=extra_flags)
    if not report.passed:
        summary = "; ".join(f"{v.clip_id}:{v.code}" for v in report.violations)
        raise RightsGateError(f"Rights gate rejected manifest {manifest.manifest_id}: {summary}")
    return report
