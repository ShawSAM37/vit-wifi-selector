"""Domain models — enums and dataclasses that describe the WLAN world.

These types are the boundary between the raw ``ctypes`` layer (:mod:`wlan_api`)
and the rest of the application. Everything above :mod:`wlan_api` speaks in
terms of these immutable, fully typed dataclasses rather than C structures, so
scoring, filtering and logging never touch a pointer.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass, field
from typing import Mapping


# ---------------------------------------------------------------------------
# Enumerations mirroring DOT11_* constants
# ---------------------------------------------------------------------------


class PhyType(enum.IntEnum):
    """DOT11_PHY_TYPE — the physical-layer technology of a BSS.

    Values match the ``DOT11_PHY_TYPE`` enumeration in ``windot11.h``.
    :data:`generation` gives an orderable rank so the scorer can prefer newer
    PHYs (802.11ax > ac > n > g > ...).
    """

    UNKNOWN = 0
    FHSS = 1
    DSSS = 2
    IR_BASEBAND = 3
    OFDM = 4          # 802.11a
    HRDSSS = 5        # 802.11b
    ERP = 6           # 802.11g
    HT = 7            # 802.11n
    VHT = 8           # 802.11ac
    DMG = 9           # 802.11ad
    HE = 10           # 802.11ax
    EHT = 11          # 802.11be
    IHV_START = 0x80000000

    @property
    def generation(self) -> int:
        """A monotonically increasing 'newness' rank (higher is newer)."""
        return {
            PhyType.HRDSSS: 1,  # b
            PhyType.DSSS: 1,
            PhyType.ERP: 2,     # g
            PhyType.OFDM: 2,    # a (same generation era as g)
            PhyType.HT: 3,      # n
            PhyType.VHT: 4,     # ac
            PhyType.HE: 5,      # ax
            PhyType.EHT: 6,     # be
        }.get(self, 0)

    @property
    def label(self) -> str:
        """Marketing-style label, e.g. ``'802.11ax'``."""
        return {
            PhyType.OFDM: "802.11a",
            PhyType.HRDSSS: "802.11b",
            PhyType.ERP: "802.11g",
            PhyType.HT: "802.11n",
            PhyType.VHT: "802.11ac",
            PhyType.HE: "802.11ax",
            PhyType.EHT: "802.11be",
            PhyType.DMG: "802.11ad",
        }.get(self, self.name.lower())


class AuthAlgorithm(enum.IntEnum):
    """DOT11_AUTH_ALGORITHM values."""

    OPEN = 1
    SHARED_KEY = 2
    WPA = 3
    WPA_PSK = 4
    WPA_NONE = 5
    RSNA = 6            # WPA2 enterprise (802.1X)
    RSNA_PSK = 7        # WPA2 personal
    WPA3 = 8
    WPA3_SAE = 9        # WPA3 personal
    OWE = 10
    WPA3_ENT_192 = 11
    IHV_START = 0x80000000

    @property
    def label(self) -> str:
        return {
            AuthAlgorithm.OPEN: "Open",
            AuthAlgorithm.SHARED_KEY: "Shared Key",
            AuthAlgorithm.WPA: "WPA-Enterprise",
            AuthAlgorithm.WPA_PSK: "WPA-Personal",
            AuthAlgorithm.RSNA: "WPA2-Enterprise",
            AuthAlgorithm.RSNA_PSK: "WPA2-Personal",
            AuthAlgorithm.WPA3: "WPA3-Enterprise",
            AuthAlgorithm.WPA3_SAE: "WPA3-Personal",
            AuthAlgorithm.OWE: "Enhanced Open (OWE)",
            AuthAlgorithm.WPA3_ENT_192: "WPA3-Enterprise 192-bit",
        }.get(self, self.name)


class CipherAlgorithm(enum.IntEnum):
    """DOT11_CIPHER_ALGORITHM values."""

    NONE = 0x00
    WEP40 = 0x01
    TKIP = 0x02
    CCMP = 0x04            # AES-CCMP (WPA2)
    WEP104 = 0x05
    BIP = 0x06
    GCMP = 0x08
    GCMP_256 = 0x09
    WEP = 0x101
    IHV_START = 0x80000000

    @property
    def label(self) -> str:
        return {
            CipherAlgorithm.NONE: "None",
            CipherAlgorithm.WEP40: "WEP-40",
            CipherAlgorithm.TKIP: "TKIP",
            CipherAlgorithm.CCMP: "AES-CCMP",
            CipherAlgorithm.WEP104: "WEP-104",
            CipherAlgorithm.BIP: "BIP",
            CipherAlgorithm.GCMP: "GCMP-128",
            CipherAlgorithm.GCMP_256: "GCMP-256",
            CipherAlgorithm.WEP: "WEP",
        }.get(self, self.name)


class InterfaceState(enum.IntEnum):
    """WLAN_INTERFACE_STATE values."""

    NOT_READY = 0
    CONNECTED = 1
    AD_HOC_FORMED = 2
    DISCONNECTING = 3
    DISCONNECTED = 4
    ASSOCIATING = 5
    DISCOVERING = 6
    AUTHENTICATING = 7


# ---------------------------------------------------------------------------
# Information Element models
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class BssLoad:
    """Contents of the BSS Load information element (IE 11, 802.11e/QBSS).

    Attributes:
        station_count: Number of associated stations reported by the AP.
        channel_utilization_pct: Fraction of time the channel is sensed busy,
            expressed as a percentage in [0, 100]. Derived from the raw 0-255
            byte (``raw / 255 * 100``).
        available_admission_capacity: Remaining amount of medium time available
            for admission control, in units of 32 microseconds/second.
    """

    station_count: int
    channel_utilization_pct: float
    available_admission_capacity: int


@dataclass(frozen=True, slots=True)
class ParsedIEs:
    """Structured view of the information elements parsed from a beacon frame.

    Every field is optional: an absent IE is represented by ``None`` (or an
    empty collection), and :attr:`notes` records *why* something could not be
    decoded so the log can be honest about gaps.
    """

    supported_rates_mbps: tuple[float, ...] = ()
    extended_rates_mbps: tuple[float, ...] = ()
    bss_load: BssLoad | None = None
    ht_capable: bool = False
    ht_40mhz: bool = False
    vht_capable: bool = False
    vht_width_mhz: int | None = None
    he_capable: bool = False
    rsn_present: bool = False
    rsn_akm_suites: tuple[int, ...] = ()
    channel_width_mhz: int | None = None
    country: str | None = None
    vendor_ouis: tuple[str, ...] = ()
    raw_element_ids: tuple[int, ...] = ()
    notes: tuple[str, ...] = ()


# ---------------------------------------------------------------------------
# BSSID candidate
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class BssCandidate:
    """One access point (BSSID) of the target SSID and everything known about it.

    This aggregates the fixed fields from ``WLAN_BSS_ENTRY`` with the decoded
    :class:`ParsedIEs`. It is the unit of work for filtering and scoring.
    """

    ssid: str
    bssid: str
    phy_type: PhyType
    rssi_dbm: int
    link_quality: int
    frequency_khz: int
    band: str
    channel: int | None
    beacon_period_ms: int
    capability_information: int
    timestamp: int
    host_timestamp: int
    rates_mbps: tuple[float, ...]
    max_rate_mbps: float
    security_enabled: bool
    ies: ParsedIEs

    @property
    def channel_width_mhz(self) -> int | None:
        """Best available channel-width estimate from the parsed IEs."""
        return self.ies.channel_width_mhz


@dataclass(frozen=True, slots=True)
class ScoreBreakdown:
    """The component scores and final weighted score for one candidate.

    Attributes:
        components: Mapping of factor name -> normalized [0, 1] sub-score.
        weighted: Mapping of factor name -> weighted contribution.
        total: Final score (0-100) after applying weights and band/PHY policy.
        penalties: Human-readable notes about any penalties applied.
    """

    components: Mapping[str, float]
    weighted: Mapping[str, float]
    total: float
    penalties: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class RankedCandidate:
    """A candidate paired with its score, used for ranking output."""

    candidate: BssCandidate
    score: ScoreBreakdown


@dataclass(frozen=True, slots=True)
class AdapterInfo:
    """WLAN adapter identity and capabilities."""

    guid: str
    description: str
    state: InterfaceState
    radio_on: bool | None = None
    supported_phys: tuple[PhyType, ...] = ()
    current_operation_mode: str | None = None
    connected_profile: str | None = None


@dataclass(frozen=True, slots=True)
class CurrentConnection:
    """The interface's current association, from WLAN_CONNECTION_ATTRIBUTES."""

    state: InterfaceState
    profile_name: str
    ssid: str
    bssid: str
    phy_type: PhyType
    signal_quality: int
    rx_rate_kbps: int
    tx_rate_kbps: int
    auth: AuthAlgorithm
    cipher: CipherAlgorithm
    security_enabled: bool

    @property
    def connected(self) -> bool:
        return self.state == InterfaceState.CONNECTED
