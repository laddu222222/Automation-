from __future__ import annotations

import time
from typing import Callable, TypeVar

T = TypeVar("T")


class PermanentStageError(RuntimeError):
    """Error that should not be retried (e.g., missing credentials or invalid schema)."""


class TransientStageError(RuntimeError):
    """Temporary error eligible for bounded exponential backoff retry."""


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
