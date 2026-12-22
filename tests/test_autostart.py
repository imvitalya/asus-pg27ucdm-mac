"""Exercise a temporary home directory, without loading a real LaunchAgent."""
import plistlib
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

import autostart


class Autostart(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="test pg27 ")
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        self.agent = autostart.Agent(self.home)
        self.agent.ctl = Mock()
        self.agent.running = Mock(return_value=False)

    def test_install_uses_a_standalone_copy_and_starts_watch(self):
        self.agent.install()
        config = plistlib.loads(self.agent.plist.read_bytes())
        self.assertEqual(config["Label"], autostart.LABEL)
        self.assertEqual(config["ProgramArguments"],
                         [sys.executable, "-I", "-u", str(self.agent.script), "watch"])
        self.assertTrue(config["RunAtLoad"])
        self.assertFalse(config.get("KeepAlive", False))
        self.assertEqual(self.agent.script.read_bytes(), autostart.SOURCE.read_bytes())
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
        self.assertFalse(self.agent.script.exists())
        self.assertEqual(extra.read_text(), "keep")

    def test_install_refuses_existing_script(self):
        self.agent.script.parent.mkdir(parents=True)
        self.agent.script.write_text("local edits")
        with self.assertRaises(FileExistsError):
            self.agent.install()
        self.assertEqual(self.agent.script.read_text(), "local edits")
        self.agent.ctl.assert_not_called()

    def test_failed_bootstrap_cleans_up_only_new_files(self):
        self.agent.ctl.side_effect = RuntimeError("bootstrap rejected")
        with self.assertRaises(RuntimeError):
            self.agent.install()
        self.assertFalse(self.agent.plist.exists())
        self.assertFalse(self.agent.script.exists())

    def test_uninstall_preserves_unrecognized_plist(self):
        self.agent.plist.parent.mkdir(parents=True)
        self.agent.plist.write_bytes(plistlib.dumps({"Label": "unrelated"}))
        with self.assertRaises(ValueError):
            self.agent.uninstall()
        self.assertTrue(self.agent.plist.exists())
        self.agent.ctl.assert_not_called()


if __name__ == "__main__":
    unittest.main()
