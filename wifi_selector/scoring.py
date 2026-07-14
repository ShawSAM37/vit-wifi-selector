"""Candidate filtering, scoring and ranking.

This module implements the tail of the pipeline::

    Normalize -> Hard Filters -> Band Policy -> PHY Policy
              -> Congestion Score -> Signal Score -> Weighted Score -> Ranking

Every threshold, weight and policy comes from
:class:`~wifi_selector.config.AppConfig`; there are no hardcoded magic numbers.
The two public classes have single responsibilities:

* :class:`CandidateFilter` — apply *hard* include/exclude rules.
* :class:`Scorer` — compute a normalized, weighted score and rank survivors.
"""

from __future__ import annotations

from .config import AppConfig
from .logger import get_logger
from .models import BssCandidate, RankedCandidate, ScoreBreakdown
from .utils import scale_linear

_log = get_logger()


class CandidateFilter:
    """Apply configurable hard filters to the candidate list.

    A candidate must pass *every* enabled rule to survive. Rejections are logged
    at DEBUG with the specific reason so a user can see why an AP was dropped.
    """

    def __init__(self, config: AppConfig) -> None:
        self._config = config

    def apply(self, candidates: list[BssCandidate]) -> list[BssCandidate]:
        """Return the sublist of ``candidates`` that pass all hard filters."""
        survivors: list[BssCandidate] = []
        for c in candidates:
            reason = self._reject_reason(c)
            if reason is None:
                survivors.append(c)
            else:
                _log.debug("Filtered out %s: %s", c.bssid, reason)
        _log.info("%d/%d candidate(s) passed hard filters", len(survivors), len(candidates))
        return survivors

    def _reject_reason(self, c: BssCandidate) -> str | None:
        cfg = self._config
        if cfg.whitelist and c.bssid not in cfg.whitelist:
            return "not in whitelist"
        if c.bssid in cfg.blacklist:
            return "blacklisted"
        if c.rssi_dbm < cfg.min_rssi_dbm:
            return f"RSSI {c.rssi_dbm} < min {cfg.min_rssi_dbm}"
        if c.phy_type.generation < cfg.min_phy_generation:
            return (
                f"PHY {c.phy_type.label} gen {c.phy_type.generation}"
                f" < min gen {cfg.min_phy_generation}"
            )
        return None


class Scorer:
    """Compute component and weighted scores, then rank candidates.

    The final score is on a 0-100 scale. Each component is first normalized to
    [0, 1] (higher is always better), combined with the configured weights, and
    then adjusted by the multiplicative band policy (weak-5 GHz penalty and a
    small band-preference bonus).
    """

    def __init__(self, config: AppConfig) -> None:
        self._config = config
        weights = config.weights.as_dict()
        total = sum(weights.values()) or 1.0
        self._weights = {k: v / total for k, v in weights.items()}

    # ------------------------------------------------------------------
    def rank(self, candidates: list[BssCandidate]) -> list[RankedCandidate]:
        """Score every candidate and return them sorted best-first."""
        ranked = [RankedCandidate(c, self.score(c)) for c in candidates]
        ranked.sort(key=lambda r: r.score.total, reverse=True)
        return ranked

    # ------------------------------------------------------------------
    def score(self, c: BssCandidate) -> ScoreBreakdown:
        """Compute the full :class:`ScoreBreakdown` for one candidate."""
        components = {
            "signal": self._signal_score(c),
            "channel_utilization": self._utilization_score(c),
            "station_count": self._station_score(c),
            "phy": self._phy_score(c),
            "max_rate": self._rate_score(c),
        }
        weighted = {k: components[k] * self._weights[k] for k in components}
        base = sum(weighted.values()) * 100.0

        multiplier, penalties = self._band_policy(c)
        total = round(base * multiplier, 2)

        return ScoreBreakdown(
            components={k: round(v, 3) for k, v in components.items()},
            weighted={k: round(v * 100, 2) for k, v in weighted.items()},
            total=total,
            penalties=tuple(penalties),
        )

    # -- individual factors --------------------------------------------
    def _signal_score(self, c: BssCandidate) -> float:
        """Higher RSSI is better; mapped over the configured floor/ceiling."""
        return scale_linear(
            c.rssi_dbm,
            self._config.rssi_score_floor_dbm,
            self._config.rssi_score_ceiling_dbm,
        )

    def _utilization_score(self, c: BssCandidate) -> float:
        """Lower channel utilization is better. Neutral (0.5) when unknown."""
        load = c.ies.bss_load
        if load is None:
            return 0.5
        used = scale_linear(load.channel_utilization_pct, 0.0, self._config.utilization_full_pct)
        return 1.0 - used

    def _station_score(self, c: BssCandidate) -> float:
        """Fewer associated stations is better. Neutral (0.5) when unknown."""
        load = c.ies.bss_load
        if load is None:
            return 0.5
        used = scale_linear(load.station_count, 0.0, float(self._config.assumed_max_stations))
        return 1.0 - used

    def _phy_score(self, c: BssCandidate) -> float:
        """Prefer newer PHYs, honouring the configured preference order."""
        prefs = self._config.preferred_phys
        if c.phy_type in prefs:
            # index 0 (most preferred) -> 1.0, last -> small positive value.
            idx = prefs.index(c.phy_type)
            return 1.0 - idx / max(len(prefs), 1)
        # Fall back to the intrinsic generation rank (0..6) normalized.
        return scale_linear(float(c.phy_type.generation), 0.0, 6.0)

    def _rate_score(self, c: BssCandidate) -> float:
        """Higher advertised max data rate is better (normalized to ~1300 Mbps)."""
        return scale_linear(c.max_rate_mbps, 0.0, 1300.0)

    # -- band policy ---------------------------------------------------
    def _band_policy(self, c: BssCandidate) -> tuple[float, list[str]]:
        """Return a multiplicative score adjustment and any penalty notes.

        Implements "prefer 5 GHz only when strong enough": a 5 GHz (or 6 GHz)
        AP weaker than :attr:`AppConfig.band_5ghz_min_rssi_dbm` is penalized so a
        solid 2.4 GHz AP can out-rank a marginal 5 GHz one. A small ordered
        band-preference bonus breaks ties in favour of higher bands.
        """
        cfg = self._config
        multiplier = 1.0
        notes: list[str] = []

        if c.band in ("5 GHz", "6 GHz") and c.rssi_dbm < cfg.band_5ghz_min_rssi_dbm:
            multiplier *= cfg.weak_5ghz_penalty
            notes.append(
                f"weak {c.band} (RSSI {c.rssi_dbm} < {cfg.band_5ghz_min_rssi_dbm}) "
                f"x{cfg.weak_5ghz_penalty}"
            )

        if c.band in cfg.band_preference:
            rank = cfg.band_preference.index(c.band)
            bonus = 1.0 + cfg.band_bonus * (len(cfg.band_preference) - 1 - rank)
            multiplier *= bonus

        return multiplier, notes
