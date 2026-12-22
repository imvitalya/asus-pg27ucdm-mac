#!/usr/bin/python3
"""Install, inspect or remove the per-user macOS LaunchAgent for PG27UCDM."""
import argparse
import os
import plistlib
import subprocess
import sys
import time
from pathlib import Path

LABEL = "io.github.imvitalya.asus-pg27ucdm-mac"
SOURCE = Path(__file__).resolve().with_name("pg27ucdm.py")
LAUNCHCTL = "/bin/launchctl"


class Agent:
    def __init__(self, home):
        library = home / "Library"
        self.script = library / "Application Support/asus-pg27ucdm-mac" / SOURCE.name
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
        if self.plist.exists() or self.script.exists() or self.running():
            raise FileExistsError("Already installed. Run uninstall before reinstalling.")
        for folder in (self.plist.parent, self.script.parent, self.log.parent):
            folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        job = {
            "Label": LABEL,
            "ProgramArguments": [sys.executable, "-I", "-u", str(self.script), "watch"],
            "RunAtLoad": True,
            "ExitTimeOut": 60,
            "StandardOutPath": str(self.log),
            "StandardErrorPath": str(self.log),
        }
        # Do not force a restart if the watcher stops after a failed rollback.
        created = []
        try:
            for path, data in ((self.script, SOURCE.read_bytes()), (self.plist, plistlib.dumps(job))):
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
        if (config.get("Label") != LABEL or
                config.get("ProgramArguments", [])[-2:] != [str(self.script), "watch"]):
            raise ValueError("Unrecognized LaunchAgent. No changes made.")
        if self.running():
            self.ctl("bootout", self.target)
        else:
            # A stopped job can still be registered with launchd.
            query = subprocess.run([LAUNCHCTL, "print", self.target], capture_output=True)
            if query.returncode == 0:
                self.ctl("bootout", self.target)
        self.plist.unlink()
        if self.script.exists() and self.script.read_bytes() == SOURCE.read_bytes():
            self.script.unlink()
        elif self.script.exists():
            print(f"Kept a different version of the script at {self.script}")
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
