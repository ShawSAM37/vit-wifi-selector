# Architecture

This document covers the eight design topics the project is built around:
project overview, dependencies, the execution-flow diagram, the module
interaction diagram, and the configuration design. The WLAN API, Information
Elements, and Windows limitations each have their own document.

## 1. Overview

`wifi_selector` is a **single-shot command-line application**. One invocation
runs a linear pipeline and exits. There is no state persisted between runs, no
service, and no timer. This is a deliberate constraint from the specification:
the tool is a *selector*, not a monitor.

The design separates three concerns strictly:

1. **The ctypes layer** (`wlan_api.py`) — the only module that knows about
   Windows structures and function pointers. It converts C ⇄ Python and raises
   typed exceptions. Nothing above it holds a pointer.
2. **The domain layer** (`models.py`, `ie_parser.py`, `scoring.py`) — pure
   Python working on immutable dataclasses. Fully unit-testable with no adapter.
3. **The orchestration layer** (`scanner.py`, `connector.py`, `verifier.py`,
   `main.py`) — drives the lifecycle and wires everything together using
   dependency injection (each component receives its `WlanSession` and
   `AppConfig`; none reach for globals).

## 2. Dependencies

**Runtime: none beyond the standard library and Windows itself.**

| Dependency | Role |
|---|---|
| `ctypes` (stdlib) | Bind and call `wlanapi.dll` |
| `tomllib` (stdlib, 3.11+) | Parse the TOML config file |
| `dataclasses`, `enum` (stdlib) | The domain models |
| `logging`, `argparse` (stdlib) | Output and CLI |
| `wlanapi.dll` (Windows) | The Native Wi-Fi API |

Zero third-party runtime packages keeps the tool auditable (it is doing
low-level, security-adjacent work), portable to any stock Python 3.12+, and
usable in locked-down/offline environments. The only *dev* dependency is
`pytest`, used for the hardware-independent unit tests.

## 3. Execution flow

```
             ┌─────────────────────────── main.run(config) ───────────────────────────┐
             │                                                                          │
  argv ──► parse ──► load_config ──► WlanSession.__enter__ (WlanOpenHandle,             │
             │                        WlanEnumInterfaces, pick interface)               │
             │                                   │                                      │
             │              current_connection() (WlanQueryInterface)                   │
             │                                   │                                      │
             │                          Scanner.scan()                                  │
             │             (WlanRegisterNotification + WlanScan, wait/settle)           │
             │                                   │                                      │
             │                    Scanner.collect_candidates()                          │
             │            (WlanGetNetworkBssList → parse IEs → BssCandidate[])          │
             │                                   │                                      │
             │                   CandidateFilter.apply()  (hard filters)                │
             │                                   │                                      │
             │                        Scorer.rank()  (0–100 scores)                     │
             │                                   │                                      │
             │        ┌── already on #1 and not --reconnect-if-best? ──► exit 0 ──┐     │
             │        │                          │ no                              │     │
             │   Connector.connect(best)  (WlanConnect + pDesiredBssidList)        │     │
             │                                   │                                 │     │
             │                 Verifier.verify(desired_bssid)                      │     │
             │        (poll WlanQueryInterface, compare actual vs desired)         │     │
             │                                   │                                 │     │
             │        success ──► exit 0        mismatch ──► warn + exit 7         │     │
             │                                                                     │     │
             └──────────── WlanSession.__exit__ (WlanCloseHandle) ◄────────────────┘     │
             └──────────────────────────────────────────────────────────────────────────┘
```

Every WLAN service allocation (interface list, BSS list, connection attributes)
is copied into Python objects and freed with `WlanFreeMemory` **before** the
wrapping function returns, so no caller ever holds a dangling pointer.

## 4. Module interaction

```
                         ┌──────────┐
                         │  main    │  orchestration + CLI + exit codes
                         └────┬─────┘
          ┌─────────────┬─────┼──────────┬──────────────┐
          ▼             ▼     ▼          ▼              ▼
     ┌─────────┐  ┌─────────┐ │   ┌───────────┐  ┌──────────┐
     │ Scanner │  │Connector│ │   │ Verifier  │  │  Scorer  │
     └────┬────┘  └────┬────┘ │   └─────┬─────┘  │  Filter  │
          │            │      │         │        └────┬─────┘
          │  WlanSession (shared handle + interface GUID)
          └────────────┴──────┴─────────┘             │
                         │                             │
                    ┌────▼─────┐                 ┌─────▼─────┐
                    │ wlan_api │◄── ie_parser    │  scoring  │
                    │ (ctypes) │                 └───────────┘
                    └────┬─────┘
                         ▼
                    wlanapi.dll

  Cross-cutting (imported nearly everywhere, no cycles):
    config (AppConfig)   models (dataclasses/enums)   utils   logger   exceptions
```

Dependency direction is strictly downward: orchestration → domain → ctypes.
`wlan_api` imports only `exceptions`. `models`/`utils`/`config`/`logger`/
`exceptions` form the acyclic foundation everything else builds on. There are no
circular imports (verified by `python -m compileall`).

## 5. Configuration design

`AppConfig` (in `config.py`) is a **frozen, slotted dataclass** — immutable once
built, so no component can mutate shared configuration mid-run (no global
mutable state). It is constructed once in `main` and injected everywhere.

Precedence, lowest to highest:

```
dataclass defaults  <  TOML file (--config)  <  CLI flags
```

- **Defaults** live as documented field values in `config.py` — the single
  source of truth. There are no magic numbers anywhere else.
- **File** loading (`AppConfig.from_file`) rejects unknown keys so typos fail
  loudly instead of being silently ignored, and coerces friendly values (PHY
  names like `"802.11ax"`, hyphen-or-colon BSSIDs) into typed fields.
- **CLI** overrides via `with_overrides()`, which ignores `None` so unset flags
  never clobber file/default values.

Validation happens in `__post_init__`: a missing SSID, an inverted RSSI
floor/ceiling, an out-of-range penalty, or a negative retry count all raise
`ConfigurationError` before any WLAN call is made.

## 6. Error handling

Every failure maps to a specific exception (`exceptions.py`) and `main` turns
each into a distinct exit code (see the README table). The guiding principle is
**honesty**: the tool never reports success it did not achieve. The clearest
example is exit code 7 — connected, but to a BSSID other than the one requested
— which is surfaced as a warning explaining the Windows/driver override rather
than being hidden.
