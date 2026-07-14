"""Unit tests for configuration loading and validation."""

from __future__ import annotations

import pytest

from wifi_selector.config import AppConfig, ScoreWeights
from wifi_selector.exceptions import ConfigurationError
from wifi_selector.models import PhyType


def test_requires_ssid():
    with pytest.raises(ConfigurationError):
        AppConfig(target_ssid="")


def test_from_mapping_rejects_unknown_key():
    with pytest.raises(ConfigurationError):
        AppConfig.from_mapping({"target_ssid": "X", "bogus_key": 1})


def test_from_mapping_parses_phys_and_weights():
    cfg = AppConfig.from_mapping(
        {
            "target_ssid": "T-VIT",
            "preferred_phys": ["802.11ax", "n", "b"],
            "weights": {"signal": 0.5, "phy": 0.5},
        }
    )
    assert cfg.preferred_phys == (PhyType.HE, PhyType.HT, PhyType.HRDSSS)
    assert isinstance(cfg.weights, ScoreWeights)
    assert cfg.weights.signal == 0.5


def test_bssid_lists_are_normalized():
    cfg = AppConfig(target_ssid="X", blacklist=("AA-BB-CC-DD-EE-FF",))
    assert cfg.blacklist == ("aa:bb:cc:dd:ee:ff",)


def test_ceiling_must_exceed_floor():
    with pytest.raises(ConfigurationError):
        AppConfig(target_ssid="X", rssi_score_floor_dbm=-40, rssi_score_ceiling_dbm=-90)


def test_with_overrides_ignores_none():
    cfg = AppConfig(target_ssid="X", min_rssi_dbm=-80)
    out = cfg.with_overrides(min_rssi_dbm=None, max_retries=5)
    assert out.min_rssi_dbm == -80
    assert out.max_retries == 5


def test_toml_roundtrip(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text(
        'target_ssid = "T-VIT"\n'
        "min_rssi_dbm = -80\n"
        "[weights]\n"
        "signal = 1.0\n",
        encoding="utf-8",
    )
    cfg = AppConfig.from_file(p)
    assert cfg.target_ssid == "T-VIT"
    assert cfg.min_rssi_dbm == -80
    assert cfg.weights.signal == 1.0
