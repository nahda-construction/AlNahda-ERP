"""Fault-injection and independent-maintenance tests for the Staging capture."""
from contextlib import nullcontext, redirect_stderr
import importlib
from io import StringIO
import errno
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from ops.backup import capture


WORKER = """
import json, os, signal, subprocess, sys, time
child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(90)'])
print(json.dumps([os.getpid(), child.pid]), flush=True)
time.sleep(90)
"""

WATCHDOG = """
from pathlib import Path
import sys
from ops.backup import capture
class RecoveryProbe(capture.Capture):
    def reopen(self, marker):
        assert marker['status'] == 'Cancelled'
        assert not list(capture.group_members(marker['worker']))
        Path(sys.argv[2]).write_text('reopened after the capture group exited')
        return True
RecoveryProbe(Path(sys.argv[1])).watchdog()
"""


class CaptureMaintenanceTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.config = self.root / "config.json"
        capture.save_json(self.config, {
            "state": str(self.root / "state"),
            "compose_dir": str(Path(__file__).resolve().parents[1]),
            "compose_env": str(self.root / "compose.env"),
            "compose_project": "erp-s113-synthetic",
            "compose_files": [],
            "git_sha": "0" * 40,
            "image_reference": "synthetic-app",
            "minimum_free_bytes": 100,
        })
        self.operation = capture.Capture(self.config)
        self.cut_id = uuid4().hex

    def marker(self, worker, *, expired=False):
        now = monotonic()
        return {
            "cut_id": self.cut_id,
            "boot_id": capture.boot_id(),
            "runner": capture.process_info(os.getpid()),
            "worker": worker,
            "status": "Capturing",
            "cancel_monotonic": now - 1 if expired else now + 120,
            "end_monotonic": now + 180,
        }

    def owned_stage(self):
        stage = self.operation.incomplete / self.cut_id
        stage.mkdir(mode=0o700)
        info = stage.stat()
        capture.save_json(self.operation.attempts / f"{self.cut_id}.json", {
            "cut_id": self.cut_id, "device": info.st_dev, "inode": info.st_ino,
        })
        return stage

    def test_deadline_watchdog_does_not_wait_for_runner_lock_and_stops_group_first(self):
        worker = subprocess.Popen(
            [sys.executable, "-c", WORKER], stdout=subprocess.PIPE, text=True, start_new_session=True,
        )
        try:
            pids = json.loads(worker.stdout.readline())
            identity = capture.process_info(worker.pid)
            self.assertEqual(identity["session"], worker.pid)
            self.assertEqual(
                {member["pid"] for member in capture.group_members(identity)}, set(pids),
            )
            capture.save_json(self.operation.marker, self.marker(identity, expired=True))
            self.operation.reserve.write_bytes(b"reserved")
            observation = self.root / "reopened"
            with capture.locked(self.operation.state / "capture.lock"):
                subprocess.run(
                    [sys.executable, "-c", WATCHDOG, str(self.config), str(observation)],
                    timeout=12, check=True,
                )
                self.assertEqual(observation.read_text(), "reopened after the capture group exited")
                self.assertFalse(self.operation.marker.exists())
            self.assertFalse(self.operation.reserve.exists())
            self.assertFalse(list(self.operation.bundles.iterdir()))
        finally:
            if worker.poll() is None:
                os.killpg(worker.pid, 9)
            worker.wait(timeout=3)
            worker.stdout.close()

    def test_low_capacity_defers_capture_before_inspecting_or_stopping_any_services(self):
        self.operation.compose = Mock()
        with patch.object(capture.shutil, "disk_usage", return_value=Mock(free=99)):
            with self.assertRaises(capture.CaptureError):
                self.operation.prepare(self.cut_id)
        self.assertEqual(self.operation.compose.mock_calls, [])
        self.assertFalse(self.operation.marker.exists())

    def test_non_staging_writer_is_rejected_before_service_changes(self):
        compose = self.operation.compose = Mock()
        compose.container.return_value = {"Config": {"Env": ["DJANGO_SETTINGS_MODULE=config.settings"]}}
        with patch.object(capture.shutil, "disk_usage", return_value=Mock(free=8192)):
            with self.assertRaisesRegex(capture.CaptureError, "only for a live Staging"):
                self.operation.prepare(self.cut_id)
        compose.run.assert_not_called()
        compose.docker.assert_not_called()
        self.assertFalse(self.operation.marker.exists())

    def test_completed_journal_recovers_before_and_after_directory_publication(self):
        for already_published in (False, True):
            with self.subTest(already_published=already_published):
                self.cut_id = uuid4().hex
                stage = self.owned_stage()
                marker = self.marker(capture.process_info(os.getpid()), expired=True)
                marker.update(
                    project=self.operation.compose.project,
                    status="Completed",
                    writing_restored_at=capture.utc_now(),
                )
                manifest = {
                    "cut_id": self.cut_id, "capture_state": "Finalized" if already_published else "Captured",
                    "writing_restored_at": marker["writing_restored_at"],
                }
                capture.save_json(stage / "manifest.json", manifest)
                target = self.operation.bundles / self.cut_id
                if already_published:
                    stage.rename(target)
                capture.save_json(self.operation.marker, marker)
                with patch.object(capture, "stop_worker") as stop, patch.object(self.operation, "reopen") as reopen:
                    self.operation.watchdog()
                stop.assert_not_called()
                reopen.assert_not_called()
                self.assertFalse(self.operation.marker.exists())
                self.assertEqual(capture.read_json(target / "manifest.json")["capture_state"], "Finalized")

    def test_transport_waits_until_completed_publication_is_reconciled(self):
        with patch.object(sys, "path", [str(Path(capture.__file__).parent), *sys.path]):
            staging = importlib.import_module("staging")
        sealed = self.operation.bundles / self.cut_id
        sealed.mkdir(mode=0o700)
        previous = self.operation.bundles / uuid4().hex
        previous.mkdir(mode=0o700)
        capture.save_json(self.operation.marker, {"cut_id": self.cut_id, "status": "Completed"})
        self.assertEqual(staging.eligible_bundles(self.operation.bundles), [previous])
        self.operation.marker.unlink()
        self.assertCountEqual(staging.eligible_bundles(self.operation.bundles), [sealed, previous])

    def test_aged_finalized_plaintext_emits_alert_and_survives_encryption_failure(self):
        with patch.object(sys, "path", [str(Path(capture.__file__).parent), *sys.path]):
            staging = importlib.import_module("staging")
        staged = self.owned_stage()
        capture.save_json(staged / "manifest.json", {
            "cut_id": self.cut_id, "capture_state": "Finalized", "cut_at": "2000-01-01T00:00:00+00:00",
        })
        sealed = self.operation.bundles / self.cut_id
        staged.rename(sealed)
        queue = Mock()
        queue.capture.side_effect = staging.BackupError("synthetic encryption failure")
        with redirect_stderr(StringIO()) as evidence:
            self.assertEqual(staging.handoff(queue, self.operation.bundles), 1)
        self.assertIn("retention alert", evidence.getvalue())
        queue.capture.assert_called_once_with(sealed)
        self.assertTrue(sealed.is_dir())

    def test_enospc_during_attachment_copy_never_finalizes_and_can_reopen(self):
        stage = self.owned_stage()
        identity = capture.process_info(os.getpid())
        marker = self.marker(identity)
        marker.update(image={}, services={"web": {"id": "synthetic-web"}})
        capture.save_json(self.operation.marker, marker)
        compose = self.operation.compose = Mock()
        compose.run.return_value = b""
        compose.exported_snapshot.return_value = nullcontext("000001AB-1CDEF-1")
        compose.inspect.return_value = {"Config": {}, "State": {"Running": False, "ExitCode": 0}}
        compose.container.return_value = {"Id": "synthetic-web"}
        evidence = {
            "postgres": {"server_version_num": 180007},
            "counts": {"test_transactions_attachment": 1},
            "attachments": [{"storage_key": "f" * 32 + ".pdf"}],
        }

        def postgres(command, **kwargs):
            if b"pg_catalog.pg_stat_activity" in (kwargs.get("input") or b""):
                return b"0"
            if "pg_dump" in command:
                kwargs["stdout"].write(b"PGDMP synthetic")
                return None
            return json.dumps(evidence).encode()

        compose.postgres.side_effect = postgres
        with patch.object(capture, "copy_attachment", side_effect=OSError(errno.ENOSPC, "synthetic full volume")):
            with self.assertRaises(OSError) as caught:
                self.operation.worker(self.cut_id)
        self.assertEqual(caught.exception.errno, errno.ENOSPC)
        self.assertFalse((stage / "manifest.json").exists())
        marker["cancel_monotonic"] = monotonic() - 1
        capture.save_json(self.operation.marker, marker)
        with patch.object(capture, "stop_worker") as stop, patch.object(self.operation, "reopen", return_value=True) as reopen:
            self.operation.watchdog()
        self.assertEqual(stop.call_args.args[0]["status"], "Cancelled")
        self.assertEqual(reopen.call_args.args[0]["status"], "Cancelled")
        self.assertFalse(self.operation.marker.exists())
        self.assertFalse(list(self.operation.bundles.iterdir()))
        unowned = self.operation.incomplete / uuid4().hex
        unowned.mkdir(mode=0o700)
        with capture.locked(self.operation.state / "capture.lock"):
            self.operation.clean_incomplete()
        self.assertFalse(stage.exists())
        self.assertTrue(unowned.is_dir())


if __name__ == "__main__":
    unittest.main()
