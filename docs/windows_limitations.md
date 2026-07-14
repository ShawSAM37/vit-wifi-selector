# Windows roaming limitations & the truth about BSSID selection

This is the document the specification cares most about. It explains, honestly
and with API references, **what a user-mode Windows application can and cannot do
about which access point (BSSID) it associates with** — and how this project
behaves given those limits.

## TL;DR

- Windows' public WLAN API connects to an **SSID via a profile**, not to a BSSID.
- There **is** a documented lever — `WLAN_CONNECTION_PARAMETERS.pDesiredBssidList`
  — that *restricts* which BSSIDs the driver may associate with.
- It is **not** a hard guarantee. WLAN AutoConfig and the Intel AX200 driver's
  roaming logic retain final say and may still pick a different AP.
- This tool uses the lever, then **verifies the result and reports the truth**,
  including a distinct exit code (7) when Windows overrode the request.

## 1. The connection model: SSID/profile, not BSSID

`WlanConnect` takes a `WLAN_CONNECTION_PARAMETERS` whose primary identity fields
are a **profile name** and/or a `DOT11_SSID`. The mental model Microsoft built
is: *"connect me to this network,"* and the OS + driver decide which physical AP
of that network to use. There is no `WlanConnectToBssid` API. This is by
design — Windows treats BSSID selection as a driver/roaming concern.

## 2. The one real lever: `pDesiredBssidList`

`WLAN_CONNECTION_PARAMETERS` includes:

```c
PDOT11_BSSID_LIST pDesiredBssidList;
```

A `DOT11_BSSID_LIST` (preceded by an `NDIS_OBJECT_HEADER`) is a set of BSSIDs
the connection is **restricted to**. If you list a single BSSID, you are telling
the driver "of this SSID, only associate with this AP." This project builds that
list dynamically (`make_dot11_bssid_list`) and passes it on every connect
(`wlan_api.connect`). This is the strongest documented influence available to
user mode, and it is what makes the tool more than a wish.

**Caveats that make it "influence," not "control":**

- It only works alongside a **profile** (mode `wlan_connection_mode_profile`).
- The driver may **reject or ignore** the restriction if it considers the listed
  BSSID unsuitable (e.g. it just failed, or its signal dropped between scan and
  connect).
- Some drivers historically honoured it weakly. On the Intel AX200 it is
  respected in practice for a freshly-scanned, strong BSSID, but it is still the
  driver's decision.

## 3. Why even the lever isn't deterministic — the roaming stack

Three actors sit between "please use BSSID X" and the actual association:

1. **WLAN AutoConfig (`Wlansvc`)** — the OS service. It manages profiles and can
   initiate its own roams based on its policy, independent of your request.
2. **The Intel AX200 driver + firmware** — implements *hardware roaming*. Modern
   Intel Wi-Fi offloads roaming decisions to firmware using RSSI hysteresis,
   band steering, and (where enabled) 802.11k/v/r assistance. Firmware can roam
   away from your chosen BSSID milliseconds after you set it.
3. **The AP infrastructure** — enterprise controllers may use **802.11v BSS
   Transition Management** to *steer* clients, or simply refuse association to
   balance load. The client can be told "go to that other AP."

Because of (1)–(3), no user-mode call can *guarantee* a lasting association with
a specific BSSID. Any tool claiming otherwise on stock Windows is overstating
what the API provides.

## 4. Intel AX200 specific considerations

- **Firmware roaming aggressiveness.** The AX200 has a "Roaming Aggressiveness"
  setting (Device Manager → adapter → Advanced). At high aggressiveness the
  firmware roams readily and is more likely to override `pDesiredBssidList`
  shortly after connect. Lowering it makes a requested BSSID "stick" longer.
- **Band/AP steering.** Intel drivers may prefer 5/6 GHz and honour AP steering,
  which can move you off a chosen 2.4 GHz BSSID.
- **Scan cache freshness.** `WlanGetNetworkBssList` returns *cached* results.
  The tool issues an active `WlanScan` and applies a settle delay first, so the
  chosen BSSID reflects current RF — but the cache can still lag a fast-changing
  environment.
- **No monitor mode.** The AX200 under Windows will not give you raw 802.11
  frames; everything we know about a BSS comes through the Native Wi-Fi API's
  parsed fields plus the IE blob it forwards. That is why IE parsing is central.

## 5. Enterprise (802.1X) Wi-Fi considerations

- **A profile must already exist.** Enterprise auth (PEAP, EAP-TLS, etc.) needs
  credentials/certificates stored in a Windows WLAN profile. `WlanConnect` in
  profile mode uses that stored material. This tool **does not fabricate
  enterprise credentials** — that would be a security anti-pattern — so it
  requires the network to have been joined once already, creating the profile
  (conventionally named after the SSID).
- **Controller-driven steering.** As above, enterprise controllers actively
  balance and steer clients (802.11k/v/r). Your requested BSSID competes with
  the controller's policy.
- **Verification matters more here.** Because steering is common, the verify
  stage frequently reveals that the infrastructure moved you — the tool reports
  this rather than hiding it.

## 6. How this project behaves given the limits

1. **Scan** actively and settle, so decisions use fresh RF.
2. **Score** every BSSID of the SSID on measurable criteria.
3. **Connect** with `pDesiredBssidList = [chosen BSSID]` (best available lever).
4. **Verify** by re-querying `wlan_intf_opcode_current_connection` and comparing
   the actual BSSID to the desired one, with configurable retries to allow the
   4-way / 802.1X handshake to finish.
5. **Report honestly:**
   - exact match → success, exit 0;
   - different BSSID → a warning that names both BSSIDs and attributes the
     override to WLAN AutoConfig / the AX200 driver, exit 7.

The tool never claims a deterministic BSSID lock, because Windows does not offer
one. It does the most the platform documents, and tells you exactly what
happened.

## 7. Things that would require leaving user mode (out of scope)

Achieving stronger BSSID control would mean one of:

- A **custom/NDIS driver** or vendor SDK with direct roaming control — not a
  Python/ctypes user-mode tool, and not portable.
- **Disabling roaming** and manually managing the radio — degrades normal use.
- **Infrastructure cooperation** (per-client 802.11v steering to the desired
  AP) — requires controller access, not a client-side capability.

These are documented here for completeness; they are deliberately **not**
implemented, because the project's remit is a clean, honest, user-mode selector.

## References

- `WlanConnect` — <https://learn.microsoft.com/windows/win32/api/wlanapi/nf-wlanapi-wlanconnect>
- `WLAN_CONNECTION_PARAMETERS` — <https://learn.microsoft.com/windows/win32/api/wlanapi/ns-wlanapi-wlan_connection_parameters>
- `DOT11_BSSID_LIST` — <https://learn.microsoft.com/windows/win32/nativewifi/dot11-bssid-list>
- IEEE 802.11k/v/r (radio resource management, BSS transition, fast roaming)
