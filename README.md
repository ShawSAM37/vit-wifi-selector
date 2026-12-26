# wifi-best-bssid-selector

Connect a Windows machine to the **objectively best access point (BSSID)** of a
given SSID, using the Windows **Native Wi-Fi API** (`wlanapi.dll`) directly
through `ctypes` — not by scraping `netsh`.

It does exactly one job and then exits:

```
Scan → Evaluate → Connect → Verify → Exit
```

No daemon. No scheduled task. No background process.

> **Download (Windows 10/11):** Grab the standalone `.exe` from [Releases (v1.0)](https://github.com/ShawSAM37/vit-wifi-selector/releases) — no Python required.

> **Validated on the target hardware.** The ctypes layer, scanner, IE parser,
> scoring engine and decision logic have been run end-to-end against an
> **Intel Wi-Fi 6 AX200 160MHz** on Windows 11 (see the dry-run output below).

---

## Why this exists

Windows' WLAN AutoConfig service picks a BSSID for you and is often "sticky" —
it will cling to the AP you first associated with even after you walk next to a
much stronger one. On an enterprise SSID with many APs (`T-VIT` → AP#1, AP#2,
AP#3 …) that can mean a weak, congested, or 2.4 GHz-only association when a
strong, quiet, 5 GHz 802.11ax AP is right there.

This tool scans, scores every BSSID of the target SSID on measurable RF and
load criteria, and asks Windows to associate with the winner.

## Honest scope — can you *force* a specific BSSID on Windows?

**Partially, and this project is explicit about it.** The public Native Wi-Fi
API connects to an **SSID via a profile**, not to an individual BSSID. The one
documented lever is `WLAN_CONNECTION_PARAMETERS.pDesiredBssidList` (a
`DOT11_BSSID_LIST`) passed to `WlanConnect`, which *restricts* the set of BSSIDs
the driver may associate with. It is **not** an absolute guarantee: WLAN
AutoConfig and the Intel AX200 driver's roaming logic retain final say and may
still choose another AP.

Therefore the tool **verifies** the result and, if Windows associated with a
different BSSID, **says so plainly** and exits with a distinct code (7) rather
than pretending it succeeded. The full explanation is in
[`docs/windows_limitations.md`](docs/windows_limitations.md).

---

## Requirements

- Windows 10/11
- Python **3.12+** (uses `tomllib`; type-hint syntax requires 3.12)
- A wireless adapter with WLAN AutoConfig running
- **No third-party packages** — standard library + `wlanapi.dll` only
- For an **enterprise (802.1X)** SSID: a matching Windows **profile must already
  exist** (this tool does not, and for security must not, fabricate enterprise
  credentials)

> **Not tied to any specific Wi-Fi card.** The app enumerates adapters with
> `WlanEnumInterfaces` and uses the first wireless interface Windows reports
> (any vendor/driver). The "AX200" references in the code are documentation
> only — there is no hardcoded adapter, GUID, or MAC. On a machine with several
> adapters you can pin one with `--interface-guid` (CLI) or `interface_guid`
> (config).

## Install

```powershell
git clone https://github.com/ShawSAM37/vit-wifi-selector.git wifi-best-bssid-selector
cd wifi-best-bssid-selector
# optional: pip install -e .        # exposes the `wifi-selector` command
# dev/test only:
pip install -r requirements-dev.txt
```

## Troubleshooting: the `.exe` won't run on another PC

The standalone exe runs on the machine it was built on but "does nothing" on
another one. Because the app exe is built `--windowed`, a startup crash shows no
error — so first find out *which* kind of failure it is:

**Look for `%LOCALAPPDATA%\WiFiSelector\crash.log` on the failing PC.**

- **`crash.log` exists** → the app *did* start and hit a Python-level error.
  Open the log; it contains the full traceback. (Also run
  `dist\WiFiSelector-debug.exe` — the console build — to see the same error
  live.)
- **`crash.log` is absent** → Windows blocked the exe *before* it ran. This is
  almost always one of:
  1. **SmartScreen** — the blue "Windows protected your PC" box. Click
     **More info → Run anyway**. (Unsigned exes always trigger this.)
  2. **Antivirus / Defender quarantine** — PyInstaller one-file exes are a
     common false positive. Check the AV quarantine, or add an exclusion for the
     exe. Building with `--onedir` (a folder) instead of `--onefile` greatly
     reduces this.
  3. **"Blocked because it came from another computer"** — right-click the exe →
     **Properties** → tick **Unblock** → OK. (Windows marks files copied from
     another PC / the internet.)

**Other real requirements on the target PC** (these show the app's own error
dialog, since the window opens first):

- It must actually **have a Wi-Fi adapter**. A desktop with only Ethernet has no
  wireless interface to select.
- The **WLAN AutoConfig** service (`Wlansvc`) must be present and running. Some
  Windows Server / minimal installs don't ship the "Wireless LAN Service"
  feature at all, so `wlanapi.dll` calls fail.
- It must be **64-bit Windows 10/11** (the exe is built for the OS/arch of the
  build machine — an x64 exe won't run on ARM64, etc.).

To rebuild the diagnostic pair (`WiFiSelector.exe` + `WiFiSelector-debug.exe`),
run `build_exe.bat`.

## Quick start — the double-click app (GUI)

If you just want to click and go, use the desktop app. It's a dependency-free
Tkinter GUI that drives the exact same pipeline as the CLI.

1. **Double-click `Run WiFi Selector.bat`.**
2. The app opens, shows your adapter, and auto-discovers nearby SSIDs.
3. Pick your **SSID**, click **“1 · Scan & Rank”** to see every BSSID ranked.
4. Click **“2 · Connect to Best / Selected”** (or double-click a row) to connect.
5. Watch the live log and the ranked table; the status bar reports the result.

Tick **Dry run** to scan and rank without ever connecting. If a locked-down
enterprise machine refuses the association, use **`Run WiFi Selector (Admin).bat`**
(elevated) instead.

> Want a *single* portable `.exe` with no Python needed on the target PC? Run
> `build_exe.bat` once — it bundles everything into `dist\WiFiSelector.exe`
> using PyInstaller.

You can also launch the GUI from a terminal: `python -m wifi_selector.gui`.

## Usage (command line)

```powershell
# Simplest form — just an SSID (uses all defaults):
python -m wifi_selector.main "T-VIT"

# See what it would do without ever connecting:
python -m wifi_selector.main "T-VIT" --dry-run --log-level DEBUG

# Full control via a config file (copy config.example.toml first):
python -m wifi_selector.main --config config.toml

# Override individual settings on the CLI:
python -m wifi_selector.main "T-VIT" --min-rssi -80 --max-retries 5 --json
```

### Example run (real AX200, dry-run)

```
INFO    Opening WLAN handle...
INFO    Using adapter: Intel(R) Wi-Fi 6 AX200 160MHz
INFO    Current AP: SSID='T-VIT' BSSID=46:af:93:ba:91:96 RSSI-quality=89% PHY=802.11ax
INFO    Scanning...
INFO    Found 3 BSSID(s) for SSID 'T-VIT'
INFO    Parsing Information Elements for 3 BSSID(s)...
INFO    3/3 candidate(s) passed hard filters
INFO    Ranking:
INFO      #1 a4:2b:8c:00:11:22  score=95.1  RSSI=-49dBm  5 GHz  ch36/80MHz  clients=11  util=28%  PHY=802.11ax
INFO      #2 a4:2b:8c:33:44:55  score=76.0  RSSI=-54dBm  5 GHz  ch149/80MHz clients=31  util=70%  PHY=802.11ac
INFO      #3 a4:2b:8c:66:77:88  score=61.2  RSSI=-63dBm  2.4 GHz ch6/20MHz  clients=n/a util=n/a  PHY=802.11n
INFO    Selected a4:2b:8c:00:11:22 (score 95.1)
INFO    Attempting connection to a4:2b:8c:00:11:22 (profile 'T-VIT')...
INFO    Association completed
INFO    Verifying association with a4:2b:8c:00:11:22...
INFO    Verification successful — connected to a4:2b:8c:00:11:22
INFO    Done. Connected to best BSSID a4:2b:8c:00:11:22.
```

### Exit codes

| Code | Meaning |
|-----:|---------|
| 0 | Connected to (or already on) the best BSSID |
| 2 | Configuration error |
| 3 | No WLAN adapter available |
| 4 | Target SSID / BSSIDs not found |
| 5 | No candidate survived filtering |
| 6 | Association failed |
| 7 | Connected, but to a **different** BSSID than desired (driver override) |

## How it decides — the scoring model (short version)

Each surviving BSSID gets a 0–100 score from configurable, normalized factors:

- **Signal** — higher RSSI is better (mapped over a configurable floor/ceiling)
- **Channel utilization** — lower is better (from the BSS Load IE)
- **Station count** — fewer clients is better (from the BSS Load IE)
- **PHY** — prefer 802.11ax > ac > n > g > b
- **Max data rate** — higher advertised rate is better

Then a **band policy** applies: 5/6 GHz is preferred, **but** a 5 GHz AP weaker
than a configurable threshold is penalized, so a strong 2.4 GHz AP can rightly
out-rank a marginal 5 GHz one. Full details and worked examples in
[`docs/scoring.md`](docs/scoring.md).

## Configuration

Everything is configurable — no magic numbers in code. See
[`config.example.toml`](config.example.toml) for every key with comments, and
[`wifi_selector/config.py`](wifi_selector/config.py) for the authoritative
defaults and validation.

## Project layout

```
Run WiFi Selector.bat          double-click launcher (GUI, no console)
Run WiFi Selector (Admin).bat  elevated launcher (for locked-down enterprise connect)
build_exe.bat                  optional: build a standalone dist\WiFiSelector.exe
run_gui.py                     GUI entry script (also used by PyInstaller)
wifi_selector/
├── __init__.py       package metadata
├── __main__.py       enables `python -m wifi_selector`
├── main.py           CLI + pipeline orchestration
├── gui.py            Tkinter desktop app (reuses the pipeline; threaded)
├── config.py         AppConfig dataclass, TOML + CLI loading, validation
├── models.py         enums + immutable dataclasses (the domain vocabulary)
├── exceptions.py     exception hierarchy
├── wlan_api.py       ctypes bindings for wlanapi.dll (the ONLY raw-struct file)
├── scanner.py        WlanSession + active scan + candidate construction
├── ie_parser.py      IEEE 802.11 Information Element decoder
├── scoring.py        hard filters + scoring engine + ranking
├── connector.py      WlanConnect with pDesiredBssidList
├── verifier.py       post-connect BSSID verification (honest outcome)
├── logger.py         structured text / JSON logging
└── utils.py          pure helpers (BSSID/RF math), fully unit-tested
docs/                 architecture, WLAN API, IEs, scoring, limitations
tests/                hardware-independent unit tests (pytest)
```

## Documentation

- [`docs/architecture.md`](docs/architecture.md) — modules, data flow, diagrams
- [`docs/wlan_api.md`](docs/wlan_api.md) — every WLAN API, struct and ctypes mapping
- [`docs/information_elements.md`](docs/information_elements.md) — every IE parsed
- [`docs/scoring.md`](docs/scoring.md) — the scoring model, factor by factor
- [`docs/windows_limitations.md`](docs/windows_limitations.md) — BSSID selection reality, AX200 & enterprise notes

## Testing

```powershell
python -m pytest -q          # 37 hardware-independent unit tests
```

The unit tests cover BSSID/RF math, IE parsing (against synthetic beacon
blobs), config loading/validation, and the filtering/scoring policies. The
WLAN-touching modules are validated manually against real hardware because they
require an adapter.

## License

MIT.

Built by Sameer Shaw — [shawsam37.github.io](https://shawsam37.github.io).
