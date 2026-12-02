from __future__ import annotations

import copy
import plistlib
import unittest
from pathlib import Path

from core.opencore_quirks import (
    SECTIONS,
    QuirkValidationError,
    merge,
    validate,
    validate_patch,
)

TEMPLATE = Path(__file__).resolve().parents[1] / "templates" / "config.plist"


def load_template() -> dict:
    with TEMPLATE.open("rb") as fh:
        return plistlib.load(fh)


class OpenCoreQuirksValidateTests(unittest.TestCase):
    def setUp(self) -> None:
        self.config = load_template()

    def test_sections_constant(self) -> None:
        self.assertEqual(SECTIONS, ("acpi", "booter", "kernel"))

    def test_validate_accepts_known_bool_and_int(self) -> None:
        payload = {
            "acpi": {"RebaseRegions": True},
            "booter": {"ProvideMaxSlide": 0},
            "kernel": {"XhciPortLimit": True, "SetApfsTrimTimeout": 0},
        }
        normalized = validate(payload, self.config)
        self.assertEqual(normalized, payload)

    def test_validate_rejects_unknown_quirk(self) -> None:
        with self.assertRaises(QuirkValidationError) as ctx:
            validate({"kernel": {"NoSuchQuirk": True}}, self.config)
        self.assertEqual(ctx.exception.code, "unknown_quirk")
        self.assertEqual(ctx.exception.section, "kernel")
        self.assertEqual(ctx.exception.key, "NoSuchQuirk")

    def test_validate_rejects_wrong_type(self) -> None:
        with self.assertRaises(QuirkValidationError) as ctx:
            validate({"kernel": {"XhciPortLimit": 1}}, self.config)
        self.assertEqual(ctx.exception.code, "invalid_type")

        with self.assertRaises(QuirkValidationError) as ctx:
            validate({"kernel": {"SetApfsTrimTimeout": True}}, self.config)
        self.assertEqual(ctx.exception.code, "invalid_type")

    def test_validate_rejects_resize_gpu_bars_out_of_range(self) -> None:
        # A1/range: ResizeAppleGpuBars and ResizeGpuBars must be in -1..31.
        synthetic = copy.deepcopy(self.config)
        synthetic["Kernel"]["Quirks"]["ResizeAppleGpuBars"] = -1
        synthetic["Kernel"]["Quirks"]["ResizeGpuBars"] = -1

        with self.assertRaises(QuirkValidationError) as ctx:
            validate({"kernel": {"ResizeAppleGpuBars": 32}}, synthetic)
        self.assertEqual(ctx.exception.code, "invalid_range")

        with self.assertRaises(QuirkValidationError) as ctx:
            validate({"kernel": {"ResizeGpuBars": 32}}, synthetic)
        self.assertEqual(ctx.exception.code, "invalid_range")

    def test_validate_rejects_provide_max_slide_negative(self) -> None:
        with self.assertRaises(QuirkValidationError) as ctx:
            validate({"booter": {"ProvideMaxSlide": -1}}, self.config)
        self.assertEqual(ctx.exception.code, "invalid_range")

    def test_validate_rejects_negative_unsigned_int(self) -> None:
        with self.assertRaises(QuirkValidationError) as ctx:
            validate({"kernel": {"SetApfsTrimTimeout": -1}}, self.config)
        self.assertEqual(ctx.exception.code, "invalid_range")

    def test_validate_rejects_unknown_section(self) -> None:
        with self.assertRaises(QuirkValidationError) as ctx:
            validate({"uefi": {"SomeQuirk": True}}, self.config)
        self.assertEqual(ctx.exception.code, "unknown_section")

    def test_validate_accepts_empty_and_none(self) -> None:
        self.assertEqual(validate({}, self.config), {})
        self.assertEqual(validate(None, self.config), {})

    def test_validate_accepts_signed_range_edges(self) -> None:
        synthetic = copy.deepcopy(self.config)
        synthetic["Kernel"]["Quirks"]["ResizeAppleGpuBars"] = -1
        synthetic["Kernel"]["Quirks"]["ResizeGpuBars"] = -1

        for value in (-1, 0, 31):
            normalized = validate({"kernel": {"ResizeAppleGpuBars": value}}, synthetic)
            self.assertEqual(normalized["kernel"]["ResizeAppleGpuBars"], value)
            normalized = validate({"kernel": {"ResizeGpuBars": value}}, synthetic)
            self.assertEqual(normalized["kernel"]["ResizeGpuBars"], value)

        for value in (0, 255):
            normalized = validate({"booter": {"ProvideMaxSlide": value}}, self.config)
            self.assertEqual(normalized["booter"]["ProvideMaxSlide"], value)

    def test_validate_accepts_managed_template_keys(self) -> None:
        # The current template does not contain ResizeAppleGpuBars /
        # ResizeGpuBars, but it does contain ProvideMaxSlide.
        normalized = validate({"booter": {"ProvideMaxSlide": 0}}, self.config)
        self.assertEqual(normalized["booter"]["ProvideMaxSlide"], 0)

        for value in (-1, 0, 31):
            synthetic = copy.deepcopy(self.config)
            synthetic["Kernel"]["Quirks"]["ResizeAppleGpuBars"] = -1
            synthetic["Kernel"]["Quirks"]["ResizeGpuBars"] = -1
            normalized = validate({"kernel": {"ResizeAppleGpuBars": value}}, synthetic)
            self.assertEqual(normalized["kernel"]["ResizeAppleGpuBars"], value)


class OpenCoreQuirksMergeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.config = load_template()

    def test_merge_only_touches_listed_keys(self) -> None:
        original = copy.deepcopy(self.config)
        payload = {
            "acpi": {"RebaseRegions": True},
            "kernel": {"XhciPortLimit": True},
        }

        merged = merge(self.config, payload)

        self.assertIs(merged, self.config)
        self.assertTrue(self.config["ACPI"]["Quirks"]["RebaseRegions"])
        self.assertTrue(self.config["Kernel"]["Quirks"]["XhciPortLimit"])

        # Other keys in touched sections remain unchanged.
        for key, value in original["ACPI"]["Quirks"].items():
            if key == "RebaseRegions":
                continue
            self.assertEqual(self.config["ACPI"]["Quirks"][key], value)
        for key, value in original["Kernel"]["Quirks"].items():
            if key == "XhciPortLimit":
                continue
            self.assertEqual(self.config["Kernel"]["Quirks"][key], value)

        # Untouched sections remain identical.
        self.assertEqual(self.config["Booter"], original["Booter"])
        self.assertEqual(self.config["DeviceProperties"], original["DeviceProperties"])
        self.assertEqual(self.config["Misc"], original["Misc"])
        self.assertEqual(self.config["NVRAM"], original["NVRAM"])
        self.assertEqual(self.config["PlatformInfo"], original["PlatformInfo"])
        self.assertEqual(self.config["UEFI"], original["UEFI"])

    def test_merge_empty_payload_is_noop(self) -> None:
        original = copy.deepcopy(self.config)
        merge(self.config, {})
        self.assertEqual(self.config, original)
        merge(self.config, None)
        self.assertEqual(self.config, original)

    def test_merge_does_not_add_unknown_keys(self) -> None:
        before = set(self.config["Kernel"]["Quirks"].keys())
        with self.assertRaises(QuirkValidationError):
            merge(self.config, {"kernel": {"BrandNewQuirk": True}})
        self.assertEqual(set(self.config["Kernel"]["Quirks"].keys()), before)


if __name__ == "__main__":
    unittest.main()




class GenerateOpenCoreQuirksHookTests(unittest.TestCase):
    def test_generate_opencore_accepts_quirks_none_without_behavior_change(self) -> None:
        # A8: quirks=None must not invoke quirk application.
        import inspect
        from core import reims_util

        sig = inspect.signature(reims_util.generate_opencore)
        self.assertIn("quirks", sig.parameters)
        self.assertIsNone(sig.parameters["quirks"].default)
        source = inspect.getsource(reims_util.generate_opencore)
        self.assertIn("if quirks:", source)
        self.assertIn("apply_opencore_quirks_to_image", source)


class ValidatePatchTests(unittest.TestCase):
    """validate_patch: shape/name validation only, against the repo template."""

    def test_none_and_empty_pass(self) -> None:
        self.assertIsNone(validate_patch(None))
        self.assertIsNone(validate_patch({}))

    def test_accepts_known_bool_and_int(self) -> None:
        validate_patch(
            {
                "acpi": {"RebaseRegions": True},
                "booter": {"ProvideMaxSlide": 0},
                "kernel": {"XhciPortLimit": True, "SetApfsTrimTimeout": 0},
            }
        )

    def test_unknown_section(self) -> None:
        with self.assertRaises(QuirkValidationError) as ctx:
            validate_patch({"uefi": {"SomeQuirk": True}})
        self.assertEqual(ctx.exception.code, "unknown_section")

    def test_unknown_quirk(self) -> None:
        with self.assertRaises(QuirkValidationError) as ctx:
            validate_patch({"kernel": {"NoSuchQuirk": True}})
        self.assertEqual(ctx.exception.code, "unknown_quirk")
        self.assertEqual(ctx.exception.section, "kernel")
        self.assertEqual(ctx.exception.key, "NoSuchQuirk")

    def test_invalid_type_bool_expected(self) -> None:
        with self.assertRaises(QuirkValidationError) as ctx:
            validate_patch({"kernel": {"XhciPortLimit": 1}})
        self.assertEqual(ctx.exception.code, "invalid_type")

    def test_invalid_type_int_expected(self) -> None:
        with self.assertRaises(QuirkValidationError) as ctx:
            validate_patch({"kernel": {"SetApfsTrimTimeout": True}})
        self.assertEqual(ctx.exception.code, "invalid_type")

    def test_invalid_range_provide_max_slide(self) -> None:
        with self.assertRaises(QuirkValidationError) as ctx:
            validate_patch({"booter": {"ProvideMaxSlide": 300}})
        self.assertEqual(ctx.exception.code, "invalid_range")

        with self.assertRaises(QuirkValidationError) as ctx:
            validate_patch({"booter": {"ProvideMaxSlide": -1}})
        self.assertEqual(ctx.exception.code, "invalid_range")

    def test_invalid_range_negative_unsigned_int(self) -> None:
        with self.assertRaises(QuirkValidationError) as ctx:
            validate_patch({"kernel": {"SetApfsTrimTimeout": -1}})
        self.assertEqual(ctx.exception.code, "invalid_range")

    def test_signed_ranges_resize_gpu_bars(self) -> None:
        # ResizeAppleGpuBars lives in Booter in the template; -1..31 is valid.
        for value in (-1, 0, 31):
            validate_patch({"booter": {"ResizeAppleGpuBars": value}})
        with self.assertRaises(QuirkValidationError) as ctx:
            validate_patch({"booter": {"ResizeAppleGpuBars": 32}})
        self.assertEqual(ctx.exception.code, "invalid_range")

    def test_section_payload_must_be_dict(self) -> None:
        with self.assertRaises(QuirkValidationError) as ctx:
            validate_patch({"kernel": ["not", "a", "dict"]})
        self.assertEqual(ctx.exception.code, "invalid_type")

    def test_payload_must_be_dict(self) -> None:
        with self.assertRaises(QuirkValidationError) as ctx:
            validate_patch(["not", "a", "dict"])  # type: ignore[arg-type]
        self.assertEqual(ctx.exception.code, "invalid_type")
