"""Logging configuration for the entry points (command line and API process)."""

from __future__ import annotations

import logging

from alpheus import config


def configure_logging(level_name: str) -> None:
    """Configure the root logger once for the current process.

    Only entry points call this function; library modules just create module loggers.

    :param level_name: Name of the log level, one of ``config.LOG_LEVELS``.
    """
    logging.basicConfig(level=level_name, format=config.LOG_FORMAT)
    for logger_name in config.QUIET_LOGGERS:
        logging.getLogger(logger_name).setLevel(logging.WARNING)
