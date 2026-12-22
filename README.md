# Two ASUS PG27UCDM displays on a MacBook Pro

**English** · [Русский](README.ru.md)

A macOS workaround for a specific USB-C problem. Both monitors work when plugged in together. If you connect one, wait for a picture, then plug in the other, the second screen stays black.

On the tested **M4 Pro MacBook Pro**, the script brought the second display online without unplugging either cable. Both panels ran at **3840 × 2160 at 120 Hz**. With the login agent running, a delayed second connection recovered automatically in about eight seconds during testing.

## Quick start

Tested on macOS 27.3 with two ROG Swift OLED PG27UCDM monitors, each connected directly to the Mac by USB-C. The monitors had **DSC enabled** and **Type-C Bandwidth set to USB 2.0**. The fix uses Python 3 and the standard library. No third-party dependencies, administrator access or BetterDisplay subscription are required.

The watcher requires Apple's Command Line Tools to compile its Swift executable. If the tools are missing, run `xcode-select --install` and finish the installation. Then open Terminal and run the following commands.

```sh
git clone https://github.com/imvitalya/asus-pg27ucdm-mac.git
cd asus-pg27ucdm-mac
./pg27ucdm.py status
```

Keep the MacBook open for the first test so you can use the built-in screen. With both cables connected and one external display dark, run the one-time fix.

```sh
./pg27ucdm.py fix
./pg27ucdm.py status
```

The active screen may blink briefly. The script leaves a working pair alone. Check the picture on both monitors and the refresh rate in **System Settings → Displays**.

### Reading the result

The script prints status messages in Russian. Look for the pipe assignments and the number of waiting ports.

| What you see | Meaning |
| --- | --- |
| `каналы: ((0, 1),)`, `ожидают: 1` | The first display holds both pipes. The second is waiting. |
| `каналы: ((0,), (1,))`, `ожидают: 0` | Each display has one pipe. |
| `временный EDID до 120 Гц` | A temporary 120 Hz limit is active on this display. |
| `штатный EDID до 240 Гц` | This display still advertises its factory maximum. |

Seeing **120 Hz and 240 Hz** together in `status` is normal. These are advertised limits. Both displays can be running at 120 Hz.

## Start automatically at login

After the one-time test, run these commands from the cloned directory.

```sh
./autostart.py install
./autostart.py status
```

The installer builds the watcher with `xcrun swiftc`, installs it in `~/Library/Application Support/asus-pg27ucdm-mac/`, and starts a per-user LaunchAgent immediately. It runs again when you log in. You can close Terminal.

The Swift watcher uses IOKit to check at startup, after wake, and when an ASUS USB device or DisplayPort connection appears, disappears or changes. It rechecks after a short delay to give the links time to settle. While both ASUS USB devices are connected, it also checks about once a minute. These checks run directly in Swift without launching `ioreg` or Python.

If the suspected failure persists, the watcher runs the Python fix once for that combination of USB device and port IDs. The fix checks the result and attempts to restore the original EDID if verification fails. The watcher stops if it cannot confirm a rollback. To inspect the log, run `tail -n 30 ~/Library/Logs/asus-pg27ucdm-mac.log`.

For a temporary session, run `./pg27ucdm.py watch`. It builds the Swift executable on demand. Press **Ctrl+C** to stop. Use only one watcher at a time. Stop it before running a manual fix or reset.

## Disable autostart and undo the fix

Stopping the watcher leaves any successful override in effect. To remove the login agent and restore the factory EDID, keep both monitors connected and run the following commands from the cloned directory. Skip the first command if you never installed autostart.

```sh
./autostart.py uninstall
./pg27ucdm.py reset
./pg27ucdm.py status
```

If the picture does not return, unplug both USB-C cables and reconnect them together. To update an installed copy, run `./autostart.py uninstall` **before** `git pull --ff-only`, then run `./autostart.py install` again.

## Why it works

Each monitor sends the Mac a list of supported display modes called EDID. These panels advertise 4K at 240 Hz even when macOS is set to 120 Hz. With a delay between connections, the Mac assigned both external display pipes to the first monitor. The second USB-C port signaled that a display was attached, but the driver reported `no available UFP` and left it pending.

The script checks both USB-C signals, the two ASUS USB devices, the pipe allocation and the active display's EDID. It removes the 240 Hz timing from an in-memory copy, updates the advertised limits and checksums, and applies that copy to the first screen through IOKit. The original 4K 120 Hz timing and HDR data stay intact. The monitor firmware and stored EDID are untouched.

The script checks that both links come up with separate pipes. If verification fails, it attempts to restore the original EDID. This uses a **private macOS API** and a specific USB-C EDID profile. Different firmware, Macs, docks or macOS updates may be incompatible. The script refuses to modify an unrecognized profile.

[ASUS manual, USB-C settings](https://dlcdnets.asus.com/pub/ASUS/LCD%20Monitors/PG27UCDM/ASUS_PG27UCDM_UM-EN.pdf#page=38) · [Apple display limits](https://support.apple.com/en-us/149474) · [Related M4 Pro investigation with another monitor](https://github.com/eternitytx/DisplayPilot/blob/main/docs/mac-4k160-dual-display.md)

## Tests

```sh
/usr/bin/python3 -m unittest discover -s tests
```

The tests use sample display data and a temporary home directory. They do not change display settings or load a real LaunchAgent.
