"""IEEE 802.11 Information Element (IE) parser.

Beacon and probe-response frames carry a sequence of *information elements*,
each a ``(id, length, payload)`` triplet. ``WlanGetNetworkBssList`` hands us the
raw IE blob for every BSS; this module decodes the subset that materially
affects AP selection.

Elements decoded
----------------
======  =====================================  Why we care
ID      Element                                 ------------------------------
1       Supported Rates                         Legacy data-rate capability
50      Extended Supported Rates                Remaining legacy rates
11      BSS Load (QBSS)                          Station count + channel busy %
48      RSN                                      Security (WPA2/WPA3) + AKM
45      HT Capabilities                          802.11n; 40 MHz support
61      HT Operation                             Secondary-channel offset -> width
191     VHT Capabilities                         802.11ac presence
192     VHT Operation                            Channel width (80/160 MHz)
255/35  HE (ext ID 35)                           802.11ax presence
7       Country                                  Regulatory info (informational)
221     Vendor Specific                          OUI (e.g. WMM); informational
======  =====================================

Anything not present is reported as absent with a note explaining the gap, per
the specification's "if an IE is unavailable, document why" requirement.

References:
* IEEE Std 802.11-2020, clause 9.4.2 (Elements)
* Wi-Fi Alliance WMM/WME specification (vendor IE 221, OUI 00:50:F2)
"""

from __future__ import annotations

from dataclasses import replace

from .models import BssLoad, ParsedIEs

# Element IDs
EID_SUPPORTED_RATES = 1
EID_COUNTRY = 7
EID_BSS_LOAD = 11
EID_HT_CAPABILITIES = 45
EID_RSN = 48
EID_EXTENDED_RATES = 50
EID_HT_OPERATION = 61
EID_VHT_CAPABILITIES = 191
EID_VHT_OPERATION = 192
EID_VENDOR_SPECIFIC = 221
EID_EXTENSION = 255

# Extension element IDs (element 255 sub-namespace)
EXT_HE_CAPABILITIES = 35
EXT_HE_OPERATION = 36


def _iter_elements(blob: bytes):
    """Yield ``(element_id, payload)`` tuples, handling the 255 extension form.

    A malformed / truncated trailing element is skipped silently — beacons can
    be captured mid-frame and we prefer partial data to a hard failure.
    """
    i = 0
    n = len(blob)
    while i + 2 <= n:
        eid = blob[i]
        length = blob[i + 1]
        start = i + 2
        end = start + length
        if end > n:
            break
        payload = blob[start:end]
        if eid == EID_EXTENSION and payload:
            yield (255, payload[0]), payload[1:]
        else:
            yield eid, payload
        i = end


def _decode_rates(payload: bytes) -> tuple[float, ...]:
    """Decode a (extended) supported-rates payload to Mbit/s values."""
    rates = []
    for b in payload:
        val = (b & 0x7F) * 0.5  # low 7 bits, units of 500 kbit/s
        if val:
            rates.append(val)
    return tuple(rates)


def _decode_bss_load(payload: bytes) -> BssLoad | None:
    """Decode the BSS Load element (5 bytes: count[2], util[1], capacity[2])."""
    if len(payload) < 5:
        return None
    station_count = int.from_bytes(payload[0:2], "little")
    util_raw = payload[2]
    capacity = int.from_bytes(payload[3:5], "little")
    return BssLoad(
        station_count=station_count,
        channel_utilization_pct=round(util_raw / 255 * 100, 1),
        available_admission_capacity=capacity,
    )


def _decode_rsn_akm(payload: bytes) -> tuple[int, ...]:
    """Extract the AKM suite selectors (last byte of each 4-byte suite).

    Layout: version[2], group cipher[4], pairwise count[2], pairwise[4*n],
    akm count[2], akm[4*m], ... We walk just far enough to read the AKM list.
    """
    try:
        pos = 2  # skip version
        pos += 4  # group cipher suite
        if pos + 2 > len(payload):
            return ()
        pair_count = int.from_bytes(payload[pos:pos + 2], "little")
        pos += 2 + 4 * pair_count
        if pos + 2 > len(payload):
            return ()
        akm_count = int.from_bytes(payload[pos:pos + 2], "little")
        pos += 2
        akms = []
        for _ in range(akm_count):
            if pos + 4 > len(payload):
                break
            akms.append(payload[pos + 3])  # suite type is the 4th byte
            pos += 4
        return tuple(akms)
    except (IndexError, ValueError):
        return ()


def _ht_40mhz(payload: bytes) -> bool:
    """HT Capabilities: bit 1 of the HT Capability Info field = 40 MHz support."""
    if len(payload) < 2:
        return False
    ht_cap_info = int.from_bytes(payload[0:2], "little")
    return bool(ht_cap_info & 0x0002)


def _ht_operation_width(payload: bytes) -> int | None:
    """HT Operation: STA channel width bit + secondary-offset -> 20 or 40 MHz."""
    if len(payload) < 2:
        return None
    # payload[0] = primary channel; payload[1] = HT operation info byte 1.
    info = payload[1]
    secondary_offset = info & 0x03      # 0=none,1=above,3=below
    sta_width_any = bool(info & 0x04)   # "STA channel width" bit
    if sta_width_any and secondary_offset in (1, 3):
        return 40
    return 20


def _vht_operation_width(payload: bytes) -> int | None:
    """VHT Operation: channel-width field -> 80/160/80+80 MHz (else fall back)."""
    if not payload:
        return None
    ch_width = payload[0]  # 0=20/40, 1=80, 2=160, 3=80+80
    return {0: None, 1: 80, 2: 160, 3: 160}.get(ch_width)


def _decode_country(payload: bytes) -> str | None:
    """First two ASCII bytes of the Country element are the country code."""
    if len(payload) >= 2:
        code = payload[0:2].decode("ascii", "replace").strip()
        return code or None
    return None


def parse_information_elements(blob: bytes) -> ParsedIEs:
    """Parse a raw IE blob into a :class:`~wifi_selector.models.ParsedIEs`.

    Args:
        blob: Raw bytes of the tagged parameters from a beacon/probe frame.

    Returns:
        A fully populated :class:`ParsedIEs`. Missing elements yield ``None``/
        empty values and an explanatory entry in :attr:`ParsedIEs.notes`.
    """
    if not blob:
        return ParsedIEs(notes=("no IE data returned by driver for this BSS",))

    result = ParsedIEs()
    seen_ids: list[int] = []
    notes: list[str] = []
    vendor_ouis: list[str] = []
    width_ht: int | None = None
    width_vht: int | None = None

    for eid, payload in _iter_elements(blob):
        if isinstance(eid, tuple):  # extension element (255, ext_id)
            _, ext_id = eid
            seen_ids.append(255)
            if ext_id == EXT_HE_CAPABILITIES:
                result = replace(result, he_capable=True)
            continue

        seen_ids.append(eid)

        if eid == EID_SUPPORTED_RATES:
            result = replace(result, supported_rates_mbps=_decode_rates(payload))
        elif eid == EID_EXTENDED_RATES:
            result = replace(result, extended_rates_mbps=_decode_rates(payload))
        elif eid == EID_BSS_LOAD:
            load = _decode_bss_load(payload)
            if load is not None:
                result = replace(result, bss_load=load)
        elif eid == EID_RSN:
            result = replace(
                result, rsn_present=True, rsn_akm_suites=_decode_rsn_akm(payload)
            )
        elif eid == EID_HT_CAPABILITIES:
            result = replace(result, ht_capable=True, ht_40mhz=_ht_40mhz(payload))
        elif eid == EID_HT_OPERATION:
            width_ht = _ht_operation_width(payload)
        elif eid == EID_VHT_CAPABILITIES:
            result = replace(result, vht_capable=True)
        elif eid == EID_VHT_OPERATION:
            width_vht = _vht_operation_width(payload)
            result = replace(result, vht_width_mhz=width_vht)
        elif eid == EID_COUNTRY:
            result = replace(result, country=_decode_country(payload))
        elif eid == EID_VENDOR_SPECIFIC and len(payload) >= 3:
            oui = ":".join(f"{b:02x}" for b in payload[0:3])
            if oui not in vendor_ouis:
                vendor_ouis.append(oui)

    # Resolve the best channel-width estimate: VHT > HT > 20 MHz default.
    width = width_vht or width_ht
    if width is None and result.ht_capable:
        width = 40 if result.ht_40mhz else 20

    # Document notable absences.
    if result.bss_load is None:
        notes.append("BSS Load IE absent — AP does not advertise QBSS load")
    if not result.rsn_present:
        notes.append("RSN IE absent — open network or WPA(1)/pre-RSN security")
    if not (result.ht_capable or result.vht_capable or result.he_capable):
        notes.append("no HT/VHT/HE IE — legacy-only PHY advertised")

    return replace(
        result,
        channel_width_mhz=width,
        vendor_ouis=tuple(vendor_ouis),
        raw_element_ids=tuple(seen_ids),
        notes=tuple(notes),
    )
