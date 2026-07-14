# IEEE 802.11 Information Elements

Beacon and probe-response frames carry a variable list of **Information
Elements** (IEs) after the fixed fields. Each IE is a `(Element ID, Length,
payload)` triplet. `WlanGetNetworkBssList` returns the raw IE blob for every BSS
via `ulIeOffset` / `ulIeSize`, and
[`wifi_selector/ie_parser.py`](../wifi_selector/ie_parser.py) decodes the subset
that matters for AP selection.

Reference: IEEE Std 802.11-2020, clause 9.4.2 (Elements).

## Framing

```
+--------+--------+------------------ ... --------+
| EID(1) | Len(1) |         payload (Len bytes)    |
+--------+--------+------------------ ... --------+
```

Element ID **255** is the *Element ID Extension* namespace: its first payload
byte is a sub-ID, so newer elements (HE/802.11ax and later) are addressed as
`(255, ext_id)`. The parser handles both forms in `_iter_elements`, and skips a
truncated trailing element rather than crashing (beacons can be captured
mid-frame).

## Elements decoded

| EID | Element | What we extract | Why it matters |
|----:|---------|-----------------|----------------|
| 1 | Supported Rates | rates (Mbit/s) | legacy data-rate capability, feeds max-rate |
| 50 | Extended Supported Rates | more rates | the rest of the legacy rate set |
| 7 | Country | 2-char country code | regulatory context (informational) |
| 11 | **BSS Load (QBSS)** | station count, channel utilization %, admission capacity | **congestion** — the headline load metric |
| 45 | HT Capabilities | present? 40 MHz supported? | 802.11n presence + width hint |
| 61 | HT Operation | secondary-channel offset → 20/40 MHz | channel width when no VHT |
| 48 | RSN | present? AKM suite list | security (WPA2/WPA3), 802.1X detection |
| 191 | VHT Capabilities | present? | 802.11ac presence |
| 192 | VHT Operation | channel width field → 80/160 MHz | channel width |
| 255/35 | HE Capabilities (ext) | present? | 802.11ax presence |
| 221 | Vendor Specific | OUI (e.g. `00:50:f2` WMM) | informational; QoS hints |

Everything is surfaced on the immutable
[`ParsedIEs`](../wifi_selector/models.py) dataclass.

## The BSS Load element (EID 11) in detail

This 5-byte element is the single most useful IE for AP selection because it
reports *how busy the AP already is*:

```
+----------------------+------------------------+-----------------------------+
| Station Count (2, LE)| Channel Utilization (1)| Available Admission Cap (2) |
+----------------------+------------------------+-----------------------------+
```

- **Station Count** — associated stations. Fewer is better (less contention).
- **Channel Utilization** — a 0–255 byte = fraction of time the AP sensed the
  medium busy. We convert to a percentage: `raw / 255 * 100`. Lower is better.
- **Available Admission Capacity** — remaining medium time for admission
  control, in units of 32 µs/s (surfaced but not scored).

Decoded into [`BssLoad`](../wifi_selector/models.py).

> **Not all APs advertise BSS Load.** Consumer APs and some enterprise
> configurations omit it. When absent, the scorer treats congestion as
> *neutral* (0.5) rather than guessing, and the parser records a note:
> `"BSS Load IE absent — AP does not advertise QBSS load"`. This is the
> project's "if an IE is unavailable, document why" rule in action.

## Channel-width derivation

Windows does not hand you the channel width directly, so we derive it from the
operation elements, most-specific first:

1. **VHT Operation** (EID 192): channel-width field `1 → 80 MHz`, `2/3 → 160 MHz`.
2. **HT Operation** (EID 61): if the STA-width bit is set and a secondary
   channel is present → 40 MHz, else 20 MHz.
3. Fallback: HT-capable with 40 MHz support advertised → 40 MHz, else 20 MHz.

(802.11ax/HE Operation width parsing is deliberately conservative; HE reuses the
VHT operation info for width on 5 GHz, which the VHT path already captures for
AX200-class APs. The presence of the HE Capabilities element still sets the PHY
to 802.11ax for scoring.)

## RSN / security

The RSN element (EID 48) tells us the network is WPA2/WPA3 and *which
authentication key-management (AKM) suites* it offers. We walk the element far
enough to read the AKM list and keep each suite's selector byte:

| AKM selector (last byte of `00-0F-AC-xx`) | Meaning |
|---:|---|
| 1 | 802.1X (enterprise) |
| 2 | PSK (personal) |
| 5/6 | 802.1X / PSK with SHA-256 |
| 8 | SAE (WPA3-Personal) |
| 11/12 | Suite-B / 802.1X SHA-384 |

Detecting 802.1X matters for enterprise networks: association still requires a
pre-existing Windows profile carrying the credentials (this tool never creates
them). Absence of RSN is noted as `"RSN IE absent — open network or WPA(1)…"`.

## Documented absences

Per the specification, when an expected IE is not present the parser does not
fail — it records *why* in `ParsedIEs.notes`:

- no IE data at all → `"no IE data returned by driver for this BSS"`
- no BSS Load → congestion scored neutrally, note recorded
- no RSN → open/pre-RSN network, note recorded
- no HT/VHT/HE → `"legacy-only PHY advertised"`, note recorded

These notes appear at DEBUG verbosity so an operator can always see what the AP
did and did not advertise.
