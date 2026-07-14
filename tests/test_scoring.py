"""Unit tests for filtering, scoring and ranking.

These validate the *policy* behaviour the specification calls out explicitly:
weak 5 GHz is penalized vs strong 2.4 GHz, lower congestion scores higher, and
hard filters remove out-of-range candidates. No WLAN adapter is required.
"""

from __future__ import annotations

from wifi_selector.config import AppConfig
from wifi_selector.models import BssCandidate, BssLoad, ParsedIEs, PhyType
from wifi_selector.scoring import CandidateFilter, Scorer
from wifi_selector.utils import frequency_to_band, frequency_to_channel


def make_candidate(
    *,
    bssid: str,
    rssi: int,
    freq_khz: int,
    phy: PhyType = PhyType.HE,
    stations: int | None = None,
    utilization: float | None = None,
    max_rate: float = 600.0,
) -> BssCandidate:
    load = None
    if stations is not None and utilization is not None:
        load = BssLoad(stations, utilization, 0)
    ies = ParsedIEs(bss_load=load, he_capable=phy == PhyType.HE, channel_width_mhz=80)
    return BssCandidate(
        ssid="T-VIT",
        bssid=bssid,
        phy_type=phy,
        rssi_dbm=rssi,
        link_quality=0,
        frequency_khz=freq_khz,
        band=frequency_to_band(freq_khz),
        channel=frequency_to_channel(freq_khz),
        beacon_period_ms=100,
        capability_information=0x11,
        timestamp=0,
        host_timestamp=0,
        rates_mbps=(max_rate,),
        max_rate_mbps=max_rate,
        security_enabled=True,
        ies=ies,
    )


def base_config(**kw) -> AppConfig:
    return AppConfig(target_ssid="T-VIT", **kw)


def test_weak_5ghz_loses_to_strong_24ghz():
    cfg = base_config(band_5ghz_min_rssi_dbm=-70, weak_5ghz_penalty=0.5)
    weak_5 = make_candidate(bssid="aa:aa:aa:aa:aa:aa", rssi=-81, freq_khz=5180000)
    strong_24 = make_candidate(bssid="bb:bb:bb:bb:bb:bb", rssi=-56, freq_khz=2437000,
                               phy=PhyType.HT)
    ranked = Scorer(cfg).rank([weak_5, strong_24])
    assert ranked[0].candidate.bssid == "bb:bb:bb:bb:bb:bb"


def test_strong_5ghz_beats_strong_24ghz():
    cfg = base_config()
    strong_5 = make_candidate(bssid="aa:aa:aa:aa:aa:aa", rssi=-52, freq_khz=5180000)
    strong_24 = make_candidate(bssid="bb:bb:bb:bb:bb:bb", rssi=-52, freq_khz=2437000,
                               phy=PhyType.HT)
    ranked = Scorer(cfg).rank([strong_5, strong_24])
    assert ranked[0].candidate.bssid == "aa:aa:aa:aa:aa:aa"


def test_less_congested_wins_when_signal_equal():
    cfg = base_config()
    busy = make_candidate(bssid="aa:aa:aa:aa:aa:aa", rssi=-55, freq_khz=5180000,
                          stations=31, utilization=70.0)
    quiet = make_candidate(bssid="bb:bb:bb:bb:bb:bb", rssi=-55, freq_khz=5180000,
                           stations=5, utilization=15.0)
    ranked = Scorer(cfg).rank([busy, quiet])
    assert ranked[0].candidate.bssid == "bb:bb:bb:bb:bb:bb"


def test_min_rssi_hard_filter():
    cfg = base_config(min_rssi_dbm=-70)
    weak = make_candidate(bssid="aa:aa:aa:aa:aa:aa", rssi=-85, freq_khz=5180000)
    ok = make_candidate(bssid="bb:bb:bb:bb:bb:bb", rssi=-60, freq_khz=5180000)
    survivors = CandidateFilter(cfg).apply([weak, ok])
    assert [c.bssid for c in survivors] == ["bb:bb:bb:bb:bb:bb"]


def test_blacklist_and_whitelist():
    quiet = make_candidate(bssid="aa:aa:aa:aa:aa:aa", rssi=-55, freq_khz=5180000)
    other = make_candidate(bssid="bb:bb:bb:bb:bb:bb", rssi=-55, freq_khz=5180000)

    cfg_black = base_config(blacklist=("AA:AA:AA:AA:AA:AA",))
    assert [c.bssid for c in CandidateFilter(cfg_black).apply([quiet, other])] == [
        "bb:bb:bb:bb:bb:bb"
    ]

    cfg_white = base_config(whitelist=("aa:aa:aa:aa:aa:aa",))
    assert [c.bssid for c in CandidateFilter(cfg_white).apply([quiet, other])] == [
        "aa:aa:aa:aa:aa:aa"
    ]


def test_min_phy_generation_filter():
    cfg = base_config(min_phy_generation=4)  # require >= 802.11ac
    old = make_candidate(bssid="aa:aa:aa:aa:aa:aa", rssi=-55, freq_khz=2437000,
                         phy=PhyType.HT)  # gen 3
    new = make_candidate(bssid="bb:bb:bb:bb:bb:bb", rssi=-55, freq_khz=5180000,
                         phy=PhyType.HE)  # gen 5
    survivors = CandidateFilter(cfg).apply([old, new])
    assert [c.bssid for c in survivors] == ["bb:bb:bb:bb:bb:bb"]


def test_score_breakdown_is_populated():
    cfg = base_config()
    c = make_candidate(bssid="aa:aa:aa:aa:aa:aa", rssi=-55, freq_khz=5180000,
                       stations=10, utilization=30.0)
    breakdown = Scorer(cfg).score(c)
    assert 0 <= breakdown.total <= 130  # band bonus can lift slightly above 100
    assert set(breakdown.components) == {
        "signal", "channel_utilization", "station_count", "phy", "max_rate"
    }
