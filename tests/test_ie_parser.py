"""Unit tests for :mod:`wifi_selector.ie_parser`.

We synthesize raw IE blobs byte-for-byte and assert the decoder extracts the
right structured values. No WLAN adapter is required.
"""

from __future__ import annotations

from wifi_selector.ie_parser import parse_information_elements


def _element(eid: int, payload: bytes) -> bytes:
    return bytes([eid, len(payload)]) + payload


def _ext_element(ext_id: int, payload: bytes = b"") -> bytes:
    body = bytes([ext_id]) + payload
    return bytes([255, len(body)]) + body


def build_blob() -> bytes:
    parts = []
    # Supported Rates: basic 1,2,5.5,11 + 6,9,12,18 Mbps.
    parts.append(_element(1, bytes([0x82, 0x84, 0x8B, 0x96, 0x0C, 0x12, 0x18, 0x24])))
    # Country "US".
    parts.append(_element(7, b"US\x20"))
    # BSS Load: 11 stations, utilization raw 51 (=20.0%), capacity 0.
    parts.append(_element(11, bytes([0x0B, 0x00, 0x33, 0x00, 0x00])))
    # HT Capabilities: cap-info 0x0002 -> 40 MHz supported.
    parts.append(_element(45, bytes([0x02, 0x00] + [0x00] * 24)))
    # RSN: version, group CCMP, 1 pairwise CCMP, 1 AKM = 802.1X (suite 1).
    rsn = bytes([
        0x01, 0x00,                     # version
        0x00, 0x0F, 0xAC, 0x04,         # group cipher CCMP
        0x01, 0x00, 0x00, 0x0F, 0xAC, 0x04,  # pairwise count + CCMP
        0x01, 0x00, 0x00, 0x0F, 0xAC, 0x01,  # akm count + 802.1X
        0x00, 0x00,                     # RSN capabilities
    ])
    parts.append(_element(48, rsn))
    # HT Operation: primary ch 36, info byte: STA width (0x04) + secondary above (0x01).
    parts.append(_element(61, bytes([0x24, 0x05] + [0x00] * 20)))
    # VHT Capabilities (presence only).
    parts.append(_element(191, bytes([0x00] * 12)))
    # VHT Operation: channel width field = 1 -> 80 MHz.
    parts.append(_element(192, bytes([0x01, 0x2A, 0x00, 0x00, 0x00])))
    # HE Capabilities (extension element 35).
    parts.append(_ext_element(35, bytes([0x00] * 4)))
    # Vendor specific: WMM OUI 00:50:f2.
    parts.append(_element(221, bytes([0x00, 0x50, 0xF2, 0x02, 0x01, 0x01, 0x00])))
    return b"".join(parts)


def test_full_parse():
    ies = parse_information_elements(build_blob())

    assert 1.0 in ies.supported_rates_mbps
    assert 11.0 in ies.supported_rates_mbps
    assert 18.0 in ies.supported_rates_mbps

    assert ies.bss_load is not None
    assert ies.bss_load.station_count == 11
    assert ies.bss_load.channel_utilization_pct == 20.0

    assert ies.rsn_present is True
    assert 1 in ies.rsn_akm_suites  # 802.1X

    assert ies.ht_capable is True
    assert ies.ht_40mhz is True

    assert ies.vht_capable is True
    assert ies.vht_width_mhz == 80
    assert ies.channel_width_mhz == 80  # VHT wins over HT

    assert ies.he_capable is True
    assert ies.country == "US"
    assert "00:50:f2" in ies.vendor_ouis


def test_empty_blob_notes():
    ies = parse_information_elements(b"")
    assert ies.bss_load is None
    assert any("no IE data" in note for note in ies.notes)


def test_truncated_element_is_ignored():
    # An element claiming length 10 but only 2 bytes present is dropped safely.
    blob = bytes([1, 10, 0x82, 0x84])
    ies = parse_information_elements(blob)
    assert ies.supported_rates_mbps == ()


def test_legacy_only_note():
    blob = _element(1, bytes([0x82, 0x84]))
    ies = parse_information_elements(blob)
    assert any("legacy-only" in note for note in ies.notes)
