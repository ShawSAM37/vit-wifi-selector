"""wifi_selector — connect a Windows host to the best BSSID of a target SSID.

This package drives the Windows Native Wi-Fi API (``wlanapi.dll``) through
``ctypes`` to scan, enumerate every BSSID of a configured SSID, score them, and
attempt to associate with the highest-ranked access point.

The lifecycle is single-shot: scan -> evaluate -> connect -> verify -> exit.
There is no daemon, no scheduled task, and no background process.

See ``docs/`` for the architecture, WLAN API deep dive, Information Element
reference, scoring model, and the documented Windows roaming limitations.
"""

from __future__ import annotations

__all__ = ["__version__"]

__version__ = "1.0.0"
