"""Entry-point script for the GUI (used by PyInstaller and direct runs).

Equivalent to ``python -m wifi_selector.gui`` but importable as a plain script,
which is what ``build_exe.bat`` feeds to PyInstaller to produce a standalone
``WiFiSelector.exe``.

It is hardened so a **packaged** build can never fail silently. Under a
``--windowed`` PyInstaller exe there is no console, so any unhandled exception
would otherwise vanish and the app would appear to "do nothing". Here we:

* enable :mod:`faulthandler` to dump low-level faults (e.g. a bad ctypes call);
* catch every startup exception, write a full report to a crash log, and show
  it in a dialog box so the user always sees *something*.

The crash log lives at ``%LOCALAPPDATA%\\WiFiSelector\\crash.log``. Its presence
is itself a useful signal when debugging on another PC:

* log exists  -> Python ran and raised; read the log for the cause.
* log absent  -> the OS blocked the exe before it started (SmartScreen /
  antivirus quarantine). Fix that at the OS level, not in the app.
"""

from __future__ import annotations

import os
import sys
import time
import traceback


def _crash_dir() -> str:
    """Return a writable directory for the crash log."""
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    candidate = os.path.join(base, "WiFiSelector")
    try:
        os.makedirs(candidate, exist_ok=True)
        return candidate
    except OSError:
        if getattr(sys, "frozen", False):
            return os.path.dirname(sys.executable)
        return os.getcwd()


_CRASH_LOG = os.path.join(_crash_dir(), "crash.log")
# faulthandler needs a file open *now* to dump hard faults into, which would
# create it empty on every run. Keep it separate from crash.log so that
# crash.log exists ONLY when a real Python exception was caught (see module doc).
_FAULT_LOG = os.path.join(_crash_dir(), "fault.log")


def _write_crash(header: str, body: str) -> None:
    try:
        with open(_CRASH_LOG, "a", encoding="utf-8") as fh:
            fh.write("\n" + "=" * 70 + "\n")
            fh.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}  {header}\n")
            fh.write(body + "\n")
    except OSError:
        pass


def _enable_faulthandler() -> None:
    try:
        import faulthandler

        # Keep the file open for the process lifetime so faults can be written.
        fh = open(_FAULT_LOG, "a", encoding="utf-8")  # noqa: SIM115
        faulthandler.enable(file=fh)
    except Exception:  # noqa: BLE001 - diagnostics must never crash startup
        pass


def _show_error(message: str) -> None:
    """Best-effort error dialog (works even under a windowed build)."""
    try:
        import tkinter as tk
        from tkinter import messagebox

        root = tk.Tk()
        root.withdraw()
        messagebox.showerror("Wi-Fi Selector - startup error", message)
        root.destroy()
    except Exception:  # noqa: BLE001
        # As a last resort print to whatever stdout exists (console builds).
        try:
            print(message)
        except Exception:  # noqa: BLE001
            pass


def main() -> int:
    _enable_faulthandler()
    try:
        from wifi_selector.gui import main as gui_main

        return gui_main()
    except BaseException as exc:  # noqa: BLE001 - last line of defence
        tb = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
        _write_crash(repr(exc), tb)
        _show_error(
            f"The app could not start:\n\n{exc}\n\n"
            f"A full report was saved to:\n{_CRASH_LOG}"
        )
        # In a console (debug) build, keep the window open so the user can read it.
        try:
            if sys.stdin is not None and sys.stdin.isatty():
                input("\nPress Enter to close...")
        except Exception:  # noqa: BLE001
            pass
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
