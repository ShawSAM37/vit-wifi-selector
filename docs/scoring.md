# Scoring model

The scoring engine turns each surviving BSSID into a single **0–100** number so
they can be ranked. It is implemented in
[`wifi_selector/scoring.py`](../wifi_selector/scoring.py) and is entirely driven
by [`AppConfig`](../wifi_selector/config.py) — there are no hardcoded thresholds.

## Pipeline position

```
… → Hard Filters → [Signal | Utilization | Stations | PHY | Rate] → Weighted → Band Policy → Rank
```

Hard filters (in `CandidateFilter`) run first and are *binary*: a candidate that
fails any enabled rule is discarded, never scored. Scoring (in `Scorer`) then
applies only to survivors.

## Hard filters

| Filter | Config key(s) | Rule |
|---|---|---|
| Whitelist | `whitelist` | if set, BSSID must be in it |
| Blacklist | `blacklist` | BSSID must not be in it |
| Min RSSI | `min_rssi_dbm` | `rssi >= min_rssi_dbm` |
| Min PHY generation | `min_phy_generation` | `phy.generation >= min` (n=3, ac=4, ax=5) |

## Component scores (each normalized to 0.0–1.0, higher = better)

### Signal
```
signal = scale_linear(rssi, rssi_score_floor_dbm, rssi_score_ceiling_dbm)
```
RSSI at/below the floor → 0.0; at/above the ceiling → 1.0; linear between.
Defaults map [-90 dBm, -45 dBm] → [0, 1].

### Channel utilization
```
utilization_score = 1 - scale_linear(util%, 0, utilization_full_pct)
```
From the BSS Load IE. Lower busy-time scores higher. **Neutral 0.5 when the IE
is absent** (we don't penalize an AP for not advertising load).

### Station count
```
station_score = 1 - scale_linear(stations, 0, assumed_max_stations)
```
Fewer associated clients scores higher. Neutral 0.5 when unknown.

### PHY
Prefer newer PHYs using the configured `preferred_phys` order. The most
preferred entry scores 1.0 and later entries decrease linearly. A PHY not in the
list falls back to its intrinsic generation rank (b=1 … be=6) normalized to
[0,1]. Default preference: `ax > ac > n > g > b`.

### Max data rate
```
rate_score = scale_linear(max_rate_mbps, 0, 1300)
```
Higher advertised max rate scores higher (1300 Mbps ≈ a strong 80 MHz AX rate).

## Weighting

The five component scores are combined with configurable weights (from the
`[weights]` table), which are **normalized internally** so only their ratios
matter:

```
base = 100 * Σ (component_i * normalized_weight_i)
```

Default weights:

| Factor | Weight |
|---|---:|
| signal | 0.40 |
| channel_utilization | 0.25 |
| station_count | 0.15 |
| phy | 0.15 |
| max_rate | 0.05 |

## Band policy (the "prefer 5 GHz only when strong" rule)

After the weighted base score, a **multiplicative** band adjustment is applied:

1. **Weak high-band penalty.** If the AP is 5 GHz or 6 GHz *and* its RSSI is
   below `band_5ghz_min_rssi_dbm`, multiply the score by `weak_5ghz_penalty`
   (default 0.60). This is what lets a solid 2.4 GHz AP out-rank a marginal
   5 GHz one — 5 GHz signal attenuates faster, so a distant 5 GHz AP is often a
   worse choice than a near 2.4 GHz one.
2. **Band preference bonus.** A small ordered bonus (`band_bonus`, default 0.03
   per rank) favours higher bands as a tie-breaker when signal is comparable.

### Worked example (from the specification)

```
5 GHz  AP  RSSI -81  →  base score, then × 0.60 penalty (below -70 threshold)
2.4 GHz AP RSSI -56  →  strong signal score, no penalty, preferred
Result: the 2.4 GHz AP is selected.
```

vs.

```
5 GHz  AP  RSSI -52  →  strong, above threshold, + band bonus
2.4 GHz AP RSSI -52  →  strong, but lower band bonus
Result: the 5 GHz AP is selected.
```

Both of these are covered by unit tests in
[`tests/test_scoring.py`](../tests/test_scoring.py)
(`test_weak_5ghz_loses_to_strong_24ghz`, `test_strong_5ghz_beats_strong_24ghz`).

## Output

`Scorer.score()` returns a [`ScoreBreakdown`](../wifi_selector/models.py) with:

- `components` — each 0–1 sub-score,
- `weighted` — each factor's weighted contribution (0–100 scale),
- `total` — the final score after band policy,
- `penalties` — human-readable notes about any multiplier applied.

`Scorer.rank()` sorts candidates by `total` descending. `main` logs the full
ranked table with per-candidate RSSI, band, channel/width, client count,
utilization and PHY, so the decision is fully auditable.

## Tuning guidance

- Care about **throughput**? Raise `phy` and `max_rate` weights.
- Care about **stability on the move**? Raise `signal` and the
  `band_5ghz_min_rssi_dbm` threshold.
- Care about **avoiding congested APs**? Raise `channel_utilization` and
  `station_count` weights (only effective where APs advertise BSS Load).
- Want to **force** a subset of APs? Use `whitelist`. Want to **avoid** known-bad
  APs? Use `blacklist`.
