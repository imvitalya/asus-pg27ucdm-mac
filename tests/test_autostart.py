"""Exercise a temporary home directory, without loading a real LaunchAgent."""
import hashlib
import os
import plistlib
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import autostart


class Autostart(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="test pg27 ")
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        self.agent = autostart.Agent(self.home)
        self.agent.ctl = Mock()
        self.agent.running = Mock(return_value=False)
        self.watcher = self.agent.script.with_name("pg27watch")
        compiler = patch("autostart.subprocess.run", side_effect=self.compile)
        self.compiler = compiler.start()
        self.addCleanup(compiler.stop)

    def compile(self, args, *, check):
        self.assertTrue(check)
        self.assertEqual(args[:2], ["/usr/bin/xcrun", "swiftc"])
        self.assertIn("-parse-as-library", args)
        self.assertIn("-O", args)
        self.assertEqual(args[args.index("-swift-version") + 1], "5")
        self.assertIn(str(autostart.SOURCE.with_name("PG27Watch.swift")), list(map(str, args)))
        output = Path(args[args.index("-o") + 1])
        output.write_bytes(b"compiled watcher")
        output.chmod(0o755)

    def test_install_starts_native_watcher_with_a_standalone_copy(self):
        self.agent.install()
        config = plistlib.loads(self.agent.plist.read_bytes())
        self.assertEqual(config["Label"], autostart.LABEL)
        self.assertEqual(config["ProgramArguments"],
                         [str(self.watcher), sys.executable, str(self.agent.script)])
        self.assertTrue(config["RunAtLoad"])
        self.assertFalse(config.get("KeepAlive", False))
        self.assertEqual(self.agent.script.read_bytes(), autostart.SOURCE.read_bytes())
        self.assertEqual(self.watcher.read_bytes(), b"compiled watcher")
        self.assertTrue(os.access(self.watcher, os.X_OK))
        self.agent.ctl.assert_called_once_with("bootstrap", self.agent.domain, self.agent.plist)

    def test_uninstall_only_removes_its_own_files_and_does_not_reset_displays(self):
        self.agent.install()
        extra = self.agent.script.with_name("local.txt")
        extra.write_text("keep")
        self.agent.running.return_value = True
        self.agent.ctl.reset_mock()
        self.agent.uninstall()
        self.agent.ctl.assert_called_once_with("bootout", self.agent.target)
        self.assertFalse(self.agent.plist.exists())
        self.assertEqual(list(extra.parent.iterdir()), [extra])
        self.assertEqual(extra.read_text(), "keep")

    def test_uninstall_preserves_replaced_files(self):
        self.agent.install()
        self.watcher.write_text("replacement")
        self.agent.script.write_text("local edits")
        self.agent.running.return_value = True
        with patch("builtins.print"):
            self.agent.uninstall()
        self.assertEqual(self.watcher.read_text(), "replacement")
        self.assertEqual(self.agent.script.read_text(), "local edits")

    def legacy_install(self, script):
        self.agent.script.parent.mkdir(parents=True)
        self.agent.script.write_bytes(script)
        self.agent.plist.parent.mkdir(parents=True)
        self.agent.plist.write_bytes(plistlib.dumps({
            "Label": autostart.LABEL,
            "ProgramArguments": [sys.executable, "-I", "-u", str(self.agent.script), "watch"],
        }))
        self.agent.running.return_value = True

    def test_uninstall_after_update_removes_only_the_known_legacy_script(self):
        self.legacy_install(b"old version")
        self.watcher.write_text("unrelated")
        old_digest = hashlib.sha256(b"old version").hexdigest()
        with patch.object(autostart, "LEGACY_SHA256", old_digest), patch("builtins.print"):
            self.agent.uninstall()
        self.assertFalse(self.agent.plist.exists())
        self.assertFalse(self.agent.script.exists())
        self.assertEqual(self.watcher.read_text(), "unrelated")

    def test_uninstall_preserves_modified_legacy_script(self):
        self.legacy_install(b"local edits")
        with patch("builtins.print"):
            self.agent.uninstall()
        self.assertEqual(self.agent.script.read_bytes(), b"local edits")

    def test_install_refuses_existing_script(self):
        self.agent.script.parent.mkdir(parents=True)
        self.agent.script.write_text("local edits")
        with self.assertRaises(FileExistsError):
            self.agent.install()
        self.assertEqual(self.agent.script.read_text(), "local edits")
        self.agent.ctl.assert_not_called()

    def test_install_refuses_existing_watcher(self):
        self.watcher.parent.mkdir(parents=True)
        self.watcher.write_text("local program")
        with self.assertRaises(FileExistsError):
            self.agent.install()
        self.assertEqual(self.watcher.read_text(), "local program")
        self.agent.ctl.assert_not_called()

    def test_failed_compile_removes_partial_output(self):
        def fail(args, *, check):
            self.compile(args, check=check)
            raise subprocess.CalledProcessError(1, args)

        self.compiler.side_effect = fail
        with self.assertRaises(subprocess.CalledProcessError):
            self.agent.install()
        self.assertFalse(self.agent.plist.exists())
        self.assertEqual(list(self.watcher.parent.iterdir()), [])
        self.agent.ctl.assert_not_called()

    def test_failed_bootstrap_cleans_up_only_new_files(self):
        self.agent.ctl.side_effect = RuntimeError("bootstrap rejected")
        with self.assertRaises(RuntimeError):
            self.agent.install()
        self.assertFalse(self.agent.plist.exists())
        self.assertEqual(list(self.watcher.parent.iterdir()), [])

    def test_uninstall_rejects_a_receipt_that_names_an_unrelated_file(self):
        self.agent.install()
        self.agent.running.return_value = True
        self.agent.ctl.reset_mock()
        extra = self.watcher.with_name("local.txt")
        extra.write_text("keep")
        self.agent.receipt.write_bytes(plistlib.dumps({
            extra.name: hashlib.sha256(b"keep").hexdigest(),
        }))
        with self.assertRaises(ValueError):
            self.agent.uninstall()
        self.assertTrue(self.agent.plist.exists())
        self.assertEqual(extra.read_text(), "keep")
        self.agent.ctl.assert_not_called()

    def test_uninstall_preserves_unrecognized_plist(self):
        self.agent.plist.parent.mkdir(parents=True)
        self.agent.plist.write_bytes(plistlib.dumps({"Label": "unrelated"}))
        with self.assertRaises(ValueError):
            self.agent.uninstall()
        self.assertTrue(self.agent.plist.exists())
        self.agent.ctl.assert_not_called()


if __name__ == "__main__":
    unittest.main()
