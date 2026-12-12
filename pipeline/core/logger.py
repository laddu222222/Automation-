from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timezone
from pathlib import Path

_SECRET_PATTERNS = (
    re.compile(r"(ghp_|gho_|ghu_|ghs_|github_pat_)[A-Za-z0-9_]+"),
    re.compile(r"AIza[0-9A-Za-z\-_]{20,}"),
    re.compile(r"(Bearer\s+)[A-Za-z0-9\-._~+/]+=*", re.IGNORECASE),
    re.compile(r"(refresh_token[\"']?\s*[:=]\s*[\"']?)[^\"'\s,}]+", re.IGNORECASE),
)


def redact_secrets(message: str) -> str:
    sanitized = message
    for pattern in _SECRET_PATTERNS:
        sanitized = pattern.sub("[REDACTED]", sanitized)
    return sanitized


class PipelineLogger:
    """Writes human-readable console output and structured JSONL logs with secret redaction."""

    def __init__(self, log_file: Path | None = None, name: str = "pipeline") -> None:
        self._logger = logging.getLogger(name)
        if not self._logger.handlers:
            handler = logging.StreamHandler()
            handler.setFormatter(logging.Formatter("[%(levelname)s] %(message)s"))
            self._logger.addHandler(handler)
            self._logger.setLevel(logging.INFO)
        self._log_file = log_file
        if self._log_file is not None:
            self._log_file.parent.mkdir(parents=True, exist_ok=True)

    def log(self, level: str, stage: str, message: str, **fields: object) -> None:
        safe_message = redact_secrets(message)
        entry = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "level": level.upper(),
            "stage": stage,
            "message": safe_message,
            **{k: redact_secrets(str(v)) if isinstance(v, str) else v for k, v in fields.items()},
        }
        if self._log_file is not None:
            with self._log_file.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry) + "\n")
        numeric_level = getattr(logging, level.upper(), logging.INFO)
        self._logger.log(numeric_level, f"{stage}: {safe_message}")
