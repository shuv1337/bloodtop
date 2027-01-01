"""Adversarial contract tests for the Python harness (no compiler needed)."""
import contextlib
import io
import json
import pathlib
import tempfile
import unittest
from unittest import mock

import run_candidate as runner


class ScratchTests(unittest.TestCase):
    def test_nonexistent_path_can_be_claimed_only_once(self):
        with tempfile.TemporaryDirectory() as root:
            work = pathlib.Path(root) / "new"
            self.assertEqual(runner.create_work(work), work.resolve())
            with self.assertRaises(runner.HarnessError):
                runner.create_work(work)

    def test_occupied_directory_and_symlink_are_refused_without_mutation(self):
        with tempfile.TemporaryDirectory() as root:
            root = pathlib.Path(root)
            source = root / "src"
            source.mkdir()
            sentinel = source / "keep.blood"
            sentinel.write_text("important")
            link = root / "alias"
            link.symlink_to(source, target_is_directory=True)
            dangling = root / "dangling"
            dangling.symlink_to(root / "uncreated")
            for path in (root, source, link, dangling):
                with self.subTest(path=path), self.assertRaises(runner.HarnessError):
                    runner.create_work(path)
            self.assertEqual(sentinel.read_text(), "important")
            self.assertFalse((root / "uncreated").exists())
            self.assertTrue(dangling.is_symlink())

    def test_repo_overlap_is_refused_without_invoking_probe(self):
        with tempfile.TemporaryDirectory() as root:
            repo = pathlib.Path(root)
            with mock.patch.object(runner, "REPO", repo):
                with self.assertRaises(runner.HarnessError):
                    runner.create_work(repo / "new")
                self.assertFalse((repo / "new").exists())

    def test_probe_itself_does_not_delete_existing_src(self):
        with tempfile.TemporaryDirectory() as root:
            root = pathlib.Path(root)
            src = root / "src"
            src.mkdir()
            sentinel = src / "keep.blood"
            sentinel.write_text("important")
            with self.assertRaises(FileExistsError):
                runner.Probe(root, False).build()
            self.assertEqual(sentinel.read_text(), "important")


class ResultTests(unittest.TestCase):
    def test_strict_rejects_skip_even_without_fail_or_missing(self):
        def skipped(_probe, suite):
            suite.add("skip", runner.SKIP, "value", "not evaluated")

        def passing(_probe, suite):
            suite.add("pass", runner.PASS, "value", "value")

        for status, check in ((1, skipped), (0, passing)):
            with self.subTest(status=status), tempfile.TemporaryDirectory() as root:
                args = ["run_candidate.py", "--strict", "--known-gaps", str(pathlib.Path(root)/"none.json")]
                with mock.patch.object(runner.sys, "argv", args), \
                     mock.patch.object(runner.Probe, "build"), \
                     mock.patch.object(runner, "run_net", check), \
                     mock.patch.object(runner, "run_disk", lambda *_: None), \
                     mock.patch.object(runner, "run_sensors", lambda *_: None), \
                     mock.patch.object(runner, "run_text", lambda *_: None), \
                     contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(runner.main(), status)

    def test_unexpected_mount_is_a_failure_not_harness_crash(self):
        got = {
            "panel": [], "mounts": [{"path": "/unexpected", "id": "8:9"}],
            "tracks": [], "rates": [], "disk_ids": [], "statvfs_shim": False,
            "physical": {"devices": [], "read_kib_s": 0, "write_kib_s": 0},
        }
        with tempfile.TemporaryDirectory() as root:
            probe = mock.Mock(work=pathlib.Path(root))
            probe.run.return_value = got
            suite = runner.Suite()
            runner.run_disk(probe, suite)
        checks = {c["id"]: c for c in suite.checks}
        self.assertEqual(checks["disk-fs-totals/mount-rows"]["status"], runner.FAIL)
        self.assertIn("disk-fs-totals/assert:btrfs_multi_device_io_counts_members_once", checks)

    def test_ipv6_metric_fixture_kills_decimal_only_mutant(self):
        base = runner.FIX / "ipv6-default-route"
        exp = json.loads((base / "expected.json").read_text())
        case = next(c for c in exp["cases"] if c["id"] == "ipv4_has_only_subnet_route_uses_ipv6_lowest_metric")
        rows = (base / case["ipv6_route"]).read_text().splitlines()

        def select(radix):
            candidates = []
            for row in rows:
                fields = row.split()
                if fields[0] != "0"*32 or fields[1] != "00":
                    continue
                try:
                    metric = int(fields[5], radix)
                except ValueError:
                    continue
                candidates.append((metric, fields[-1]))
            return min(candidates)[1]

        self.assertEqual(select(16), case["expected_default_interface"])
        self.assertNotEqual(select(10), case["expected_default_interface"])


if __name__ == "__main__":
    unittest.main()
