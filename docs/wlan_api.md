# Windows Native Wi-Fi API deep dive

This is a walkthrough of every `wlanapi.dll` function and Windows structure the
project binds, aimed at a developer who has never touched the Native Wi-Fi API.
All bindings live in [`wifi_selector/wlan_api.py`](../wifi_selector/wlan_api.py).

Microsoft reference: <https://learn.microsoft.com/windows/win32/api/wlanapi/>

## Mental model

The Native Wi-Fi API is a C API exposed by the **WLAN AutoConfig** service
(`Wlansvc`). You:

1. Open a **client handle** (`WlanOpenHandle`).
2. Find your **interface** (adapter) by GUID (`WlanEnumInterfaces`).
3. Ask the service to do things for that interface (scan, list BSSes, query
   state, connect), passing the handle and the interface GUID.
4. Free every buffer the service hands back (`WlanFreeMemory`).
5. Close the handle (`WlanCloseHandle`).

The service allocates the output buffers; you must not free them with anything
other than `WlanFreeMemory`. This project copies everything it needs into Python
objects and frees immediately, so higher layers never touch service memory.

## Functions

### `WlanOpenHandle`
```c
DWORD WlanOpenHandle(DWORD dwClientVersion, PVOID pReserved,
                     PDWORD pdwNegotiatedVersion, PHANDLE phClientHandle);
```
Opens a session with `Wlansvc`. We request client version 2 (Vista+). Returns a
handle used by every other call. Wrapper: `open_handle()`.

### `WlanCloseHandle`
Releases the session. Wrapper: `close_handle()` (best-effort; never raises so it
is safe in a `finally`/`__exit__`).

### `WlanEnumInterfaces`
```c
DWORD WlanEnumInterfaces(HANDLE, PVOID, WLAN_INTERFACE_INFO_LIST**);
```
Enumerates wireless adapters. Returns a `WLAN_INTERFACE_INFO_LIST` whose
variable-length `InterfaceInfo[]` we walk by computing the array offset and
striding `sizeof(WLAN_INTERFACE_INFO)`. We copy out `(GUID, description, state)`
then free. Wrapper: `enum_interfaces()`.

### `WlanScan`
```c
DWORD WlanScan(HANDLE, const GUID*, const PDOT11_SSID, const PWLAN_RAW_DATA, PVOID);
```
Requests an **active scan**. Passing a `DOT11_SSID` targets that SSID with a
directed probe (what we do); passing `NULL` broadcasts. `WlanScan` returns
*immediately* — it only *queues* the scan. Completion is signalled
asynchronously (see notifications below). Wrapper: `scan()`.

### `WlanGetNetworkBssList`
```c
DWORD WlanGetNetworkBssList(HANDLE, const GUID*, const PDOT11_SSID,
                            DOT11_BSS_TYPE, BOOL bSecurityEnabled,
                            PVOID, PWLAN_BSS_LIST*);
```
Returns the cached list of BSSes seen in the last scan — this is the heart of
the tool, because it is the only Native Wi-Fi call that returns **per-BSSID**
data plus the **raw Information Elements** from each beacon/probe. Wrapper:
`get_bss_list()`.

> **Footgun (learned the hard way, then fixed):** if you pass a non-NULL
> `pDot11Ssid`, the `bSecurityEnabled` flag must match the network or *secured
> BSSes are silently omitted*. We pass `pDot11Ssid = NULL` (fetch everything)
> and filter by SSID in Python instead. See `Scanner.collect_candidates`.

### `WlanQueryInterface`
```c
DWORD WlanQueryInterface(HANDLE, const GUID*, WLAN_INTF_OPCODE, PVOID,
                         PDWORD pdwDataSize, PVOID* ppData, PWLAN_OPCODE_VALUE_TYPE);
```
A general getter selected by opcode. We use
`wlan_intf_opcode_current_connection` (7) to get a
`WLAN_CONNECTION_ATTRIBUTES`. When the interface is not connected the call
returns a failure (`ERROR_INVALID_STATE`), which the wrapper maps to `None`.
Wrapper: `query_current_connection()`.

### `WlanConnect`
```c
DWORD WlanConnect(HANDLE, const GUID*, const WLAN_CONNECTION_PARAMETERS*, PVOID);
```
Requests association. We use `wlan_connection_mode_profile` with the profile
name (usually the SSID) and set `pDesiredBssidList` to steer BSSID selection.
Like `WlanScan`, it returns before association finishes; completion arrives as a
notification. Wrapper: `connect()`. See
[`windows_limitations.md`](windows_limitations.md) for what this can and cannot
guarantee.

### `WlanRegisterNotification`
```c
DWORD WlanRegisterNotification(HANDLE, DWORD dwNotifSource, BOOL bIgnoreDuplicate,
                               WLAN_NOTIFICATION_CALLBACK, PVOID, PVOID, PDWORD);
```
Registers a callback for asynchronous events. We register for the **ACM** source
(`WLAN_NOTIFICATION_SOURCE_ACM = 0x08`) to learn when a scan or a connection
completes. The callback is a `WINFUNCTYPE` trampoline that **must be kept alive**
by Python for as long as it is registered — otherwise the service calls into
freed memory. Wrappers: `register_notification()` / `unregister_notification()`.

> The exact integer for `wlan_notification_acm_scan_complete` has varied across
> SDK revisions (the ACM enum is based off `L2_NOTIFICATION_CODE_PUBLIC_BEGIN`).
> Rather than depend on it, the scanner treats the notification as a *best-effort
> hint* and always applies a bounded settle timeout. This is robust and honest.

### `WlanReasonCodeToString`
Turns a WLAN reason/error code into a human string, used to enrich
`WlanApiError`. Wrapper: `reason_code_to_string()`.

### `WlanFreeMemory`
Frees any buffer returned by the API. Called in the `finally` of every wrapper
that receives one.

## Structures and their ctypes mappings

Every structure below is a `ctypes.Structure` with `_fields_` matching the C
layout. Where the C type has a *flexible array member* (`x[1]` that is really
variable-length), we declare the header with a length-1 array and index past it
using `ctypes.addressof` + the field `.offset` + `sizeof(element)`.

| C structure (header) | Purpose | ctypes notes |
|---|---|---|
| `GUID` (`guiddef.h`) | Interface identity | `Data4` is `UCHAR[8]`; `to_string()` renders the canonical `{…}` form |
| `DOT11_SSID` (`windot11.h`) | Length-prefixed SSID | **Not** NUL-terminated; `uSSIDLength` + `ucSSID[32]` |
| `DOT11_MAC_ADDRESS` | BSSID / MAC | `UCHAR * 6` |
| `WLAN_RATE_SET` | Operational rates | each `USHORT`: low 15 bits = rate ×0.5 Mbit/s, top bit = *basic* |
| `WLAN_BSS_ENTRY` | One BSS | `ulChCenterFrequency` is **kHz**; `ulIeOffset` is **from the entry start** |
| `WLAN_BSS_LIST` | BSS array header | flexible `wlanBssEntries[1]`; stride `sizeof(WLAN_BSS_ENTRY)` |
| `WLAN_INTERFACE_INFO` / `_LIST` | Adapter list | `strInterfaceDescription` is `WCHAR[256]` |
| `WLAN_CONNECTION_ATTRIBUTES` | Current connection | nests association + security attributes |
| `WLAN_ASSOCIATION_ATTRIBUTES` | Assoc details | `wlanSignalQuality` 0–100; `ulRxRate`/`ulTxRate` in **kbit/s** |
| `WLAN_SECURITY_ATTRIBUTES` | Security details | `dot11AuthAlgorithm`, `dot11CipherAlgorithm` |
| `WLAN_CONNECTION_PARAMETERS` | `WlanConnect` args | `pDesiredBssidList` steers BSSID selection |
| `NDIS_OBJECT_HEADER` (`ntddndis.h`) | Precedes NDIS structs | `Type=0x80` (default), `Revision=1`, `Size=sizeof(list)` |
| `DOT11_BSSID_LIST` | Desired-BSSID set | built dynamically for N entries via `make_dot11_bssid_list()` |
| `WLAN_NOTIFICATION_DATA` | Async event payload | `NotificationSource` + `NotificationCode` |

### Reading variable-length lists safely

The pattern used for both the interface list and the BSS list:

```python
header = p_list.contents
count  = header.dwNumberOfItems
base   = ctypes.addressof(header) + WLAN_BSS_LIST.wlanBssEntries.offset
for i in range(count):
    entry_addr = base + i * ctypes.sizeof(WLAN_BSS_ENTRY)
    entry = WLAN_BSS_ENTRY.from_address(entry_addr)
    ie    = ctypes.string_at(entry_addr + entry.ulIeOffset, entry.ulIeSize)
```

Because `ulIeOffset` is measured from the **start of each entry**, the IE blob
must be read relative to `entry_addr`, not the list base — a subtle detail that
is easy to get wrong and produces garbage IEs if you do.

## Key units and gotchas (quick reference)

- Centre frequency: **kHz** (÷1000 for MHz). Channel/band derived in `utils.py`.
- Rates: units of **0.5 Mbit/s**; mask off the basic-rate bit (`& 0x7FFF`).
- `WLAN_ASSOCIATION_ATTRIBUTES` rates: **kbit/s**.
- `DOT11_SSID` is length-prefixed and *not* NUL-terminated.
- Async calls (`WlanScan`, `WlanConnect`) return before the work finishes.
- The notification callback must be kept alive and must never let a Python
  exception cross back into C (the trampoline swallows exceptions).
