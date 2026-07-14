"""Command-line entry point and pipeline orchestration.

``main`` wires the components together and runs the single-shot lifecycle:

    Scan -> Collect metrics -> Parse IEs -> Normalize -> Filter -> Score
         -> Rank -> Decide -> Connect -> Verify -> Exit

It owns no WLAN logic itself; it only constructs the configuration, opens a
:class:`~wifi_selector.scanner.WlanSession`, and delegates. Exit codes let this
be scripted:

===========  ==============================================================
Exit code    Meaning
===========  ==============================================================
0            Connected to (or already on) the best BSSID
2            Configuration error
3            No WLAN adapter available
4            Target SSID / BSSIDs not found
5            No candidate survived filtering
6            Association failed
7            Connected, but to a different BSSID than desired (driver override)
===========  ==============================================================
"""

from __future__ import annotations

import argparse
import sys

from .config import AppConfig
from .connector import Connector
from .exceptions import (
    AdapterNotFoundError,
    ConfigurationError,
    ConnectionError as WifiConnectionError,
    NetworkNotFoundError,
    NoCandidateError,
    VerificationError,
    WifiSelectorError,
    WlanApiError,
)
from .logger import configure_logging
from .models import RankedCandidate
from .scanner import Scanner, WlanSession
from .scoring import CandidateFilter, Scorer
from .utils import normalize_bssid
from .verifier import Verifier

EXIT_OK = 0
EXIT_CONFIG = 2
EXIT_NO_ADAPTER = 3
EXIT_NOT_FOUND = 4
EXIT_NO_CANDIDATE = 5
EXIT_CONNECT_FAIL = 6
EXIT_WRONG_BSSID = 7


def build_arg_parser() -> argparse.ArgumentParser:
    """Construct the CLI parser. Flags override config-file / default values."""
    p = argparse.ArgumentParser(
        prog="wifi-selector",
        description="Connect Windows to the best BSSID of a target SSID.",
    )
    p.add_argument("ssid", nargs="?", help="Target SSID (overrides config file)")
    p.add_argument("-c", "--config", help="Path to a TOML configuration file")
    p.add_argument("--interface-guid", help="Pin a specific adapter by GUID")
    p.add_argument("--min-rssi", type=int, dest="min_rssi_dbm",
                   help="Hard filter: minimum RSSI in dBm")
    p.add_argument("--max-retries", type=int, help="Verification retry count")
    p.add_argument("--retry-delay", type=float, dest="retry_delay_seconds",
                   help="Delay between verification polls (seconds)")
    p.add_argument("--reconnect-if-best", action="store_true", default=None,
                   help="Reconnect even if already on the best BSSID")
    p.add_argument("--log-level", help="DEBUG / INFO / WARNING / ERROR")
    p.add_argument("--json", action="store_true", default=None, dest="log_json",
                   help="Emit JSON log lines")
    p.add_argument("--dry-run", action="store_true", default=None,
                   help="Scan, score and rank but never call WlanConnect")
    return p


def load_config(args: argparse.Namespace) -> AppConfig:
    """Build an :class:`AppConfig` from file + CLI overrides."""
    if args.config:
        base = AppConfig.from_file(args.config)
    elif args.ssid:
        base = AppConfig(target_ssid=args.ssid)
    else:
        raise ConfigurationError("provide an SSID argument or --config file")

    return base.with_overrides(
        target_ssid=args.ssid,
        interface_guid=args.interface_guid,
        min_rssi_dbm=args.min_rssi_dbm,
        max_retries=args.max_retries,
        retry_delay_seconds=args.retry_delay_seconds,
        reconnect_if_best=args.reconnect_if_best,
        log_level=args.log_level,
        log_json=args.log_json,
        dry_run=args.dry_run,
    )


def _report_ranking(log, ranked: list[RankedCandidate]) -> None:
    """Log the ranked table with per-component scores."""
    for i, r in enumerate(ranked, start=1):
        c = r.candidate
        load = c.ies.bss_load
        clients = load.station_count if load else "n/a"
        util = f"{load.channel_utilization_pct:.0f}%" if load else "n/a"
        log.info(
            "  #%d %s  score=%.1f  RSSI=%ddBm  %s  ch%s/%s  clients=%s  util=%s  PHY=%s",
            i, c.bssid, r.score.total, c.rssi_dbm, c.band, c.channel,
            f"{c.channel_width_mhz}MHz" if c.channel_width_mhz else "?",
            clients, util, c.phy_type.label,
        )
        if r.score.penalties:
            log.debug("     penalties: %s", "; ".join(r.score.penalties))


def run(config: AppConfig) -> int:
    """Execute the full pipeline and return a process exit code."""
    log = configure_logging(config.log_level, json_output=config.log_json)

    with WlanSession(config) as session:
        # -- current connection snapshot -------------------------------
        current = session.current_connection()
        if current and current.connected:
            log.info("Current AP: SSID=%r BSSID=%s RSSI-quality=%d%% PHY=%s",
                     current.ssid, current.bssid, current.signal_quality,
                     current.phy_type.label)
        else:
            log.info("Currently disconnected")

        # -- scan + collect --------------------------------------------
        scanner = Scanner(session, config)
        scanner.scan()
        candidates = scanner.collect_candidates()
        log.info("Parsing Information Elements for %d BSSID(s)...", len(candidates))

        # -- filter + score + rank -------------------------------------
        survivors = CandidateFilter(config).apply(candidates)
        if not survivors:
            raise NoCandidateError("no BSSID survived the configured hard filters")

        ranked = Scorer(config).rank(survivors)
        log.info("Ranking:")
        _report_ranking(log, ranked)

        best = ranked[0]
        log.info("Selected %s (score %.1f)", best.candidate.bssid, best.score.total)

        # -- decision logic --------------------------------------------
        if current and current.connected:
            if (
                normalize_bssid(current.bssid) == best.candidate.bssid
                and not config.reconnect_if_best
            ):
                log.info("Already connected to the best BSSID; nothing to do.")
                return EXIT_OK

        # -- connect ---------------------------------------------------
        connector = Connector(session, config)
        associated = connector.connect(best.candidate)
        if not associated:
            raise WifiConnectionError("driver reported the association attempt failed")

        if config.dry_run:
            log.info("[dry-run] complete; skipping verification.")
            return EXIT_OK

        # -- verify ----------------------------------------------------
        result = Verifier(session, config).verify(best.candidate.bssid)
        if result.success:
            log.info("Done. Connected to best BSSID %s.", result.actual_bssid)
            return EXIT_OK

        log.warning(
            "Windows associated with %s instead of the desired %s. "
            "This is a documented limitation: WLAN AutoConfig / the Intel AX200 "
            "driver retain final say over BSSID selection.",
            result.actual_bssid, result.desired_bssid,
        )
        return EXIT_WRONG_BSSID


def main(argv: list[str] | None = None) -> int:
    """CLI entry point. Returns a process exit code (does not call sys.exit)."""
    args = build_arg_parser().parse_args(argv)
    # Configure logging early with best-effort defaults for pre-config errors.
    log = configure_logging(args.log_level or "INFO", json_output=bool(args.log_json))
    try:
        config = load_config(args)
    except ConfigurationError as exc:
        log.error("Configuration error: %s", exc)
        return EXIT_CONFIG

    try:
        return run(config)
    except ConfigurationError as exc:
        log.error("Configuration error: %s", exc)
        return EXIT_CONFIG
    except AdapterNotFoundError as exc:
        log.error("No usable WLAN adapter: %s", exc)
        return EXIT_NO_ADAPTER
    except NetworkNotFoundError as exc:
        log.error("Network not found: %s", exc)
        return EXIT_NOT_FOUND
    except NoCandidateError as exc:
        log.error("No candidate: %s", exc)
        return EXIT_NO_CANDIDATE
    except WifiConnectionError as exc:
        log.error("Connection failed: %s", exc)
        return EXIT_CONNECT_FAIL
    except VerificationError as exc:
        log.error("Verification failed: %s", exc)
        return EXIT_WRONG_BSSID
    except WlanApiError as exc:
        log.error("WLAN API error: %s", exc)
        return EXIT_CONNECT_FAIL
    except WifiSelectorError as exc:
        log.error("Error: %s", exc)
        return EXIT_CONNECT_FAIL


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
