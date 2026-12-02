"""OpenCore Quirks validation, merge and image injection.

This module owns the ``acpi/booter/kernel`` quirk sections that the Control
editor manages.  It deliberately does **not** use a fixed quirk table: types
and key existence are validated against the ``config.plist`` that was generated
for the image being edited.
"""

from __future__ import annotations

import plistlib
import subprocess
import tempfile
from pathlib import Path
from typing import Any

SECTIONS: tuple[str, ...] = ("acpi", "booter", "kernel")
_SECTION_PLIST_KEY = {"acpi": "ACPI", "booter": "Booter", "kernel": "Kernel"}

# OpenCore 1.0.8 integer ranges called out by the frozen contract.
_SIGNED_RANGES: dict[str, tuple[int, int]] = {
    "ResizeAppleGpuBars": (-1, 31),
    "ResizeGpuBars": (-1, 31),
    "ProvideMaxSlide": (0, 255),
}

_TPL_CONFIG: dict | None = None


def _load_template_config() -> dict:
    """Load the repo-wide config.plist template once and cache it."""
    global _TPL_CONFIG
    if _TPL_CONFIG is not None:
        return _TPL_CONFIG
    template_path = Path(__file__).resolve().parents[1] / "templates" / "config.plist"
    with template_path.open("rb") as fh:
        data = plistlib.load(fh)
    if not isinstance(data, dict):
        raise RuntimeError("Template config.plist is not a dict")
    _TPL_CONFIG = data
    return data


class QuirkValidationError(ValueError):
    """A quirk payload failed validation."""

    def __init__(self, code: str, message: str, *, section: str | None = None, key: str | None = None):
        super().__init__(message)
        self.code = code
        self.section = section
        self.key = key


def _is_bool(value: Any) -> bool:
    return type(value) is bool


def _is_int(value: Any) -> bool:
    # bool is a subclass of int; reject it as an integer quirk value.
    return type(value) is int


def _section_quirks(config: dict, section: str) -> dict:
    plist_key = _SECTION_PLIST_KEY[section]
    section_dict = config.get(plist_key)
    if not isinstance(section_dict, dict):
        raise QuirkValidationError(
            "invalid_config",
            f"config.plist section {plist_key!r} is missing or not a dict",
            section=section,
        )
    quirks = section_dict.get("Quirks")
    if not isinstance(quirks, dict):
        raise QuirkValidationError(
            "invalid_config",
            f"config.plist {plist_key}.Quirks is missing or not a dict",
            section=section,
        )
    return quirks


def _validate_value(section: str, key: str, value: Any, expected: Any) -> None:
    if _is_bool(expected):
        if not _is_bool(value):
            raise QuirkValidationError(
                "invalid_type",
                f"{section}.{key} must be bool, got {type(value).__name__}",
                section=section,
                key=key,
            )
        return

    if _is_int(expected):
        if not _is_int(value):
            raise QuirkValidationError(
                "invalid_type",
                f"{section}.{key} must be int, got {type(value).__name__}",
                section=section,
                key=key,
            )
        if key in _SIGNED_RANGES:
            lo, hi = _SIGNED_RANGES[key]
            if value < lo or value > hi:
                raise QuirkValidationError(
                    "invalid_range",
                    f"{section}.{key} must be in {lo}..{hi}, got {value}",
                    section=section,
                    key=key,
                )
            return
        if value < 0:
            raise QuirkValidationError(
                "invalid_range",
                f"{section}.{key} must be >= 0, got {value}",
                section=section,
                key=key,
            )
        return

    raise QuirkValidationError(
        "unsupported_type",
        f"{section}.{key} has unsupported type {type(expected).__name__} in config.plist",
        section=section,
        key=key,
    )


def validate(quirks: dict | None, config_dict: dict) -> dict[str, dict[str, Any]]:
    """Validate a quirks payload against a generated OpenCore config.

    Returns a normalized copy containing only the managed sections/keys present
    in the payload.  Raises :class:`QuirkValidationError` on any violation.
    """

    if quirks is None:
        return {}
    if not isinstance(quirks, dict):
        raise QuirkValidationError("invalid_payload", "quirks must be an object")

    normalized: dict[str, dict[str, Any]] = {}
    for section, section_payload in quirks.items():
        if section not in SECTIONS:
            raise QuirkValidationError(
                "unknown_section",
                f"unknown quirks section {section!r}; allowed: {', '.join(SECTIONS)}",
                section=section,
            )
        if not isinstance(section_payload, dict):
            raise QuirkValidationError(
                "invalid_payload",
                f"quirks.{section} must be an object",
                section=section,
            )

        config_quirks = _section_quirks(config_dict, section)
        normalized_section: dict[str, Any] = {}
        for key, value in section_payload.items():
            if not isinstance(key, str):
                raise QuirkValidationError(
                    "invalid_payload",
                    f"quirks.{section} keys must be strings",
                    section=section,
                )
            if key not in config_quirks:
                raise QuirkValidationError(
                    "unknown_quirk",
                    f"unknown quirk {section}.{key}",
                    section=section,
                    key=key,
                )
            expected = config_quirks[key]
            _validate_value(section, key, value, expected)
            normalized_section[key] = value
        if normalized_section:
            normalized[section] = normalized_section
    return normalized


def validate_patch(quirks: dict | None) -> None:
    """Validate only the shape and names of a quirks payload.

    Allowed sections: ``acpi``, ``booter``, ``kernel``.
    Known keys per section are taken from the repo template ``config.plist``.
    Expected type per key is bool or int (as defined in the template).
    Signed ranges checked:
      - ``ResizeAppleGpuBars`` / ``ResizeGpuBars``  →  -1 .. 31
      - ``ProvideMaxSlide``                         →  0 .. 255
    Integers that are not in the signed‑range set must be >= 0.
    Raises ``QuirkValidationError`` with code ``unknown_section``,
    ``unknown_quirk``, ``invalid_type`` or ``invalid_range``.

    This function **does not** read the guest image or the runtime config.plist;
    it only uses the static template catalog.
    """
    config = _load_template_config()

    if quirks is None:
        return

    if not isinstance(quirks, dict):
        raise QuirkValidationError(
            "invalid_type",
            "quirks must be a dict or None",
        )

    for section, section_payload in quirks.items():
        if section not in SECTIONS:
            raise QuirkValidationError(
                "unknown_section",
                f"Unknown quirk section {section!r}, allowed: {SECTIONS}",
                section=section,
            )
        if not isinstance(section_payload, dict):
            raise QuirkValidationError(
                "invalid_type",
                f"{section} payload must be a dict",
                section=section,
            )
        section_quirks = _section_quirks(config, section)
        for key, value in section_payload.items():
            if key not in section_quirks:
                raise QuirkValidationError(
                    "unknown_quirk",
                    f"Unknown quirk {section}.{key}",
                    section=section,
                    key=key,
                )
            _validate_value(section, key, value, section_quirks[key])


def merge(config: dict, quirks: dict | None) -> dict:
    """Merge validated quirks into *config*, changing only listed keys.

    The function mutates and returns *config* for convenience.  Callers should
    pass an already-validated payload (``validate`` normalizes it).
    """

    normalized = validate(quirks, config)
    for section, section_payload in normalized.items():
        target = _section_quirks(config, section)
        for key, value in section_payload.items():
            target[key] = value
    return config


def _guestfish_run(args: list[str], *, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        args,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=check,
    )


def _download_config(image_path: Path, dest: Path) -> str:
    """Download /EFI/OC/config.plist from the image, trying sda1 then sda.

    Returns the device that worked ("/dev/sda1" or "/dev/sda").
    """

    errors: list[str] = []
    for device in ("/dev/sda1", "/dev/sda"):
        res = _guestfish_run(
            ["guestfish", "--ro", "-a", str(image_path), "-m", device, "download", "/EFI/OC/config.plist", str(dest)],
            check=False,
        )
        if res.returncode == 0 and dest.is_file():
            return device
        errors.append(f"{device}: {(res.stderr or res.stdout or '').strip()}")
    raise RuntimeError("Unable to download OpenCore config.plist: " + " | ".join(errors))


def _upload_config(image_path: Path, src: Path, device: str) -> None:
    res = _guestfish_run(
        ["guestfish", "-a", str(image_path), "-m", device, "upload", str(src), "/EFI/OC/config.plist"],
        check=False,
    )
    if res.returncode == 0:
        return
    # Fallback to the alternate device, mirroring core/disk.py behavior.
    alt = "/dev/sda" if device == "/dev/sda1" else "/dev/sda1"
    res2 = _guestfish_run(
        ["guestfish", "-a", str(image_path), "-m", alt, "upload", str(src), "/EFI/OC/config.plist"],
        check=False,
    )
    if res2.returncode != 0:
        raise RuntimeError(
            "Unable to upload OpenCore config.plist: "
            + (res2.stderr or res2.stdout or res.stderr or res.stdout or "").strip()
        )


def _read_plist(path: Path) -> dict:
    with path.open("rb") as fh:
        data = plistlib.load(fh)
    if not isinstance(data, dict):
        raise RuntimeError("OpenCore config.plist is not a dict")
    return data


def _write_plist(path: Path, data: dict) -> None:
    with path.open("wb") as fh:
        plistlib.dump(data, fh, sort_keys=False)


def apply_to_image(image_path: str | Path, quirks: dict | None) -> dict[str, dict[str, Any]]:
    """Apply quirk overrides to an OpenCore qcow2 image.

    Downloads ``/EFI/OC/config.plist`` via guestfish, merges only the listed
    keys, uploads the result, and re-reads to confirm.  Returns the normalized
    quirk payload that was applied.
    """

    image = Path(image_path)
    if not image.is_file():
        raise FileNotFoundError(f"OpenCore image not found: {image}")

    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp = Path(tmp_dir) / "config.plist"
        device = _download_config(image, tmp)
        config = _read_plist(tmp)
        normalized = validate(quirks, config)
        if not normalized:
            return {}

        merge(config, normalized)
        _write_plist(tmp, config)
        _upload_config(image, tmp, device)

        # Re-read to confirm the merge landed on the image.
        verify_tmp = Path(tmp_dir) / "config.verify.plist"
        _download_config(image, verify_tmp)
        verified = _read_plist(verify_tmp)
        for section, section_payload in normalized.items():
            effective = _section_quirks(verified, section)
            for key, value in section_payload.items():
                if effective.get(key) != value:
                    raise RuntimeError(
                        f"OpenCore quirk verification failed for {section}.{key}: "
                        f"expected {value!r}, got {effective.get(key)!r}"
                    )
        return normalized


def read_effective(image_path: str | Path, quirks: dict | None) -> dict[str, dict[str, Any]]:
    """Read the effective values for the quirks listed in *quirks*.

    If *quirks* is empty/None, returns an empty dict.  Unknown keys raise
    ``QuirkValidationError`` so callers get the same signal as validation.
    """

    image = Path(image_path)
    if not image.is_file():
        raise FileNotFoundError(f"OpenCore image not found: {image}")

    requested = quirks or {}
    if not isinstance(requested, dict):
        raise QuirkValidationError("invalid_payload", "quirks must be an object")
    # Validate structure/keys by checking against a throwaway config read.
    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp = Path(tmp_dir) / "config.plist"
        _download_config(image, tmp)
        config = _read_plist(tmp)
        normalized = validate(requested, config)
        effective: dict[str, dict[str, Any]] = {}
        for section, section_payload in normalized.items():
            config_quirks = _section_quirks(config, section)
            effective[section] = {key: config_quirks[key] for key in section_payload}
        return effective


def read_from_image(image_path: str | Path) -> dict[str, dict[str, Any]]:
    """Read ALL quirk keys from the three managed sections of an OpenCore image.

    Returns ``{"acpi": {...}, "booter": {...}, "kernel": {...}}`` with every key
    present in each section's ``Quirks`` dict, read from ``/EFI/OC/config.plist``
    inside *image_path*.  The image is opened read-only via guestfish (fallback
    ``/dev/sda1`` then ``/dev/sda``).
    """

    image = Path(image_path)
    if not image.is_file():
        raise FileNotFoundError(f"OpenCore image not found: {image}")

    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp = Path(tmp_dir) / "config.plist"
        _download_config(image, tmp)
        config = _read_plist(tmp)

        result: dict[str, dict[str, Any]] = {}
        for section in SECTIONS:
            config_quirks = _section_quirks(config, section)
            # Return a shallow copy so callers cannot mutate our cached template
            # or the parsed config by accident.
            result[section] = dict(config_quirks)
        return result
