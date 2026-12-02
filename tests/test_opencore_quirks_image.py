from __future__ import annotations

import plistlib
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from core.opencore_quirks import apply_to_image, read_effective, read_from_image

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE_IMAGE = ROOT / "templates" / "OpenCore.qcow2"


@unittest.skipUnless(shutil.which("guestfish"), "guestfish not installed")
@unittest.skipUnless(TEMPLATE_IMAGE.is_file(), "templates/OpenCore.qcow2 missing")
class OpenCoreQuirksImageTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.image = Path(self.tmp.name) / "OpenCore.qcow2"
        shutil.copy2(TEMPLATE_IMAGE, self.image)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _download_config(self, image: Path) -> dict:
        out = Path(self.tmp.name) / "readback.plist"
        for dev in ("/dev/sda1", "/dev/sda"):
            res = subprocess.run(
                ["guestfish", "--ro", "-a", str(image), "-m", dev, "download", "/EFI/OC/config.plist", str(out)],
                capture_output=True,
                text=True,
                check=False,
            )
            if res.returncode == 0 and out.is_file():
                with out.open("rb") as fh:
                    return plistlib.load(fh)
        self.fail("could not download config.plist from test image")

    def test_apply_to_image_changes_only_listed_keys(self) -> None:
        before = self._download_config(self.image)
        payload = {
            "kernel": {"XhciPortLimit": True},
            "booter": {"ProvideMaxSlide": 42},
        }

        applied = apply_to_image(self.image, payload)
        self.assertEqual(applied, payload)

        after = self._download_config(self.image)
        self.assertIs(after["Kernel"]["Quirks"]["XhciPortLimit"], True)
        self.assertEqual(after["Booter"]["Quirks"]["ProvideMaxSlide"], 42)

        # Unlisted keys in touched sections are preserved.
        for key, value in before["Kernel"]["Quirks"].items():
            if key == "XhciPortLimit":
                continue
            self.assertEqual(after["Kernel"]["Quirks"][key], value)
        for key, value in before["Booter"]["Quirks"].items():
            if key == "ProvideMaxSlide":
                continue
            self.assertEqual(after["Booter"]["Quirks"][key], value)

        # Untouched sections are preserved.
        self.assertEqual(after["ACPI"], before["ACPI"])
        self.assertEqual(after["DeviceProperties"], before["DeviceProperties"])
        self.assertEqual(after["Misc"], before["Misc"])
        self.assertEqual(after["NVRAM"], before["NVRAM"])
        self.assertEqual(after["PlatformInfo"], before["PlatformInfo"])
        self.assertEqual(after["UEFI"], before["UEFI"])

    def test_apply_empty_payload_is_noop(self) -> None:
        before = self._download_config(self.image)
        self.assertEqual(apply_to_image(self.image, {}), {})
        self.assertEqual(apply_to_image(self.image, None), {})
        after = self._download_config(self.image)
        self.assertEqual(after, before)

    def test_read_effective_returns_requested_values(self) -> None:
        payload = {"kernel": {"XhciPortLimit": True, "SetApfsTrimTimeout": 0}}
        apply_to_image(self.image, {"kernel": {"XhciPortLimit": True}})
        effective = read_effective(self.image, payload)
        self.assertEqual(
            effective,
            {"kernel": {"XhciPortLimit": True, "SetApfsTrimTimeout": 0}},
        )

    def test_read_from_image_returns_all_three_sections(self) -> None:
        result = read_from_image(self.image)
        self.assertEqual(set(result), {"acpi", "booter", "kernel"})
        for section in ("acpi", "booter", "kernel"):
            self.assertIsInstance(result[section], dict)
            self.assertTrue(result[section], f"{section} quirks should not be empty")

        # Values match what the template image carries.
        on_disk = self._download_config(self.image)
        for section, plist_key in (("acpi", "ACPI"), ("booter", "Booter"), ("kernel", "Kernel")):
            self.assertEqual(result[section], on_disk[plist_key]["Quirks"])

    def test_read_from_image_reflects_applied_quirk(self) -> None:
        before = read_from_image(self.image)
        apply_to_image(self.image, {"kernel": {"XhciPortLimit": not before["kernel"]["XhciPortLimit"]}})
        after = read_from_image(self.image)
        self.assertEqual(after["kernel"]["XhciPortLimit"], not before["kernel"]["XhciPortLimit"])
        # Only the one key changed.
        changed = {k for k in after["kernel"] if after["kernel"][k] != before["kernel"][k]}
        self.assertEqual(changed, {"XhciPortLimit"})


if __name__ == "__main__":
    unittest.main()
