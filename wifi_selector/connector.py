"""Association logic — the *Connect* stage.

The connector asks Windows to associate with the target SSID while restricting
the candidate BSSID set via ``WLAN_CONNECTION_PARAMETERS.pDesiredBssidList``
(see :func:`wifi_selector.wlan_api.connect`). This is the strongest *documented*
lever a user-mode application has over BSSID selection.

Important honesty note (expanded in ``docs/windows_limitations.md``):

* ``WlanConnect`` connects to an **SSID via a profile**. A matching profile must
  already exist — for an enterprise network that means the 802.1X credentials
  are stored in a Windows profile the user previously created. This tool does
  not (and for security must not) fabricate enterprise credentials.
* ``pDesiredBssidList`` *restricts* the BSSIDs the driver may pick, but the
  Intel AX200 driver and WLAN AutoConfig retain final say and may still roam.
  The verifier therefore checks the outcome rather than assuming success.
"""

from __future__ import annotations

import threading

from .config import AppConfig
from .exceptions import ConnectionError as WifiConnectionError
from .logger import get_logger
from .models import BssCandidate
from .scanner import WlanSession
from .utils import parse_bssid
from . import wlan_api

_log = get_logger()


class Connector:
    """Drives ``WlanConnect`` toward a chosen BSSID.

    Args:
        session: An entered :class:`~wifi_selector.scanner.WlanSession`.
        config: Application configuration (profile name, timeouts, dry-run).
    """

    def __init__(self, session: WlanSession, config: AppConfig) -> None:
        self._session = session
        self._config = config

    # ------------------------------------------------------------------
    def connect(self, candidate: BssCandidate, profile_name: str | None = None) -> bool:
        """Attempt to associate with ``candidate``'s BSSID.

        Args:
            candidate: The winning BSS to connect to.
            profile_name: WLAN profile to use. Defaults to the target SSID,
                which is the conventional profile name Windows assigns.

        Returns:
            ``True`` if the association *completed* (an ACM connection-complete
            notification arrived or the settle timeout elapsed without failure);
            ``False`` if a connection-failed notification was observed.

        Raises:
            WifiConnectionError: If ``WlanConnect`` itself returns an error.
        """
        profile = profile_name or self._config.target_ssid

        if self._config.dry_run:
            _log.warning("[dry-run] would WlanConnect to %s via profile %r",
                         candidate.bssid, profile)
            return True

        desired = [parse_bssid(candidate.bssid)]
        completed = threading.Event()
        failed = threading.Event()

        def _on_notification(source: int, code: int) -> None:
            if source != wlan_api.WLAN_NOTIFICATION_SOURCE_ACM:
                return
            if code == wlan_api.WLAN_NOTIFICATION_ACM_CONNECTION_COMPLETE:
                completed.set()
            elif code == wlan_api.WLAN_NOTIFICATION_ACM_CONNECTION_ATTEMPT_FAIL:
                failed.set()

        callback = wlan_api.register_notification(self._session.handle, _on_notification)
        _log.info("Attempting connection to %s (profile %r)...", candidate.bssid, profile)
        try:
            try:
                wlan_api.connect(
                    self._session.handle,
                    self._session.guid,
                    profile,
                    self._config.target_ssid,
                    desired_bssids=desired,
                )
            except Exception as exc:  # noqa: BLE001
                raise WifiConnectionError(
                    f"WlanConnect to {candidate.bssid} failed: {exc}"
                ) from exc

            # Wait for either outcome up to the connect timeout.
            deadline = self._config.connect_timeout_seconds
            waited = 0.0
            step = 0.25
            while waited < deadline:
                if failed.is_set():
                    _log.warning("Driver reported connection attempt failure")
                    return False
                if completed.is_set():
                    _log.info("Association completed")
                    return True
                completed.wait(timeout=step)
                waited += step
            _log.debug("connect timeout elapsed without explicit notification")
            return not failed.is_set()
        finally:
            wlan_api.unregister_notification(self._session.handle)
            del callback
