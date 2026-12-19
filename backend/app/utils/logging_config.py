"""Logging setup for the API process.

Without this, uvicorn only configures its own loggers and every ``logger.info`` of the app is dropped, so there is
nothing to read while a turn runs. ``LOG_LEVEL`` (default INFO) controls the app's own loggers; DEBUG additionally
logs retrieval queries (student-derived text), which INFO deliberately leaves out.
"""
from __future__ import annotations

import logging
import os

LOG_FORMAT = "%(asctime)s %(levelname)-7s %(name)s | %(message)s"


def setup_logging() -> None:
    level_name = os.getenv("LOG_LEVEL", "INFO").strip().upper()
    level = getattr(logging, level_name, None)
    if not isinstance(level, int):
        level = logging.INFO
    root = logging.getLogger()
    if not root.handlers:
        logging.basicConfig(level=logging.WARNING, format=LOG_FORMAT)  # third-party libraries stay quiet
    logging.getLogger("app").setLevel(level)
