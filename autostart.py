#!/usr/bin/python3
"""Install, inspect or remove the per-user macOS LaunchAgent for PG27UCDM."""
import argparse
import hashlib
import os
import plistlib
import subprocess
import sys
import tempfile
import time
from pathlib import Path

LABEL = "io.github.imvitalya.asus-pg27ucdm-mac"
SOURCE = Path(__file__).resolve().with_name("pg27ucdm.py")
SWIFT = SOURCE.with_name("PG27Watch.swift")
# The Python-only installer in 9321a24 did not store checksums.
LEGACY_SHA256 = "c528ed14314d7a3c2b2798740cd01ec4c47fe8a18812c13671347014fa513feb"
LAUNCHCTL = "/bin/launchctl"


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


class Agent:
    def __init__(self, home):
        library = home / "Library"
        self.script = library / "Application Support/asus-pg27ucdm-mac" / SOURCE.name
        self.watcher = self.script.with_name("pg27watch")
        self.receipt = self.script.with_name("installed.plist")
        self.plist = library / "LaunchAgents" / (LABEL + ".plist")
        self.log = library / "Logs/asus-pg27ucdm-mac.log"
        self.domain = f"gui/{os.getuid()}"
        self.target = f"{self.domain}/{LABEL}"

    def ctl(self, *args):
        subprocess.run([LAUNCHCTL, *args], check=True)

    def running(self):
        result = subprocess.run([LAUNCHCTL, "print", self.target], capture_output=True, text=True)
        return result.returncode == 0 and "state = running" in result.stdout.split("arguments = {")[0]

    def install(self):
        files = (self.plist, self.script, self.watcher, self.receipt)
        if any(path.exists() for path in files) or self.running():
            raise FileExistsError("Already installed. Run uninstall before reinstalling.")
        for folder in (self.plist.parent, self.script.parent, self.log.parent):
            folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        job = {
            "Label": LABEL,
            "ProgramArguments": [str(self.watcher), sys.executable, str(self.script)],
            "RunAtLoad": True,
            "ExitTimeOut": 60,
            "StandardOutPath": str(self.log),
            "StandardErrorPath": str(self.log),
        }
        # Do not force a restart if the watcher stops after a failed rollback.
        created = []
        try:
            # Build privately, then publish without overwriting an existing executable.
            with tempfile.TemporaryDirectory(dir=self.script.parent) as folder:
                binary = Path(folder) / self.watcher.name
                subprocess.run(["/usr/bin/xcrun", "swiftc", "-swift-version", "5", "-O",
                                "-parse-as-library", SWIFT, "-o", binary], check=True)
                os.link(binary, self.watcher)
                created.append(self.watcher)
            script = SOURCE.read_bytes()
            hashes = {self.watcher.name: sha256(self.watcher),
                      self.script.name: hashlib.sha256(script).hexdigest()}
            for path, data in ((self.script, script), (self.receipt, plistlib.dumps(hashes)),
                               (self.plist, plistlib.dumps(job))):
                with path.open("xb") as stream:
                    created.append(path)
                    stream.write(data)
            self.ctl("bootstrap", self.domain, self.plist)
        except Exception:
            for path in reversed(created):
                path.unlink(missing_ok=True)
            raise

    def uninstall(self):
        config = plistlib.loads(self.plist.read_bytes())
        args = config.get("ProgramArguments", [])
        legacy = len(args) == 5 and args[1:] == ["-I", "-u", str(self.script), "watch"]
        native = len(args) == 3 and args[0] == str(self.watcher) and args[2] == str(self.script)
        if config.get("Label") != LABEL or not (legacy or native):
            raise ValueError("Unrecognized LaunchAgent. No changes made.")
        if legacy:
            hashes = {self.script.name: LEGACY_SHA256}
        else:
            hashes = plistlib.loads(self.receipt.read_bytes())
            if not isinstance(hashes, dict) or set(hashes) != {self.watcher.name, self.script.name}:
                raise ValueError("Unrecognized install receipt. No changes made.")
        if self.running():
            self.ctl("bootout", self.target)
        else:
            # A stopped job can still be registered with launchd.
            query = subprocess.run([LAUNCHCTL, "print", self.target], capture_output=True)
            if query.returncode == 0:
                self.ctl("bootout", self.target)
        self.plist.unlink()
        for name, digest in hashes.items():
            path = self.script.with_name(name)
            if path.is_file() and not path.is_symlink() and sha256(path) == digest:
                path.unlink()
            elif path.exists():
                print(f"Kept a modified file at {path}")
        if native:
            self.receipt.unlink()
        if self.script.parent.is_dir() and not any(self.script.parent.iterdir()):
            self.script.parent.rmdir()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("install", "status", "uninstall"))
    action = parser.parse_args().action
    if sys.platform != "darwin" or os.getuid() == 0:
        sys.exit("Run from a regular macOS user account without sudo.")
    agent = Agent(Path.home())
    if action == "uninstall":
        agent.uninstall()
        print("Autostart removed. The current EDID has not been reset.")
        return
    if action == "install":
        subprocess.run([sys.executable, "-I", str(SOURCE), "status"], check=True)
        agent.install()
        time.sleep(1)
    if not agent.running():
        sys.exit(f"Watcher is not running. Check {agent.log}")
    print(f"Watcher is running. Log: {agent.log}")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, plistlib.InvalidFileException, subprocess.CalledProcessError) as exc:
        sys.exit(str(exc))
