"""Post-connection verification — the *Verify* stage.

After :class:`~wifi_selector.connector.Connector` returns, the interface may or
may not have associated with the BSSID we asked for. The verifier re-queries the
current connection and compares the *actual* BSSID against the *desired* one.

This is where the project keeps its promise of technical honesty: if the AX200
driver or WLAN AutoConfig associated with a different AP, we say so explicitly
rather than reporting a false success.
"""

from __future__ import annotations

import time
from dataclasses import dataclass

from .config import AppConfig
from .logger import get_logger
from .models import CurrentConnection
from .scanner import WlanSession
from .utils import normalize_bssid

_log = get_logger()


@dataclass(frozen=True, slots=True)
class VerificationResult:
    """Outcome of a verification attempt.

    Attributes:
        success: ``True`` iff the current BSSID equals the desired BSSID.
        desired_bssid: The BSSID we asked the driver to associate with.
        actual_bssid: The BSSID actually associated (``None`` if disconnected).
        connection: The full current-connection snapshot, if any.
        attempts: How many verification polls were performed.
    """

    success: bool
    desired_bssid: str
    actual_bssid: str | None
    connection: CurrentConnection | None
    attempts: int


class Verifier:
    """Confirms the association landed on the desired BSSID.

    Args:
        session: An entered :class:`WlanSession`.
        config: Application configuration (retry count / delay).
    """

    def __init__(self, session: WlanSession, config: AppConfig) -> None:
        self._session = session
        self._config = config

    def verify(self, desired_bssid: str) -> VerificationResult:
        """Poll the current connection until it matches ``desired_bssid``.

        Polls up to ``max_retries + 1`` times with ``retry_delay_seconds``
        between attempts, giving the supplicant time to finish the 4-way
        handshake / 802.1X exchange before we read the associated BSSID.
        """
        want = normalize_bssid(desired_bssid)
        attempts = 0
        last: CurrentConnection | None = None

        _log.info("Verifying association with %s...", want)
        for attempt in range(self._config.max_retries + 1):
            attempts = attempt + 1
            conn = self._session.current_connection()
            last = conn
            if conn is not None and conn.connected:
                actual = normalize_bssid(conn.bssid)
                if actual == want:
                    _log.info("Verification successful — connected to %s", actual)
                    return VerificationResult(True, want, actual, conn, attempts)
                _log.debug("attempt %d: connected to %s, want %s", attempts, actual, want)
            else:
                _log.debug("attempt %d: interface not connected yet", attempts)

            if attempt < self._config.max_retries:
                time.sleep(self._config.retry_delay_seconds)

        actual = normalize_bssid(last.bssid) if last and last.connected else None
        if actual and actual != want:
            _log.warning(
                "Windows/driver associated with %s instead of the requested %s",
                actual, want,
            )
        return VerificationResult(False, want, actual, last, attempts)
