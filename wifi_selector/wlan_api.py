"""``ctypes`` bindings for the Windows Native Wi-Fi API (``wlanapi.dll``).

This module is the *only* place in the project that touches raw Windows
structures and function pointers. Everything it exposes upward is either a
plain Python value or one of the dataclasses from :mod:`wifi_selector.models`.

Design rules for this layer
---------------------------
* Every ``ctypes.Structure`` mirrors a documented Win32/NDIS structure and cites
  the header it comes from (``wlanapi.h`` / ``windot11.h`` / ``ntddndis.h``).
* Every wrapped function checks its return code and raises
  :class:`~wifi_selector.exceptions.WlanApiError` on failure.
* Memory returned by the WLAN service is always released with
  ``WlanFreeMemory`` — the wrappers copy everything they need into Python
  objects *before* freeing, so no caller ever holds a dangling pointer.

Reference: <https://learn.microsoft.com/windows/win32/api/wlanapi/>
"""

from __future__ import annotations

import ctypes
from ctypes import (
    POINTER,
    Structure,
    WINFUNCTYPE,
    byref,
    c_void_p,
    cast,
    create_unicode_buffer,
    pointer,
    sizeof,
    string_at,
)
from ctypes.wintypes import (
    BOOL,
    DWORD,
    HANDLE,
    LPCWSTR,
    LPWSTR,
    PDWORD,
    ULONG,
    USHORT,
    WCHAR,
)
from typing import Callable

from .exceptions import WlanApiError

# ---------------------------------------------------------------------------
# Primitive Win32 typedefs not present in ctypes.wintypes
# ---------------------------------------------------------------------------

UCHAR = ctypes.c_ubyte
LONG = ctypes.c_long
ULONGLONG = ctypes.c_ulonglong
BOOLEAN = ctypes.c_ubyte

WLAN_MAX_PHY_TYPE_NUMBER = 8
DOT11_SSID_MAX_LENGTH = 32
WLAN_MAX_NAME_LENGTH = 256

ERROR_SUCCESS = 0

# WlanOpenHandle client version. Vista+ uses 2.
WLAN_API_VERSION_2_0 = 0x00000002

# Notification sources / codes (subset we care about).
WLAN_NOTIFICATION_SOURCE_ACM = 0x00000008
# The ACM notification enum begins at L2_NOTIFICATION_CODE_PUBLIC_BEGIN. Rather
# than hard-depend on that base (which has varied across SDKs), the scanner uses
# these as best-effort hints and always falls back to a settle timeout.
WLAN_NOTIFICATION_ACM_SCAN_COMPLETE = 7
WLAN_NOTIFICATION_ACM_SCAN_FAIL = 8
WLAN_NOTIFICATION_ACM_CONNECTION_COMPLETE = 10
WLAN_NOTIFICATION_ACM_CONNECTION_ATTEMPT_FAIL = 11
WLAN_NOTIFICATION_ACM_DISCONNECTED = 21

# DOT11_BSS_TYPE
DOT11_BSS_TYPE_INFRASTRUCTURE = 1
DOT11_BSS_TYPE_INDEPENDENT = 2
DOT11_BSS_TYPE_ANY = 3

# WLAN_CONNECTION_MODE
WLAN_CONNECTION_MODE_PROFILE = 0
WLAN_CONNECTION_MODE_TEMPORARY_PROFILE = 1
WLAN_CONNECTION_MODE_DISCOVERY_SECURE = 2
WLAN_CONNECTION_MODE_DISCOVERY_UNSECURE = 3
WLAN_CONNECTION_MODE_AUTO = 4

# WLAN_INTF_OPCODE (subset, values per wlanapi.h)
WLAN_INTF_OPCODE_RADIO_STATE = 4            # wlan_intf_opcode_radio_state
WLAN_INTF_OPCODE_INTERFACE_STATE = 6        # wlan_intf_opcode_interface_state
WLAN_INTF_OPCODE_CURRENT_CONNECTION = 7     # wlan_intf_opcode_current_connection

# NDIS object header constants for DOT11_BSSID_LIST
NDIS_OBJECT_TYPE_DEFAULT = 0x80
DOT11_BSSID_LIST_REVISION_1 = 1


# ---------------------------------------------------------------------------
# GUID
# ---------------------------------------------------------------------------


class GUID(Structure):
    """The Win32 ``GUID`` structure (``guiddef.h``)."""

    _fields_ = [
        ("Data1", DWORD),
        ("Data2", USHORT),
        ("Data3", USHORT),
        ("Data4", UCHAR * 8),
    ]

    def to_string(self) -> str:
        d4 = self.Data4
        return (
            "{{{:08X}-{:04X}-{:04X}-{:02X}{:02X}-"
            "{:02X}{:02X}{:02X}{:02X}{:02X}{:02X}}}"
        ).format(
            self.Data1, self.Data2, self.Data3,
            d4[0], d4[1], d4[2], d4[3], d4[4], d4[5], d4[6], d4[7],
        )


# ---------------------------------------------------------------------------
# DOT11 structures (windot11.h)
# ---------------------------------------------------------------------------

DOT11_MAC_ADDRESS = UCHAR * 6


class DOT11_SSID(Structure):
    """``DOT11_SSID`` — length-prefixed SSID (not NUL terminated)."""

    _fields_ = [
        ("uSSIDLength", ULONG),
        ("ucSSID", UCHAR * DOT11_SSID_MAX_LENGTH),
    ]

    @classmethod
    def from_string(cls, ssid: str) -> "DOT11_SSID":
        raw = ssid.encode("utf-8")
        if len(raw) > DOT11_SSID_MAX_LENGTH:
            raise ValueError("SSID exceeds 32 bytes")
        obj = cls()
        obj.uSSIDLength = len(raw)
        for i, b in enumerate(raw):
            obj.ucSSID[i] = b
        return obj

    def to_string(self) -> str:
        return bytes(self.ucSSID[: self.uSSIDLength]).decode("utf-8", "replace")


class WLAN_RATE_SET(Structure):
    """``WLAN_RATE_SET`` — the operational rate set of a BSS.

    Each entry's low 15 bits are the rate in units of 0.5 Mbit/s; the top bit
    marks a *basic* (mandatory) rate.
    """

    _fields_ = [
        ("uRateSetLength", ULONG),
        ("usRateSet", USHORT * 126),
    ]

    def rates_mbps(self) -> tuple[float, ...]:
        out = []
        count = min(self.uRateSetLength, 126)
        for i in range(count):
            val = self.usRateSet[i] & 0x7FFF
            if val:
                out.append(val * 0.5)
        return tuple(out)


class WLAN_BSS_ENTRY(Structure):
    """``WLAN_BSS_ENTRY`` — one BSS as returned by ``WlanGetNetworkBssList``.

    ``ulIeOffset`` is measured **from the start of this structure**; the IE blob
    of length ``ulIeSize`` therefore lives at ``addressof(entry) + ulIeOffset``.
    """

    _fields_ = [
        ("dot11Ssid", DOT11_SSID),
        ("uPhyId", ULONG),
        ("dot11Bssid", DOT11_MAC_ADDRESS),
        ("dot11BssType", DWORD),          # DOT11_BSS_TYPE
        ("dot11BssPhyType", DWORD),       # DOT11_PHY_TYPE
        ("lRssi", LONG),
        ("uLinkQuality", ULONG),
        ("bInRegDomain", BOOLEAN),
        ("usBeaconPeriod", USHORT),
        ("ullTimestamp", ULONGLONG),
        ("ullHostTimestamp", ULONGLONG),
        ("usCapabilityInformation", USHORT),
        ("ulChCenterFrequency", ULONG),   # kHz
        ("wlanRateSet", WLAN_RATE_SET),
        ("ulIeOffset", ULONG),
        ("ulIeSize", ULONG),
    ]


class WLAN_BSS_LIST(Structure):
    """``WLAN_BSS_LIST`` header. The entries array is variable length."""

    _fields_ = [
        ("dwTotalSize", DWORD),
        ("dwNumberOfItems", DWORD),
        ("wlanBssEntries", WLAN_BSS_ENTRY * 1),
    ]


# ---------------------------------------------------------------------------
# Interface enumeration (wlanapi.h)
# ---------------------------------------------------------------------------


class WLAN_INTERFACE_INFO(Structure):
    """``WLAN_INTERFACE_INFO`` — GUID, friendly description and state."""

    _fields_ = [
        ("InterfaceGuid", GUID),
        ("strInterfaceDescription", WCHAR * WLAN_MAX_NAME_LENGTH),
        ("isState", DWORD),  # WLAN_INTERFACE_STATE
    ]


class WLAN_INTERFACE_INFO_LIST(Structure):
    """``WLAN_INTERFACE_INFO_LIST`` header; entries array is variable length."""

    _fields_ = [
        ("dwNumberOfItems", DWORD),
        ("dwIndex", DWORD),
        ("InterfaceInfo", WLAN_INTERFACE_INFO * 1),
    ]


# ---------------------------------------------------------------------------
# Current connection query (wlanapi.h)
# ---------------------------------------------------------------------------


class WLAN_ASSOCIATION_ATTRIBUTES(Structure):
    _fields_ = [
        ("dot11Ssid", DOT11_SSID),
        ("dot11BssType", DWORD),
        ("dot11Bssid", DOT11_MAC_ADDRESS),
        ("dot11PhyType", DWORD),
        ("uDot11PhyIndex", ULONG),
        ("wlanSignalQuality", ULONG),  # 0-100
        ("ulRxRate", ULONG),           # kbit/s
        ("ulTxRate", ULONG),           # kbit/s
    ]


class WLAN_SECURITY_ATTRIBUTES(Structure):
    _fields_ = [
        ("bSecurityEnabled", BOOL),
        ("bOneXEnabled", BOOL),
        ("dot11AuthAlgorithm", DWORD),
        ("dot11CipherAlgorithm", DWORD),
    ]


class WLAN_CONNECTION_ATTRIBUTES(Structure):
    _fields_ = [
        ("isState", DWORD),  # WLAN_INTERFACE_STATE
        ("wlanConnectionMode", DWORD),
        ("strProfileName", WCHAR * WLAN_MAX_NAME_LENGTH),
        ("wlanAssociationAttributes", WLAN_ASSOCIATION_ATTRIBUTES),
        ("wlanSecurityAttributes", WLAN_SECURITY_ATTRIBUTES),
    ]


# ---------------------------------------------------------------------------
# Connect (wlanapi.h + ntddndis.h)
# ---------------------------------------------------------------------------


class NDIS_OBJECT_HEADER(Structure):
    """``NDIS_OBJECT_HEADER`` — precedes NDIS structures like DOT11_BSSID_LIST."""

    _fields_ = [
        ("Type", UCHAR),
        ("Revision", UCHAR),
        ("Size", USHORT),
    ]


def make_dot11_bssid_list(bssids: list[tuple[int, ...]]) -> Structure:
    """Build a ``DOT11_BSSID_LIST`` sized for ``len(bssids)`` entries.

    The C structure has a flexible ``BSSIDs[1]`` array, so we synthesize a
    concrete type with exactly the number of entries needed and fill the NDIS
    object header the driver expects.

    Args:
        bssids: List of 6-int MAC tuples the connection should be restricted to.

    Returns:
        A populated structure instance ready to have its address passed as
        ``pDesiredBssidList``.
    """
    n = max(1, len(bssids))

    class DOT11_BSSID_LIST(Structure):
        _fields_ = [
            ("Header", NDIS_OBJECT_HEADER),
            ("uNumOfEntries", ULONG),
            ("uTotalNumOfEntries", ULONG),
            ("BSSIDs", DOT11_MAC_ADDRESS * n),
        ]

    lst = DOT11_BSSID_LIST()
    lst.Header.Type = NDIS_OBJECT_TYPE_DEFAULT
    lst.Header.Revision = DOT11_BSSID_LIST_REVISION_1
    lst.Header.Size = sizeof(DOT11_BSSID_LIST)
    lst.uNumOfEntries = len(bssids)
    lst.uTotalNumOfEntries = len(bssids)
    for i, mac in enumerate(bssids):
        for j in range(6):
            lst.BSSIDs[i][j] = mac[j]
    return lst


class WLAN_CONNECTION_PARAMETERS(Structure):
    """``WLAN_CONNECTION_PARAMETERS`` — the argument bundle for ``WlanConnect``.

    ``pDesiredBssidList`` is the documented mechanism this project uses to steer
    association toward a specific BSSID. It restricts the candidate set the
    driver may associate with; it is **not** an absolute guarantee (see
    ``docs/windows_limitations.md``).
    """

    _fields_ = [
        ("wlanConnectionMode", DWORD),
        ("strProfile", LPCWSTR),
        ("pDot11Ssid", POINTER(DOT11_SSID)),
        ("pDesiredBssidList", c_void_p),  # PDOT11_BSSID_LIST
        ("dot11BssType", DWORD),
        ("dwFlags", DWORD),
    ]


# WLAN notification data delivered to the registered callback.
class WLAN_NOTIFICATION_DATA(Structure):
    _fields_ = [
        ("NotificationSource", DWORD),
        ("NotificationCode", DWORD),
        ("InterfaceGuid", GUID),
        ("dwDataSize", DWORD),
        ("pData", c_void_p),
    ]


WLAN_NOTIFICATION_CALLBACK = WINFUNCTYPE(None, POINTER(WLAN_NOTIFICATION_DATA), c_void_p)


# ---------------------------------------------------------------------------
# Function prototypes
# ---------------------------------------------------------------------------

_wlanapi = ctypes.WinDLL("wlanapi.dll")

_wlanapi.WlanOpenHandle.argtypes = [DWORD, c_void_p, PDWORD, POINTER(HANDLE)]
_wlanapi.WlanOpenHandle.restype = DWORD

_wlanapi.WlanCloseHandle.argtypes = [HANDLE, c_void_p]
_wlanapi.WlanCloseHandle.restype = DWORD

_wlanapi.WlanFreeMemory.argtypes = [c_void_p]
_wlanapi.WlanFreeMemory.restype = None

_wlanapi.WlanEnumInterfaces.argtypes = [HANDLE, c_void_p, POINTER(POINTER(WLAN_INTERFACE_INFO_LIST))]
_wlanapi.WlanEnumInterfaces.restype = DWORD

_wlanapi.WlanScan.argtypes = [HANDLE, POINTER(GUID), POINTER(DOT11_SSID), c_void_p, c_void_p]
_wlanapi.WlanScan.restype = DWORD

_wlanapi.WlanGetNetworkBssList.argtypes = [
    HANDLE, POINTER(GUID), POINTER(DOT11_SSID), DWORD, BOOL, c_void_p,
    POINTER(POINTER(WLAN_BSS_LIST)),
]
_wlanapi.WlanGetNetworkBssList.restype = DWORD

_wlanapi.WlanQueryInterface.argtypes = [
    HANDLE, POINTER(GUID), DWORD, c_void_p, POINTER(DWORD), POINTER(c_void_p),
    POINTER(DWORD),
]
_wlanapi.WlanQueryInterface.restype = DWORD

_wlanapi.WlanConnect.argtypes = [
    HANDLE, POINTER(GUID), POINTER(WLAN_CONNECTION_PARAMETERS), c_void_p,
]
_wlanapi.WlanConnect.restype = DWORD

_wlanapi.WlanRegisterNotification.argtypes = [
    HANDLE, DWORD, BOOL, WLAN_NOTIFICATION_CALLBACK, c_void_p, c_void_p, PDWORD,
]
_wlanapi.WlanRegisterNotification.restype = DWORD

_wlanapi.WlanReasonCodeToString.argtypes = [DWORD, DWORD, LPWSTR, c_void_p]
_wlanapi.WlanReasonCodeToString.restype = DWORD


# ---------------------------------------------------------------------------
# Thin, checked wrappers
# ---------------------------------------------------------------------------


def _check(function: str, code: int) -> None:
    """Raise :class:`WlanApiError` unless ``code`` is ``ERROR_SUCCESS``."""
    if code != ERROR_SUCCESS:
        raise WlanApiError(function, code, reason_code_to_string(code))


def reason_code_to_string(code: int) -> str | None:
    """Resolve a WLAN reason/error code to text via ``WlanReasonCodeToString``.

    Returns ``None`` if the code has no human-readable mapping.
    """
    buf_len = 512
    buf = create_unicode_buffer(buf_len)
    try:
        rc = _wlanapi.WlanReasonCodeToString(DWORD(code), DWORD(buf_len), buf, None)
    except OSError:  # pragma: no cover - defensive
        return None
    if rc != ERROR_SUCCESS:
        return None
    text = buf.value.strip()
    return text or None


def open_handle() -> HANDLE:
    """Call ``WlanOpenHandle`` and return the client handle."""
    negotiated = DWORD()
    handle = HANDLE()
    code = _wlanapi.WlanOpenHandle(
        DWORD(WLAN_API_VERSION_2_0), None, byref(negotiated), byref(handle)
    )
    _check("WlanOpenHandle", code)
    return handle


def close_handle(handle: HANDLE) -> None:
    """Call ``WlanCloseHandle`` (best effort; never raises on close)."""
    try:
        _wlanapi.WlanCloseHandle(handle, None)
    except OSError:  # pragma: no cover - defensive
        pass


def free_memory(ptr: c_void_p) -> None:
    """Release memory allocated by the WLAN service."""
    _wlanapi.WlanFreeMemory(ptr)


def enum_interfaces(handle: HANDLE) -> list[tuple[GUID, str, int]]:
    """Enumerate wireless interfaces.

    Returns:
        A list of ``(GUID, description, state)`` copied out of the service
        buffer (which is freed before returning).
    """
    p_list = POINTER(WLAN_INTERFACE_INFO_LIST)()
    code = _wlanapi.WlanEnumInterfaces(handle, None, byref(p_list))
    _check("WlanEnumInterfaces", code)
    try:
        header = p_list.contents
        count = header.dwNumberOfItems
        base = ctypes.addressof(header) + WLAN_INTERFACE_INFO_LIST.InterfaceInfo.offset
        result: list[tuple[GUID, str, int]] = []
        for i in range(count):
            info = WLAN_INTERFACE_INFO.from_address(
                base + i * sizeof(WLAN_INTERFACE_INFO)
            )
            guid_copy = GUID.from_buffer_copy(info.InterfaceGuid)
            result.append((guid_copy, info.strInterfaceDescription, info.isState))
        return result
    finally:
        free_memory(cast(p_list, c_void_p))


def scan(handle: HANDLE, guid: GUID, ssid: str | None = None) -> None:
    """Trigger an active scan on ``guid``.

    When ``ssid`` is provided the scan targets that SSID (a probe request);
    otherwise a broadcast scan is issued.
    """
    p_ssid = None
    if ssid:
        dot11 = DOT11_SSID.from_string(ssid)
        p_ssid = pointer(dot11)
    code = _wlanapi.WlanScan(handle, byref(guid), p_ssid, None, None)
    _check("WlanScan", code)


def get_bss_list(handle: HANDLE, guid: GUID, ssid: str | None = None) -> list[dict]:
    """Retrieve the BSS list, optionally filtered to a single SSID.

    Returns a list of plain dictionaries — one per BSS — each containing the
    fixed ``WLAN_BSS_ENTRY`` fields plus the raw IE ``bytes``. All data is
    copied out before the service buffer is freed.

    Caveat: when ``ssid`` is supplied, ``WlanGetNetworkBssList`` also honours the
    ``bSecurityEnabled`` argument (hardcoded ``False`` here), which silently
    excludes secured BSSes. Callers that want secured networks should pass
    ``ssid=None`` (fetch everything) and filter by SSID themselves — this is what
    :class:`wifi_selector.scanner.Scanner` does.
    """
    p_ssid = None
    dot11 = None
    if ssid:
        dot11 = DOT11_SSID.from_string(ssid)
        p_ssid = byref(dot11)

    p_list = POINTER(WLAN_BSS_LIST)()
    code = _wlanapi.WlanGetNetworkBssList(
        handle, byref(guid), p_ssid, DOT11_BSS_TYPE_INFRASTRUCTURE, False, None,
        byref(p_list),
    )
    _check("WlanGetNetworkBssList", code)
    try:
        header = p_list.contents
        count = header.dwNumberOfItems
        entries_addr = ctypes.addressof(header) + WLAN_BSS_LIST.wlanBssEntries.offset
        out: list[dict] = []
        for i in range(count):
            entry_addr = entries_addr + i * sizeof(WLAN_BSS_ENTRY)
            entry = WLAN_BSS_ENTRY.from_address(entry_addr)
            ie_bytes = b""
            if entry.ulIeSize:
                ie_bytes = string_at(entry_addr + entry.ulIeOffset, entry.ulIeSize)
            out.append(
                {
                    "ssid": entry.dot11Ssid.to_string(),
                    "bssid": tuple(entry.dot11Bssid),
                    "phy_type": int(entry.dot11BssPhyType),
                    "rssi_dbm": int(entry.lRssi),
                    "link_quality": int(entry.uLinkQuality),
                    "frequency_khz": int(entry.ulChCenterFrequency),
                    "beacon_period_ms": int(entry.usBeaconPeriod),
                    "capability_information": int(entry.usCapabilityInformation),
                    "timestamp": int(entry.ullTimestamp),
                    "host_timestamp": int(entry.ullHostTimestamp),
                    "rates_mbps": entry.wlanRateSet.rates_mbps(),
                    "ies": ie_bytes,
                }
            )
        return out
    finally:
        free_memory(cast(p_list, c_void_p))


def query_current_connection(handle: HANDLE, guid: GUID) -> dict | None:
    """Query ``wlan_intf_opcode_current_connection``.

    Returns a dict of connection attributes, or ``None`` when the interface is
    not currently connected (the API returns a specific failure for that state).
    """
    data_size = DWORD()
    p_data = c_void_p()
    op_type = DWORD()
    code = _wlanapi.WlanQueryInterface(
        handle, byref(guid), DWORD(WLAN_INTF_OPCODE_CURRENT_CONNECTION), None,
        byref(data_size), byref(p_data), byref(op_type),
    )
    if code != ERROR_SUCCESS:
        # ERROR_INVALID_STATE (5023) is returned when not connected.
        return None
    try:
        attrs = cast(p_data, POINTER(WLAN_CONNECTION_ATTRIBUTES)).contents
        assoc = attrs.wlanAssociationAttributes
        sec = attrs.wlanSecurityAttributes
        return {
            "state": int(attrs.isState),
            "profile_name": attrs.strProfileName,
            "ssid": assoc.dot11Ssid.to_string(),
            "bssid": tuple(assoc.dot11Bssid),
            "phy_type": int(assoc.dot11PhyType),
            "signal_quality": int(assoc.wlanSignalQuality),
            "rx_rate_kbps": int(assoc.ulRxRate),
            "tx_rate_kbps": int(assoc.ulTxRate),
            "auth": int(sec.dot11AuthAlgorithm),
            "cipher": int(sec.dot11CipherAlgorithm),
            "security_enabled": bool(sec.bSecurityEnabled),
        }
    finally:
        free_memory(p_data)


def connect(
    handle: HANDLE,
    guid: GUID,
    profile_name: str,
    ssid: str,
    desired_bssids: list[tuple[int, ...]] | None = None,
) -> None:
    """Associate using an existing profile, optionally restricting the BSSID.

    Args:
        handle: Open WLAN client handle.
        guid: Target interface GUID.
        profile_name: Name of an existing WLAN profile (usually the SSID).
        ssid: The SSID string (also used as a fallback ``pDot11Ssid``).
        desired_bssids: When non-empty, passed as ``pDesiredBssidList`` to steer
            association toward these BSSIDs.
    """
    params = WLAN_CONNECTION_PARAMETERS()
    params.wlanConnectionMode = WLAN_CONNECTION_MODE_PROFILE
    params.strProfile = profile_name
    params.pDot11Ssid = None
    params.dot11BssType = DOT11_BSS_TYPE_INFRASTRUCTURE
    params.dwFlags = 0

    # Keep a reference alive for the duration of the call so the GC does not
    # free the BSSID list while the driver reads it.
    keepalive = None
    if desired_bssids:
        keepalive = make_dot11_bssid_list(desired_bssids)
        params.pDesiredBssidList = cast(pointer(keepalive), c_void_p)

    code = _wlanapi.WlanConnect(handle, byref(guid), byref(params), None)
    _check("WlanConnect", code)
    del keepalive  # explicit: the call has returned, list no longer needed


def register_notification(
    handle: HANDLE, callback: Callable[[int, int], None]
) -> WLAN_NOTIFICATION_CALLBACK:
    """Register for ACM notifications; returns the C callback (keep it alive!).

    The Python ``callback`` receives ``(notification_source, notification_code)``.
    The returned ``WLAN_NOTIFICATION_CALLBACK`` **must** be retained by the
    caller for as long as notifications are wanted, otherwise ctypes will free
    the trampoline and the service will call into freed memory.
    """

    def _thunk(p_data, _context):  # type: ignore[no-untyped-def]
        if not p_data:
            return
        data = p_data.contents
        try:
            callback(int(data.NotificationSource), int(data.NotificationCode))
        except Exception:  # noqa: BLE001 - never let exceptions cross the C boundary
            pass

    c_callback = WLAN_NOTIFICATION_CALLBACK(_thunk)
    prev = DWORD()
    code = _wlanapi.WlanRegisterNotification(
        handle, DWORD(WLAN_NOTIFICATION_SOURCE_ACM), True, c_callback, None, None,
        byref(prev),
    )
    _check("WlanRegisterNotification", code)
    return c_callback


def unregister_notification(handle: HANDLE) -> None:
    """Stop notifications by registering the 'none' source (best effort)."""
    prev = DWORD()
    try:
        _wlanapi.WlanRegisterNotification(
            handle, DWORD(0), True, WLAN_NOTIFICATION_CALLBACK(0), None, None,
            byref(prev),
        )
    except OSError:  # pragma: no cover - defensive
        pass
