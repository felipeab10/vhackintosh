"""Real end-to-end tests for the OpenCore quirks agent surface.

These tests drive the real ``WebAgentService`` handlers with a temporary
catalog, a real ``WebJobRunner``/``JobStore`` (durable idempotency) and a
temporary VM directory. No VM boots and no guestfish call is made: the image
helpers are monkeypatched, but the backup/verify/rollback code under test is
the production one.
"""

from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from core.config import SMBIOSConfig, VMConfig, VMManagerStore
from core.web_agent import WebAgentService
from core.web_job_runner import WebJobRunner
from core.web_jobs import JobStore
from core.web_rpc import RpcRemoteError

IDEMPOTENCY_KEY = "00000000-0000-4000-8000-00000000000a"
VALID_QUIRKS = {"kernel": {"AppleXcpmCfgLock": True}}
ORIGINAL_BYTES = b"ORIGINAL-EFI-BYTES"
MUTATED_BYTES = b"REGENERATED-EFI-BYTES"


class FakeTelemetry:
    """Telemetry stub so the service never probes the real host."""

    def sample_host(self):
        return []

    def sample_vm(self, _identity):
        return []

    def sample_qmp(self, _vm_id, _qmp):
        return []


class FakeContext:
    """Minimal JobContext for driving ``_run_vm_opencore_quirks_job`` directly."""

    def phase(self, stage, progress=None):
        return None

    def checkpoint(self, stage, payload=None, **_kwargs):
        return None

    def log(self, message):
        return None

    def check_cancelled(self):
        return None


class FakeLock:
    """Exclusive lock stub: the job's own locking logic is not under test."""

    acquired: list[tuple] = []
    released: list[bool] = []

    def acquire(self, *args, **kwargs) -> bool:
        FakeLock.acquired.append((args, kwargs))
        return True

    def release(self) -> None:
        FakeLock.released.append(True)


class TestWebOpencoreQuirks(unittest.TestCase):
    """Four real behaviours: 422, 409, 202 idempotent, rollback on failure."""

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.catalog = self.root / "vms.json"
        self.vm_id = "vm-1"
        self.running: dict[str, int] = {}
        self.applied: list[dict] = []

        self.job_store = JobStore(self.root / "jobs.sqlite")
        self.runner = WebJobRunner(self.job_store, workers=1, queue_size=4)

        def _counting_handler(payload, context):
            context.check_cancelled()
            self.applied.append(payload)
            return {"applied": payload.get("quirks")}

        self.runner.register("vm.opencore.quirks", _counting_handler)

        self.service = WebAgentService(
            self.catalog,
            telemetry=FakeTelemetry(),
            telemetry_history_enabled=True,
            running_vms=lambda: self.running,
            smbios_factory=lambda version: SMBIOSConfig(model="iMac20,1", serial_number="C02TEST12345"),
        )
        self.service.job_runner = self.runner
        self.runner.start()

    def tearDown(self) -> None:
        self.service.telemetry_history.close()
        self.runner.close()
        self.temp.cleanup()

    # -- helpers ---------------------------------------------------------

    def _add_vm(self, vm_id: str | None = None) -> VMConfig:
        vm = VMConfig(
            id=vm_id or self.vm_id,
            name="Studio",
            macos_version="tahoe",
        )
        VMManagerStore(self.catalog).add_vm(vm)
        self.service.store.refresh()
        return vm

    def _payload(self, *, quirks=None, revision=None, key=IDEMPOTENCY_KEY, confirmation=None) -> dict:
        return {
            "vm_id": self.vm_id,
            "confirmation": self.vm_id if confirmation is None else confirmation,
            "idempotency_key": key,
            "quirks": VALID_QUIRKS if quirks is None else quirks,
            "expected_revision": revision if revision is not None else f'"{self.service.store.revision}"',
        }

    def _wait_terminal(self, job_id: str, timeout: float = 5.0) -> dict:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            job = self.job_store.get_job(job_id)
            if job and job["state"] in {"succeeded", "failed", "cancelled", "interrupted"}:
                return job
            time.sleep(0.01)
        self.fail("job did not reach a terminal state in time")

    def _make_vm_dir(self) -> Path:
        directory = self.root / "vms" / self.vm_id
        directory.mkdir(parents=True)
        (directory / "OpenCore.qcow2").write_bytes(ORIGINAL_BYTES)
        return directory

    # -- 1. 422 -------------------------------------------------------------

    def test_invalid_quirk_is_rejected_with_422(self) -> None:
        self._add_vm()
        with self.assertRaises(RpcRemoteError) as caught:
            self.service.submit_vm_opencore_quirks(
                self._payload(quirks={"kernel": {"NotARealQuirk": True}})
            )
        self.assertEqual(caught.exception.code, "quirks_validation_failed")
        self.assertEqual(self.applied, [])

        with self.assertRaises(RpcRemoteError) as unknown_section:
            self.service.submit_vm_opencore_quirks(
                self._payload(quirks={"not-a-section": {"X": True}})
            )
        self.assertEqual(unknown_section.exception.code, "quirks_validation_failed")
        self.assertEqual(self.applied, [])

    # -- 2. 409 -------------------------------------------------------------

    def test_running_vm_is_rejected_with_409(self) -> None:
        self._add_vm()
        self.running = {self.vm_id: 4321}
        with self.assertRaises(RpcRemoteError) as caught:
            self.service.submit_vm_opencore_quirks(self._payload())
        self.assertEqual(caught.exception.code, "vm_not_stopped")
        self.assertEqual(self.applied, [])

    # -- 3. 202 + idempotency ----------------------------------------------

    def test_accepted_and_replayed_key_never_reapplies(self) -> None:
        self._add_vm()
        accepted = self.service.submit_vm_opencore_quirks(self._payload())
        self.assertEqual(accepted["state"], "queued")
        self.assertEqual(accepted["events_url"], f"/api/v1/jobs/{accepted['job_id']}")

        first = self._wait_terminal(accepted["job_id"])
        self.assertEqual(first["state"], "succeeded")
        self.assertEqual(len(self.applied), 1)

        replay = self.service.submit_vm_opencore_quirks(self._payload())
        self.assertEqual(replay["job_id"], accepted["job_id"])
        self._wait_terminal(replay["job_id"])
        # The same idempotency key must not dispatch the job a second time.
        self.assertEqual(len(self.applied), 1)
        self.assertEqual(self.job_store.get_job(accepted["job_id"])["state"], "succeeded")

        # A key reused with a different payload is refused instead of reapplied.
        with self.assertRaises(RpcRemoteError) as caught:
            self.service.submit_vm_opencore_quirks(
                self._payload(quirks={"kernel": {"AppleXcpmExtraMsrs": True}})
            )
        self.assertEqual(caught.exception.code, "invalid_request")
        self.assertEqual(len(self.applied), 1)

    # -- 4. rollback --------------------------------------------------------

    def _run_job(self, payload: dict) -> None:
        self.service._run_vm_opencore_quirks_job(
            {**payload, "expected_revision": self.service.store.revision},
            FakeContext(),
        )

    def _patch_job_environment(self, directory: Path, *, generate):
        smbios = SMBIOSConfig(model="iMac20,1", serial_number="C02TEST12345")

        def _generate(image, *_args, **_kwargs):
            Path(image).write_bytes(MUTATED_BYTES)

        return [
            patch("core.reims_ctl.vm_dir", return_value=directory),
            patch("core.config.ExclusiveVMLock", FakeLock),
            patch.object(WebAgentService, "_opencore_regeneration_inputs", return_value=(smbios, False, None)),
            patch("core.reims_util.generate_opencore", side_effect=generate or _generate),
        ]

    def test_mismatched_quirks_restore_image_and_catalog(self) -> None:
        vm = self._add_vm()
        directory = self._make_vm_dir()
        vm_dir_image = directory / "OpenCore.qcow2"
        revision_before = self.service.store.revision

        patches = self._patch_job_environment(directory, generate=None)
        with patches[0], patches[1], patches[2], patches[3], \
                patch("core.opencore_quirks.read_from_image", return_value={"kernel": {"AppleXcpmCfgLock": False}}):
            with self.assertRaises(RpcRemoteError) as caught:
                self._run_job(self._payload())

        self.assertEqual(caught.exception.code, "quirks_apply_failed")
        self.assertIn("restaurada", str(caught.exception))
        # Image bytes and catalog state are exactly the pre-job ones.
        self.assertEqual(vm_dir_image.read_bytes(), ORIGINAL_BYTES)
        self.assertEqual(list(directory.glob(".opencore-before-quirks-*")), [])
        refreshed = VMManagerStore(self.catalog).get_vm(vm.id)
        self.assertEqual(refreshed.opencore_quirks, {})
        self.assertEqual(self.service.store.revision, revision_before)
        self.assertTrue(FakeLock.released)

    def test_generator_failure_restores_image(self) -> None:
        vm = self._add_vm()
        directory = self._make_vm_dir()
        vm_dir_image = directory / "OpenCore.qcow2"

        def _explode(*_args, **_kwargs):
            raise RuntimeError("gerador falhou")

        patches = self._patch_job_environment(directory, generate=_explode)
        with patches[0], patches[1], patches[2], patches[3]:
            with self.assertRaises(RpcRemoteError) as caught:
                self._run_job(self._payload())

        self.assertEqual(caught.exception.code, "opencore_quirks_apply_failed")
        self.assertEqual(vm_dir_image.read_bytes(), ORIGINAL_BYTES)
        self.assertEqual(list(directory.glob(".opencore-before-quirks-*")), [])
        self.assertEqual(VMManagerStore(self.catalog).get_vm(vm.id).opencore_quirks, {})


if __name__ == "__main__":
    unittest.main()
