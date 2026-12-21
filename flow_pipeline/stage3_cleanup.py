"""Stage 3: 3-Day (72 Hours) Auto-Cleanup for raw_flow_videos/ and output/."""

import shutil
import time
from pathlib import Path

RETENTION_SECONDS = 3 * 24 * 3600  # 72 hours


def cleanup_old_files(
    targets: tuple[Path, ...] = (Path("raw_flow_videos"), Path("output")),
    max_age_seconds: int = RETENTION_SECONDS,
) -> int:
    """Delete files and subfolders older than max_age_seconds."""
    now = time.time()
    removed = 0

    for root in targets:
        if not root.exists():
            continue
        for item in root.iterdir():
            age = now - item.stat().st_mtime
            if age > max_age_seconds:
                if item.is_dir():
                    shutil.rmtree(item, ignore_errors=True)
                else:
                    item.unlink(missing_ok=True)
                print(f"[Stage 3] Deleted expired item (>3 days): {item}")
                removed += 1

    print(f"[Stage 3] Cleanup complete. Removed {removed} expired item(s).")
    return removed


if __name__ == "__main__":
    cleanup_old_files()
