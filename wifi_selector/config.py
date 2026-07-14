"""Configuration model and loader.

Every tunable behaviour in the application lives here as a typed field with a
documented default. There are **no magic numbers elsewhere** — filters, weights,
policies, retry counts and timeouts are all read from an :class:`AppConfig`
instance that is constructed once in ``main`` and injected into every component.

Configuration precedence (lowest to highest):

    dataclass defaults  <  TOML file  <  command-line overrides

The file format is TOML (parsed with the standard-library ``tomllib`` on
Python 3.11+). A fully commented example lives at ``config.example.toml``.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field, fields, replace
from pathlib import Path
from typing import Any

from .exceptions import ConfigurationError
from .models import PhyType
from .utils import normalize_bssid


@dataclass(frozen=True, slots=True)
class ScoreWeights:
    """Relative importance of each scoring factor.

    Weights are normalized internally, so only their *ratios* matter — a set of
    ``{signal: 2, utilization: 1}`` weights signal twice as heavily as
    utilization regardless of the absolute numbers.
    """

    signal: float = 0.40
    channel_utilization: float = 0.25
    station_count: float = 0.15
    phy: float = 0.15
    max_rate: float = 0.05

    def as_dict(self) -> dict[str, float]:
        return {
            "signal": self.signal,
            "channel_utilization": self.channel_utilization,
            "station_count": self.station_count,
            "phy": self.phy,
            "max_rate": self.max_rate,
        }


@dataclass(frozen=True, slots=True)
class AppConfig:
    """Complete, immutable application configuration.

    Attributes:
        target_ssid: The SSID whose BSSIDs we evaluate and connect to. Required.
        interface_guid: Optional GUID string to pin a specific adapter. When
            ``None`` the first wireless interface is used.

        min_rssi_dbm: Hard filter — candidates weaker than this are discarded.
        rssi_score_floor_dbm / rssi_score_ceiling_dbm: The RSSI range mapped
            onto the signal sub-score [0, 1].

        band_5ghz_min_rssi_dbm: A 5 GHz AP whose RSSI is below this threshold is
            penalized (see :attr:`weak_5ghz_penalty`) — this implements the
            "prefer 5 GHz only when strong enough" policy.
        weak_5ghz_penalty: Multiplicative penalty (0-1) applied to a weak 5 GHz
            candidate's final score.
        band_preference: Ordered band labels; a small bonus is applied in order.
        band_bonus: Per-rank multiplicative bonus for band preference.

        min_phy_generation: Hard filter — candidates on an older PHY generation
            than this are discarded (see :attr:`PhyType.generation`).
        preferred_phys: Ordered PHY preference used for the PHY sub-score.

        assumed_max_stations: Station count treated as "fully loaded" (score 0)
            when a BSS Load IE is present.
        utilization_full_pct: Channel utilization treated as "fully loaded".

        whitelist / blacklist: Optional BSSID allow/deny lists (normalized).

        max_retries: Connection verification retries before giving up.
        retry_delay_seconds: Delay between connection attempts.
        scan_timeout_seconds: Max time to wait for scan completion.
        scan_settle_seconds: Fallback settle time if no scan-complete
            notification is delivered (see :mod:`scanner`).
        connect_timeout_seconds: Max time to wait for association to complete.

        reconnect_if_best: When ``False`` (default) and we are already on the
            top-ranked BSSID, exit without reconnecting.

        log_level: Logging verbosity name (DEBUG/INFO/WARNING/ERROR).
        log_json: Emit machine-readable JSON lines instead of pretty text.
        dry_run: Perform scan/score/rank but never call WlanConnect.
    """

    # --- identity -------------------------------------------------------
    target_ssid: str = ""
    interface_guid: str | None = None

    # --- signal / filtering --------------------------------------------
    min_rssi_dbm: int = -85
    rssi_score_floor_dbm: int = -90
    rssi_score_ceiling_dbm: int = -45

    # --- band policy ----------------------------------------------------
    band_5ghz_min_rssi_dbm: int = -70
    weak_5ghz_penalty: float = 0.60
    band_preference: tuple[str, ...] = ("5 GHz", "6 GHz", "2.4 GHz")
    band_bonus: float = 0.03

    # --- PHY policy -----------------------------------------------------
    min_phy_generation: int = 0
    preferred_phys: tuple[PhyType, ...] = (
        PhyType.HE,
        PhyType.VHT,
        PhyType.HT,
        PhyType.ERP,
        PhyType.HRDSSS,
    )

    # --- congestion -----------------------------------------------------
    assumed_max_stations: int = 40
    utilization_full_pct: float = 100.0

    # --- lists ----------------------------------------------------------
    whitelist: tuple[str, ...] = ()
    blacklist: tuple[str, ...] = ()

    # --- weights --------------------------------------------------------
    weights: ScoreWeights = field(default_factory=ScoreWeights)

    # --- connection / retry --------------------------------------------
    max_retries: int = 3
    retry_delay_seconds: float = 3.0
    scan_timeout_seconds: float = 8.0
    scan_settle_seconds: float = 4.0
    connect_timeout_seconds: float = 12.0
    reconnect_if_best: bool = False

    # --- output ---------------------------------------------------------
    log_level: str = "INFO"
    log_json: bool = False
    dry_run: bool = False

    # ------------------------------------------------------------------
    def __post_init__(self) -> None:
        # Frozen dataclass: validate but do not mutate (use object.__setattr__
        # only for normalization of list contents).
        if not self.target_ssid:
            raise ConfigurationError("target_ssid must be set")
        if self.rssi_score_ceiling_dbm <= self.rssi_score_floor_dbm:
            raise ConfigurationError(
                "rssi_score_ceiling_dbm must be greater than rssi_score_floor_dbm"
            )
        if not 0.0 <= self.weak_5ghz_penalty <= 1.0:
            raise ConfigurationError("weak_5ghz_penalty must be in [0, 1]")
        if self.max_retries < 0:
            raise ConfigurationError("max_retries must be >= 0")
        # Normalize BSSID lists in place (frozen -> object.__setattr__).
        object.__setattr__(
            self, "whitelist", tuple(normalize_bssid(b) for b in self.whitelist)
        )
        object.__setattr__(
            self, "blacklist", tuple(normalize_bssid(b) for b in self.blacklist)
        )

    # ------------------------------------------------------------------
    @classmethod
    def from_file(cls, path: str | Path) -> "AppConfig":
        """Construct an :class:`AppConfig` from a TOML file.

        Unknown keys raise :class:`ConfigurationError` so typos in a config file
        fail loudly instead of being silently ignored.
        """
        path = Path(path)
        if not path.is_file():
            raise ConfigurationError(f"config file not found: {path}")
        with path.open("rb") as fh:
            data: dict[str, Any] = tomllib.load(fh)
        return cls.from_mapping(data)

    @classmethod
    def from_mapping(cls, data: dict[str, Any]) -> "AppConfig":
        """Construct an :class:`AppConfig` from a plain dictionary."""
        data = dict(data)
        weights_data = data.pop("weights", None)
        kwargs: dict[str, Any] = {}
        known = {f.name for f in fields(cls)}
        for key, value in data.items():
            if key not in known:
                raise ConfigurationError(f"unknown configuration key: {key!r}")
            if key == "preferred_phys":
                value = tuple(cls._coerce_phy(v) for v in value)
            elif key in {"band_preference", "whitelist", "blacklist"}:
                value = tuple(value)
            kwargs[key] = value
        if weights_data is not None:
            kwargs["weights"] = ScoreWeights(**weights_data)
        return cls(**kwargs)

    @staticmethod
    def _coerce_phy(value: Any) -> PhyType:
        """Accept a PhyType, its int value, or a name string like '802.11ax'."""
        if isinstance(value, PhyType):
            return value
        if isinstance(value, int):
            return PhyType(value)
        text = str(value).strip().lower()
        aliases = {
            "802.11ax": PhyType.HE, "ax": PhyType.HE, "he": PhyType.HE,
            "802.11ac": PhyType.VHT, "ac": PhyType.VHT, "vht": PhyType.VHT,
            "802.11n": PhyType.HT, "n": PhyType.HT, "ht": PhyType.HT,
            "802.11g": PhyType.ERP, "g": PhyType.ERP, "erp": PhyType.ERP,
            "802.11a": PhyType.OFDM, "a": PhyType.OFDM, "ofdm": PhyType.OFDM,
            "802.11b": PhyType.HRDSSS, "b": PhyType.HRDSSS,
        }
        if text in aliases:
            return aliases[text]
        raise ConfigurationError(f"unknown PHY {value!r}")

    def with_overrides(self, **overrides: Any) -> "AppConfig":
        """Return a copy with the given fields replaced (ignoring ``None``)."""
        clean = {k: v for k, v in overrides.items() if v is not None}
        return replace(self, **clean)
