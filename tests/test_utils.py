"""Unit tests for the pure helpers in :mod:`wifi_selector.utils`.

These run on any OS — they never touch the WLAN API.
"""

from __future__ import annotations

import pytest

from wifi_selector.utils import (
    format_bssid,
    frequency_to_band,
    frequency_to_channel,
    normalize_bssid,
    parse_bssid,
    rssi_to_quality,
    scale_linear,
)


def test_format_and_parse_roundtrip():
    assert format_bssid((0xA4, 0x2B, 0x8C, 0x00, 0x11, 0x22)) == "a4:2b:8c:00:11:22"
    assert parse_bssid("A4-2B-8C-00-11-22") == (0xA4, 0x2B, 0x8C, 0x00, 0x11, 0x22)
    assert normalize_bssid("A4:2B:8C:00:11:22") == "a4:2b:8c:00:11:22"


@pytest.mark.parametrize("bad", ["", "12:34", "zz:zz:zz:zz:zz:zz", "1:2:3:4:5:6:7"])
def test_parse_bssid_rejects_bad(bad):
    with pytest.raises(ValueError):
        parse_bssid(bad)


@pytest.mark.parametrize(
    "freq_khz,band",
    [(2412000, "2.4 GHz"), (2484000, "2.4 GHz"), (5180000, "5 GHz"),
     (5955000, "6 GHz"), (100, "unknown")],
)
def test_frequency_to_band(freq_khz, band):
    assert frequency_to_band(freq_khz) == band


@pytest.mark.parametrize(
    "freq_khz,channel",
    [(2412000, 1), (2437000, 6), (2472000, 13), (2484000, 14),
     (5180000, 36), (5745000, 149), (5955000, 1)],
)
def test_frequency_to_channel(freq_khz, channel):
    assert frequency_to_channel(freq_khz) == channel


def test_rssi_to_quality_clamps():
    assert rssi_to_quality(-30) == 100
    assert rssi_to_quality(-100) == 0
    assert rssi_to_quality(-75) == 50


def test_scale_linear():
    assert scale_linear(-45, -90, -45) == 1.0
    assert scale_linear(-90, -90, -45) == 0.0
    assert scale_linear(-67, -90, -45) == pytest.approx(0.5111, abs=1e-3)
    # degenerate range
    assert scale_linear(5, 3, 3) == 1.0
    assert scale_linear(1, 3, 3) == 0.0
