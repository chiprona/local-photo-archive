"""Synthetic filesystem and ledger tests. No Photos library or external drive."""
import contextlib
import sqlite3
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

from photo_archive import core
from photo_archive.__main__ import parse_count, validate_export


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.archive_path = self.root / "archive"
        self.archive_path.mkdir()
        self.stage = self.root / "stage"
        self.stage.mkdir()
        self.metadata = self.root / "metadata"
        self.metadata.mkdir()
        self.archive = core.Archive(self.archive_path, self.archive_path.stat().st_dev)
        self.identity = {"volume_uuid": "synthetic", "folder": "archive",
                         "start_month": "2020-01"}
        self.ledger = self.root / "ledger.sqlite3"
        core.initialise(self.ledger, self.identity)
        self.db = core.connect(self.ledger, self.identity)
        self.addCleanup(self.db.close)
        self.month = "2020-01"

    def write(self, root, rel, data):
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        return p

    def staged(self, suffix="00.HEIC", data=b"synthetic-image"):
        return self.write(self.stage, f"2020/2020-01/2020-01-03 10-00-{suffix}", data)

    def plan(self):
        return core.plan(self.db, self.archive, core.prepare(self.stage, self.month))

    def test_calendar_boundary_and_catchup(self):
        self.assertEqual(list(core.closed_months("2025-11", date(2026, 2, 1))),
                         ["2025-11", "2025-12", "2026-01"])
        self.assertEqual(list(core.closed_months("2026-02", date(2026, 2, 28))), [])

    def test_historical_duplicate_at_different_path(self):
        self.staged()
        self.write(self.archive_path, "old/different-name.jpg", b"synthetic-image")
        self.assertEqual(self.plan()[0]["action"], "MATCHED_HISTORICAL")

    def test_same_size_not_duplicate(self):
        self.staged(data=b"aaa")
        self.write(self.archive_path, "old/a.jpg", b"bbb")
        self.assertEqual(self.plan()[0]["action"], "COPY_NEW")

    def test_collision_preserves_existing_file(self):
        source = self.staged()
        old = self.write(self.archive_path, source.relative_to(self.stage), b"other")
        rows = self.plan()
        self.assertEqual(rows[0]["action"], "COPY_COLLISION")
        core.apply(self.db, self.archive, self.stage, self.month, "one", rows)
        self.assertEqual(old.read_bytes(), b"other")
        self.assertEqual((self.archive_path / rows[0]["destination"]).read_bytes(),
                         source.read_bytes())

    def test_duplicate_staging_and_verified_copy(self):
        self.staged()
        self.staged("01.HEIC")
        rows = self.plan()
        self.assertEqual([r["action"] for r in rows], ["COPY_NEW", "DUPLICATE_STAGED"])
        core.apply(self.db, self.archive, self.stage, self.month, "one", rows)
        self.assertEqual(len(list(core.files(self.archive_path))), 1)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM content").fetchone()[0], 1)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM completed_months").fetchone()[0], 1)

    def test_exclusion_and_missing_are_not_restored(self):
        self.staged()
        rows = self.plan()
        core.apply(self.db, self.archive, self.stage, self.month, "one", rows)
        target = self.archive_path / rows[0]["destination"]
        target.unlink()  # synthetic fixture only; application never removes media
        self.assertEqual(self.plan()[0]["action"], "PREVIOUSLY_ARCHIVED_MISSING")
        core.exclude(self.db, rows[0]["sha256"])
        self.assertEqual(self.plan()[0]["action"], "EXCLUDED")
        self.assertFalse(target.exists())

    def test_ledger_keeps_verified_location(self):
        self.staged()
        core.apply(self.db, self.archive, self.stage, self.month, "one", self.plan())
        self.assertEqual(self.plan()[0]["action"], "ALREADY_ARCHIVED")

    def test_exclusive_copy_refuses_overwrite(self):
        source = self.staged()
        relative = source.relative_to(self.stage)
        target = self.write(self.archive_path, relative, b"preserve")
        with self.assertRaises(FileExistsError):
            self.archive.copy(source, relative, core.sha256(source))
        self.assertEqual(target.read_bytes(), b"preserve")

    def test_changed_source_stops_before_copy(self):
        source = self.staged()
        rows = self.plan()
        source.write_bytes(b"changed")
        with self.assertRaises(RuntimeError):
            core.apply(self.db, self.archive, self.stage, self.month, "one", rows)
        self.assertEqual(list(core.files(self.archive_path)), [])
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM completed_months").fetchone()[0], 0)

    def test_partial_run_keeps_verified_history(self):
        self.staged()
        self.staged("01.HEIC", b"second")
        rows = self.plan()
        original_copy = self.archive.copy
        def fail_second(source, relative, digest):
            if "01.HEIC" in str(source):
                raise OSError("synthetic write failure")
            return original_copy(source, relative, digest)
        with patch.object(self.archive, "copy", fail_second):
            with self.assertRaises(OSError):
                core.apply(self.db, self.archive, self.stage, self.month, "one", rows)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM completed_months").fetchone()[0], 0)
        self.assertEqual([r["action"] for r in self.plan()], ["ALREADY_ARCHIVED", "COPY_NEW"])
        core.apply(self.db, self.archive, self.stage, self.month, "retry", self.plan())
        self.assertEqual(len(list(core.files(self.archive_path))), 2)

    def test_snapshot_matches_ledger(self):
        self.staged()
        core.apply(self.db, self.archive, self.stage, self.month, "one", self.plan())
        path, digest = core.snapshot(self.db, self.metadata, self.archive.device)
        self.assertEqual(digest, core.sha256(path))
        with contextlib.closing(core.connect(path, self.identity)) as replica:
            self.assertEqual(replica.execute("SELECT COUNT(*) FROM content").fetchone()[0], 1)
        second, _ = core.snapshot(self.db, self.metadata, self.archive.device)
        self.assertNotEqual(path, second)

    def test_invalid_month_path_and_empty_file(self):
        self.staged(data=b"")
        with self.assertRaises(RuntimeError):
            self.plan()
        with self.assertRaises(ValueError):
            core.relative_path("../outside")
        with self.assertRaises(ValueError):
            core.month_date("2026-13")

    def test_ledger_identity_and_no_reinitialisation(self):
        with self.assertRaises(FileExistsError):
            core.initialise(self.ledger, self.identity)
        with self.assertRaises(RuntimeError):
            core.connect(self.ledger, {**self.identity, "folder": "wrong"})
        with self.assertRaises(RuntimeError):
            core.connect(self.root / "absent.sqlite3", self.identity)

    def test_symlink_destination_rejected(self):
        source = self.staged()
        rel = source.relative_to(self.stage)
        outside = self.root / "outside"
        outside.mkdir()
        (self.archive_path / "2020").symlink_to(outside, target_is_directory=True)
        with self.assertRaises(RuntimeError):
            self.archive.copy(source, rel, core.sha256(source))
        self.assertEqual(list(outside.iterdir()), [])

    def test_wrong_device_rejected(self):
        with self.assertRaises(RuntimeError):
            core.Archive(self.archive_path, self.archive.device + 1)

    def test_export_validation(self):
        self.assertEqual(parse_count("Processing database...\n48\n"), 48)
        report = self.write(self.root, "report.csv", b"synthetic")
        result = "Processed: 48 photos, exported: 53, updated: 0, skipped: 0, missing: 0, error: 0"
        validate_export(result, 48, report)
        with self.assertRaises(RuntimeError):
            validate_export(result.replace("missing: 0", "missing: 1"), 48, report)

    def test_no_current_month_closure(self):
        with self.assertRaises(RuntimeError):
            core.apply(self.db, self.archive, self.stage,
                       date.today().strftime("%Y-%m"), "current", [])


if __name__ == "__main__":
    unittest.main()
