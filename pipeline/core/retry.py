from __future__ import annotations

import time
from enum import Enum
from typing import Callable, TypeVar

T = TypeVar("T")


class FailureCategory(str, Enum):
    TRANSIENT_RATE_LIMIT = "transient_rate_limit"
    TRANSIENT_NETWORK = "transient_network"
    TRANSIENT_PROVIDER = "transient_provider"
    PERMANENT_CONFIG = "permanent_config"
    PERMANENT_QUOTA = "permanent_quota"
    QUALITY_GATE_FAILED = "quality_gate_failed"
    DEPENDENCY_UNAVAILABLE = "dependency_unavailable"
    UNKNOWN = "unknown"


class PipelineError(RuntimeError):
    def __init__(
        self,
        message: str,
        category: FailureCategory = FailureCategory.UNKNOWN,
        retryable: bool = False,
        stage_id: str | None = None,
    ) -> None:
        super().__init__(message)
        self.category = category
        self.retryable = retryable
        self.stage_id = stage_id


class PermanentStageError(PipelineError):
    """Error that should not be retried (e.g., missing credentials or invalid schema)."""

    def __init__(
        self,
        message: str,
        category: FailureCategory = FailureCategory.PERMANENT_CONFIG,
        stage_id: str | None = None,
    ) -> None:
        super().__init__(message, category=category, retryable=False, stage_id=stage_id)


class TransientStageError(PipelineError):
    """Temporary error eligible for bounded exponential backoff retry."""

    def __init__(
        self,
        message: str,
        category: FailureCategory = FailureCategory.TRANSIENT_PROVIDER,
        stage_id: str | None = None,
    ) -> None:
        super().__init__(message, category=category, retryable=True, stage_id=stage_id)


class QualityGateError(PermanentStageError):
    def __init__(self, message: str) -> None:
        super().__init__(message, category=FailureCategory.QUALITY_GATE_FAILED)


def run_with_retry(
    fn: Callable[[], T],
    max_attempts: int = 3,
    base_delay_seconds: float = 2.0,
    on_retry: Callable[[int, Exception, float], None] | None = None,
) -> tuple[T, int]:
    """Execute fn with bounded retries; PermanentStageError aborts immediately."""
    if max_attempts < 1:
        raise ValueError("max_attempts must be >= 1")

    last_error: Exception | None = None
    for attempt in range(1, max_attempts + 1):
        try:
            return fn(), attempt
        except PermanentStageError:
            raise
        except Exception as exc:  # noqa: BLE001
            last_error = exc
            if attempt >= max_attempts:
                break
            delay = base_delay_seconds * (2 ** (attempt - 1))
            if on_retry is not None:
                on_retry(attempt, exc, delay)
            time.sleep(delay)

    assert last_error is not None
    raise last_error


def classify_exception(exc: Exception) -> FailureCategory:
    if isinstance(exc, PipelineError):
        return exc.category
    msg = str(exc).lower()
    if "429" in msg or "rate limit" in msg or "resource_exhausted" in msg:
        return FailureCategory.TRANSIENT_RATE_LIMIT
    if "quota" in msg or "exceeded" in msg:
        return FailureCategory.PERMANENT_QUOTA
    if any(k in msg for k in ("timeout", "timed out", "connection", "network", "urlerror")):
        return FailureCategory.TRANSIENT_NETWORK
    if any(k in msg for k in ("not installed", "binary", "missing required", "not found")):
        return FailureCategory.DEPENDENCY_UNAVAILABLE
    return FailureCategory.TRANSIENT_PROVIDER
