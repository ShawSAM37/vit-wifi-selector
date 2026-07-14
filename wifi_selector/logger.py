"""Structured logging setup.

The application emits a linear, human-readable narrative by default (matching
the example in the specification) and optional JSON lines for machine
consumption. Verbosity is fully configurable via :class:`~wifi_selector.config.AppConfig`.

We deliberately avoid ``logging.basicConfig`` global side effects beyond the
single named logger tree ``wifi_selector`` so importing this package never
hijacks the root logger of a host application.
"""

from __future__ import annotations

import json
import logging
import sys
from typing import Any

LOGGER_NAME = "wifi_selector"


class _JsonFormatter(logging.Formatter):
    """Render each record as a single JSON object (one line)."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        # Attach any structured extras the caller passed via ``extra={...}``.
        for key, value in record.__dict__.items():
            if key.startswith("ctx_"):
                payload[key[4:]] = value
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False)


class _PlainFormatter(logging.Formatter):
    """A compact, aligned text format: ``LEVEL  message``."""

    def format(self, record: logging.LogRecord) -> str:
        return f"{record.levelname:<7} {record.getMessage()}"


def configure_logging(level: str = "INFO", *, json_output: bool = False) -> logging.Logger:
    """Configure and return the package logger.

    Idempotent: repeated calls replace the handler rather than stacking, so a
    process that constructs the app twice does not double-print.

    Args:
        level: Logging level name (e.g. ``"DEBUG"``).
        json_output: When ``True`` emit JSON lines instead of plain text.

    Returns:
        The configured ``wifi_selector`` logger.
    """
    logger = logging.getLogger(LOGGER_NAME)
    numeric = getattr(logging, level.upper(), logging.INFO)
    logger.setLevel(numeric)

    handler = logging.StreamHandler(stream=sys.stderr)
    handler.setFormatter(_JsonFormatter() if json_output else _PlainFormatter())

    logger.handlers.clear()
    logger.addHandler(handler)
    logger.propagate = False
    return logger


def get_logger() -> logging.Logger:
    """Return the shared package logger (configuring a default if needed)."""
    logger = logging.getLogger(LOGGER_NAME)
    if not logger.handlers:
        return configure_logging()
    return logger
