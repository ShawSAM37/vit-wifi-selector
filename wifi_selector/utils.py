"""Stateless helper functions shared across :mod:`wifi_selector`.

This module contains only pure functions (no I/O, no global state) so it can be
imported by any other module without creating cycles. Everything here is unit
testable without a WLAN adapter.
"""

from __future__ import annotations

from typing import Iterable

# ---------------------------------------------------------------------------
# BSSID / MAC helpers
# ---------------------------------------------------------------------------


def format_bssid(raw: Iterable[int]) -> str:
    """Format a 6-byte MAC address as a lowercase colon-separated string.

    Args:
        raw: An iterable of six integers (0-255), e.g. a ``DOT11_MAC_ADDRESS``.

    Returns:
        A string like ``"a4:2b:8c:00:11:22"``.
    """
    return ":".join(f"{b & 0xFF:02x}" for b in raw)


def parse_bssid(text: str) -> tuple[int, ...]:
    """Parse a BSSID string into a 6-tuple of integers.

    Accepts colon- or hyphen-separated forms, case-insensitive.

    Args:
        text: A MAC address such as ``"A4-2B-8C-00-11-22"``.

    Returns:
        A tuple of six ints suitable for filling a ``DOT11_MAC_ADDRESS``.

    Raises:
        ValueError: If ``text`` is not a well-formed 6-octet MAC.
    """
    parts = text.replace("-", ":").strip().split(":")
    if len(parts) != 6:
        raise ValueError(f"invalid BSSID {text!r}: expected 6 octets")
    try:
        octets = tuple(int(p, 16) for p in parts)
    except ValueError as exc:  # pragma: no cover - trivial
        raise ValueError(f"invalid BSSID {text!r}: {exc}") from exc
    if any(o < 0 or o > 0xFF for o in octets):
        raise ValueError(f"invalid BSSID {text!r}: octet out of range")
    return octets


def normalize_bssid(text: str) -> str:
    """Return the canonical lowercase colon form of an arbitrary BSSID string."""
    return format_bssid(parse_bssid(text))


# ---------------------------------------------------------------------------
# RF helpers
# ---------------------------------------------------------------------------


def khz_to_mhz(freq_khz: int) -> int:
    """Convert a channel-centre frequency from kHz (as WLAN reports it) to MHz."""
    return round(freq_khz / 1000)


def frequency_to_band(freq_khz: int) -> str:
    """Classify a centre frequency (kHz) into a human band label.

    Returns one of ``"2.4 GHz"``, ``"5 GHz"``, ``"6 GHz"`` or ``"unknown"``.
    """
    mhz = khz_to_mhz(freq_khz)
    if 2400 <= mhz <= 2500:
        return "2.4 GHz"
    if 4900 <= mhz <= 5900:
        return "5 GHz"
    if 5925 <= mhz <= 7125:
        return "6 GHz"
    return "unknown"


def frequency_to_channel(freq_khz: int) -> int | None:
    """Derive the IEEE 802.11 channel number from a centre frequency (kHz).

    Covers 2.4 GHz, 5 GHz and 6 GHz. Returns ``None`` for frequencies that do
    not map onto a standard channel plan.
    """
    mhz = khz_to_mhz(freq_khz)
    # 2.4 GHz
    if mhz == 2484:
        return 14
    if 2412 <= mhz <= 2472:
        return (mhz - 2412) // 5 + 1
    # 5 GHz — channels are centred on 5000 + 5 * n
    if 5000 <= mhz <= 5900:
        return (mhz - 5000) // 5
    # 6 GHz — channels are centred on 5950 + 5 * n (channel 1 = 5955 MHz)
    if 5925 <= mhz <= 7125:
        return (mhz - 5950) // 5
    return None


def rssi_to_quality(rssi_dbm: int) -> int:
    """Approximate Windows' 0-100 signal-quality scale from an RSSI in dBm.

    Windows itself derives ``wlanSignalQuality`` this way: it linearly maps the
    range [-100 dBm, -50 dBm] onto [0, 100] and clamps outside it. We reproduce
    the formula so a quality value is always available even when only RSSI is.
    """
    if rssi_dbm <= -100:
        return 0
    if rssi_dbm >= -50:
        return 100
    return 2 * (rssi_dbm + 100)


def clamp(value: float, low: float, high: float) -> float:
    """Clamp ``value`` into the inclusive range [``low``, ``high``]."""
    return max(low, min(high, value))


def scale_linear(value: float, lo: float, hi: float) -> float:
    """Linearly map ``value`` from [``lo``, ``hi``] onto [0.0, 1.0], clamped.

    If ``hi == lo`` the function returns 1.0 for ``value >= hi`` else 0.0, which
    keeps the scorer well-defined for degenerate configuration.
    """
    if hi == lo:
        return 1.0 if value >= hi else 0.0
    return clamp((value - lo) / (hi - lo), 0.0, 1.0)
