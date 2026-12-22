"""Run the Swift watcher with synthetic state and a harmless helper instead of changing displays."""
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pg27ucdm as pg


class NativeWatch(unittest.TestCase):
    def test_swift_policy(self):
        root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as tmp:
            binary = Path(tmp) / "watch-tests"
            subprocess.run(["/usr/bin/xcrun", "swiftc", "-parse-as-library",
                            "-swift-version", "5", "-D", "WATCH_TESTS",
                            root / "PG27Watch.swift", root / "tests/WatchTests.swift",
                            "-o", binary], check=True)
            subprocess.run([binary], check=True, timeout=10)
            helper = Path(tmp) / "stub.py"
            helper.write_text("import sys\nassert sys.argv[1:] == ['fix']\nraise SystemExit(2)\n")
            # An unconfirmed rollback must stop the watcher instead of retrying.
            result = subprocess.run([binary, sys.executable, helper], timeout=10,
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertEqual(result.stderr.count("Recovery finished (2)"), 1)

    def test_watch_dispatches_before_initializing_the_display_api(self):
        with patch('sys.argv', ['pg27ucdm.py', 'watch']), patch('pg27ucdm.AV') as av, \
             patch('pg27ucdm.watch', side_effect=SystemExit(0)) as watch:
            with self.assertRaises(SystemExit):
                pg.main()
            av.assert_not_called()
            watch.assert_called_once_with()

    def test_manual_copies_share_one_lock(self):
        with tempfile.TemporaryDirectory() as tmp, patch('pg27ucdm.Path.home', return_value=Path(tmp)):
            with pg.exclusive('watch'):
                with self.assertRaises(RuntimeError), pg.exclusive('watch'):
                    self.fail('a second instance acquired the lock')
            with pg.exclusive('watch'):
                pass
