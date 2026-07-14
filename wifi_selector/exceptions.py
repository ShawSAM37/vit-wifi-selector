"""Exception hierarchy for :mod:`wifi_selector`.

Every failure mode in the application maps to a specific exception derived from
:class:`WifiSelectorError`. This lets callers (``main``) distinguish between,
for example, "no WLAN adapter present" and "the driver associated with a
different BSSID" and produce accurate, actionable exit codes and messages.

The hierarchy is intentionally shallow and single-responsibility:

    WifiSelectorError
    ├── ConfigurationError        (bad user configuration)
    ├── WlanApiError              (a wlanapi.dll call returned a failure code)
    │   ├── AdapterNotFoundError
    │   └── ScanError
    ├── NetworkNotFoundError      (target SSID / BSSID not visible)
    ├── NoCandidateError          (nothing survived filtering)
    ├── ConnectionError           (WlanConnect failed to associate)
    └── VerificationError         (associated with a different BSSID than desired)
"""

from __future__ import annotations


class WifiSelectorError(Exception):
    """Base class for every error raised by :mod:`wifi_selector`."""


class ConfigurationError(WifiSelectorError):
    """Raised when user-supplied configuration is invalid or inconsistent."""


class WlanApiError(WifiSelectorError):
    """Raised when a Native Wi-Fi API call returns a non-success code.

    Attributes:
        function: Name of the ``wlanapi.dll`` function that failed.
        code: The Win32/WLAN error code returned by the function.
        reason: Human-readable reason string, resolved via
            ``WlanReasonCodeToString`` or ``FormatMessage`` when available.
    """

    def __init__(self, function: str, code: int, reason: str | None = None) -> None:
        self.function = function
        self.code = code
        self.reason = reason
        detail = f" ({reason})" if reason else ""
        super().__init__(f"{function} failed with code 0x{code:08X}{detail}")


class AdapterNotFoundError(WlanApiError):
    """Raised when no usable wireless interface is present or selectable."""


class ScanError(WlanApiError):
    """Raised when an active scan cannot be started or times out."""


class NetworkNotFoundError(WifiSelectorError):
    """Raised when the target SSID (or a required BSSID) is not visible."""


class NoCandidateError(WifiSelectorError):
    """Raised when no BSSID survives the configured hard filters."""


class ConnectionError(WifiSelectorError):  # noqa: A001 - deliberate domain name
    """Raised when the association attempt fails outright."""


class VerificationError(WifiSelectorError):
    """Raised when the post-connect BSSID does not match the desired BSSID."""
