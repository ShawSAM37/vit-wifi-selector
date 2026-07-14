"""WLAN session, active scanning and candidate construction.

:class:`WlanSession` owns the ``WlanOpenHandle`` client handle and the selected
interface GUID for the lifetime of one run. It is a context manager, so the
handle is always released even on error. The session is injected into the
scanner, connector and verifier — none of them open their own handle.

:class:`Scanner` performs the *Scan* and *Enumerate/Collect* stages of the
pipeline: it triggers an active scan, waits for completion, pulls the BSS list
for the target SSID, parses the IEs, and returns fully populated
:class:`~wifi_selector.models.BssCandidate` objects.
"""

from __future__ import annotations

import threading
import time
from types import TracebackType

from .config import AppConfig
from .exceptions import AdapterNotFoundError, NetworkNotFoundError, ScanError
from .ie_parser import parse_information_elements
from .logger import get_logger
from .models import (
    AdapterInfo,
    AuthAlgorithm,
    BssCandidate,
    CipherAlgorithm,
    CurrentConnection,
    InterfaceState,
    PhyType,
)
from .utils import format_bssid, frequency_to_band, frequency_to_channel
from . import wlan_api

_log = get_logger()


class WlanSession:
    """Owns a WLAN client handle and the chosen interface for one run.

    Use as a context manager::

        with WlanSession(config) as session:
            ...

    Args:
        config: The application configuration (used to pin an interface GUID).
    """

    def __init__(self, config: AppConfig) -> None:
        self._config = config
        self._handle = None
        self.guid: wlan_api.GUID | None = None
        self.adapter: AdapterInfo | None = None

    # -- context management --------------------------------------------
    def __enter__(self) -> "WlanSession":
        self._handle = wlan_api.open_handle()
        _log.info("Opening WLAN handle...")
        self._select_interface()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        if self._handle is not None:
            wlan_api.close_handle(self._handle)
            self._handle = None
            _log.debug("WLAN handle closed")

    # -- interface selection -------------------------------------------
    def _select_interface(self) -> None:
        interfaces = wlan_api.enum_interfaces(self._handle)
        if not interfaces:
            raise AdapterNotFoundError("WlanEnumInterfaces", 0, "no wireless interfaces")

        chosen = None
        if self._config.interface_guid:
            want = self._config.interface_guid.strip("{}").lower()
            for guid, desc, state in interfaces:
                if guid.to_string().strip("{}").lower() == want:
                    chosen = (guid, desc, state)
                    break
            if chosen is None:
                raise AdapterNotFoundError(
                    "WlanEnumInterfaces", 0,
                    f"interface {self._config.interface_guid} not found",
                )
        else:
            chosen = interfaces[0]

        guid, desc, state = chosen
        self.guid = guid
        self.adapter = AdapterInfo(
            guid=guid.to_string(),
            description=desc,
            state=_safe_enum(InterfaceState, state, InterfaceState.NOT_READY),
        )
        _log.info("Using adapter: %s", desc)
        _log.debug("Interface GUID %s state=%s", self.adapter.guid, self.adapter.state.name)

    # -- current connection --------------------------------------------
    def current_connection(self) -> CurrentConnection | None:
        """Return the interface's current association, or ``None`` if idle."""
        raw = wlan_api.query_current_connection(self._handle, self.guid)
        if raw is None:
            return None
        return CurrentConnection(
            state=_safe_enum(InterfaceState, raw["state"], InterfaceState.NOT_READY),
            profile_name=raw["profile_name"],
            ssid=raw["ssid"],
            bssid=format_bssid(raw["bssid"]),
            phy_type=_safe_enum(PhyType, raw["phy_type"], PhyType.UNKNOWN),
            signal_quality=raw["signal_quality"],
            rx_rate_kbps=raw["rx_rate_kbps"],
            tx_rate_kbps=raw["tx_rate_kbps"],
            auth=_safe_enum(AuthAlgorithm, raw["auth"], AuthAlgorithm.OPEN),
            cipher=_safe_enum(CipherAlgorithm, raw["cipher"], CipherAlgorithm.NONE),
            security_enabled=raw["security_enabled"],
        )

    # -- accessors for connector/verifier ------------------------------
    @property
    def handle(self):  # noqa: ANN201 - opaque HANDLE
        """The raw WLAN client handle (for connector/verifier use)."""
        return self._handle


class Scanner:
    """Performs active scanning and builds scored-ready candidates.

    Args:
        session: An entered :class:`WlanSession`.
        config: Application configuration.
    """

    def __init__(self, session: WlanSession, config: AppConfig) -> None:
        self._session = session
        self._config = config

    # ------------------------------------------------------------------
    def scan(self, directed: bool = True) -> None:
        """Trigger an active scan and block until it completes (or settles).

        Windows delivers an ACM ``scan_complete`` notification when the scan
        finishes. We register for it, but because the exact numeric code has
        varied across SDK revisions we treat the notification as a best-effort
        signal and always fall back to a configurable settle time
        (:attr:`AppConfig.scan_settle_seconds`) bounded by
        :attr:`AppConfig.scan_timeout_seconds`.

        Args:
            directed: When ``True`` (default) send a directed probe for the
                configured target SSID. When ``False`` do a broadcast scan,
                which is what :meth:`list_visible_ssids` uses to discover every
                nearby network.
        """
        probe_ssid = self._config.target_ssid if directed else None
        done = threading.Event()

        def _on_notification(source: int, code: int) -> None:
            if source != wlan_api.WLAN_NOTIFICATION_SOURCE_ACM:
                return
            _log.debug("ACM notification code=%s", code)
            if code in (
                wlan_api.WLAN_NOTIFICATION_ACM_SCAN_COMPLETE,
                wlan_api.WLAN_NOTIFICATION_ACM_SCAN_FAIL,
            ):
                done.set()

        callback = wlan_api.register_notification(self._session.handle, _on_notification)
        _log.info("Scanning...")
        try:
            try:
                wlan_api.scan(self._session.handle, self._session.guid, probe_ssid)
            except Exception as exc:  # noqa: BLE001
                raise ScanError("WlanScan", getattr(exc, "code", 0), str(exc)) from exc

            # Wait for the notification, then always allow a short settle so the
            # BSS cache is fully populated before we read it.
            signalled = done.wait(timeout=self._config.scan_timeout_seconds)
            if signalled:
                _log.debug("scan_complete notification received")
            else:
                _log.debug("no scan_complete notification; using settle fallback")
            time.sleep(self._config.scan_settle_seconds)
        finally:
            wlan_api.unregister_notification(self._session.handle)
            del callback  # keep the trampoline alive until here

    # ------------------------------------------------------------------
    def collect_candidates(self) -> list[BssCandidate]:
        """Return every BSSID of the target SSID as a :class:`BssCandidate`.

        Raises:
            NetworkNotFoundError: If the target SSID has no visible BSSIDs.
        """
        # NOTE: we deliberately fetch the *entire* BSS list (pDot11Ssid = NULL)
        # and filter by SSID here in Python. Passing the SSID filter to
        # WlanGetNetworkBssList also requires the bSecurityEnabled flag to match
        # the network, and getting it wrong silently drops every secured BSS —
        # a well-known Native Wi-Fi footgun. Python-side filtering is immune.
        raw_entries = wlan_api.get_bss_list(self._session.handle, self._session.guid)
        candidates: list[BssCandidate] = []
        for entry in raw_entries:
            if entry["ssid"] != self._config.target_ssid:
                continue
            candidates.append(self._build_candidate(entry))

        if not candidates:
            raise NetworkNotFoundError(
                f"SSID {self._config.target_ssid!r} not visible after scan"
            )
        _log.info("Found %d BSSID(s) for SSID %r", len(candidates), self._config.target_ssid)
        return candidates

    # ------------------------------------------------------------------
    def list_visible_ssids(self) -> list[str]:
        """Return the sorted set of non-empty SSIDs currently visible.

        Used by the GUI to populate its SSID picker. Call :meth:`scan`
        (``directed=False``) first so the BSS cache is fresh.
        """
        raw = wlan_api.get_bss_list(self._session.handle, self._session.guid)
        names = {e["ssid"] for e in raw if e["ssid"]}
        return sorted(names, key=str.casefold)

    # ------------------------------------------------------------------
    def _build_candidate(self, entry: dict) -> BssCandidate:
        ies = parse_information_elements(entry["ies"])
        freq = entry["frequency_khz"]
        rates = tuple(sorted(set(entry["rates_mbps"]) | set(ies.supported_rates_mbps) | set(ies.extended_rates_mbps)))
        max_rate = max(rates) if rates else 0.0
        phy = _safe_enum(PhyType, entry["phy_type"], PhyType.UNKNOWN)
        # Capability Information bit 4 (0x10) = Privacy -> security enabled.
        security = bool(entry["capability_information"] & 0x0010) or ies.rsn_present
        return BssCandidate(
            ssid=entry["ssid"],
            bssid=format_bssid(entry["bssid"]),
            phy_type=phy,
            rssi_dbm=entry["rssi_dbm"],
            link_quality=entry["link_quality"],
            frequency_khz=freq,
            band=frequency_to_band(freq),
            channel=frequency_to_channel(freq),
            beacon_period_ms=entry["beacon_period_ms"],
            capability_information=entry["capability_information"],
            timestamp=entry["timestamp"],
            host_timestamp=entry["host_timestamp"],
            rates_mbps=rates,
            max_rate_mbps=max_rate,
            security_enabled=security,
            ies=ies,
        )


def _safe_enum(enum_cls, value, default):
    """Return ``enum_cls(value)`` or ``default`` if ``value`` is out of range."""
    try:
        return enum_cls(value)
    except ValueError:
        return default
