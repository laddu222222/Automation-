"""Logging: rotating application log + structured audit trail."""
from __future__ import annotations

import json
import logging
import logging.handlers
import time
from pathlib import Path

from .config import settings

_AUDIT_EVENTS: list[str] = []


def setup_logging() -> logging.Logger:
    settings.ensure_dirs()
    logger = logging.getLogger("psycholic")
    if logger.handlers:
        return logger
    logger.setLevel(getattr(logging, settings.log_level.upper(), logging.INFO))
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s [%(name)s] %(message)s")

    fh = logging.handlers.RotatingFileHandler(
        settings.logs_dir / "app.log", maxBytes=5 * 1024 * 1024, backupCount=5)
    fh.setFormatter(fmt)
    logger.addHandler(fh)

    sh = logging.StreamHandler()
    sh.setFormatter(fmt)
    logger.addHandler(sh)
    return logger


log = setup_logging()


def audit(event: str, **ctx) -> None:
    """Append-only audit record (persisted for operator review)."""
    record = {"ts": time.time(), "event": event, **ctx}
    try:
        with open(settings.logs_dir / "audit.log", "a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
    except Exception:
        log.warning("audit write failed: %s", event)
