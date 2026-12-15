"""Stage 3: Safe 3-Day (72 Hours) Auto-Cleanup for temporary artifacts."""

import os
import shutil
import time
from pathlib import Path

DEFAULT_RETENTION_DAYS = 3
PROTECTED_NAMES = {
    "android_import",
    "final_edited_video.mp4",
    "metadata.json",
    "script.json",
    "scene_manifest.json",
    "import_report.json",
    "validated_clips.json",
    "current_run_dir.txt",
    "youtube_upload_receipt.json",
}


def cleanup_old_files(
    targets: tuple[Path, ...] = (Path("raw_flow_videos"), Path("output")),
    max_age_seconds: int | None = None,
    dry_run: bool | None = None,
    active_run_dir: Path | None = None,
) -> dict:
    """Safely clean expired temporary files (> retention) while protecting valuable assets."""
    retention_days = int(os.environ.get("CLEANUP_RETENTION_DAYS", DEFAULT_RETENTION_DAYS))
    age_limit = max_age_seconds if max_age_seconds is not None else retention_days * 24 * 3600

    if dry_run is None:
        # Require explicit opt-in for destructive cleanup
        enabled = os.environ.get("CLEANUP_ENABLED", "false").strip().lower() == "true"
        env_dry = os.environ.get("CLEANUP_DRY_RUN", "false").strip().lower() == "true"
        is_dry_run = env_dry or (not enabled)
    else:
        is_dry_run = dry_run

    if active_run_dir is None and Path("output/current_run_dir.txt").is_file():
        raw_txt = Path("output/current_run_dir.txt").read_text(encoding="utf-8").strip()
        if raw_txt:
            active_run_dir = Path(raw_txt).resolve()

    now = time.time()
    proposed: list[str] = []
    deleted: list[str] = []

    for root in targets:
        if not root.exists():
            continue
        for item in root.iterdir():
            if item.name in PROTECTED_NAMES:
                continue
            if item.suffix in {".log", ".ckpt"} or "checkpoint" in item.name.lower():
                continue
            if active_run_dir and item.resolve() == active_run_dir:
                continue

            age = now - item.stat().st_mtime
            if age > age_limit:
                proposed.append(str(item))
                if is_dry_run:
                    print(f"[Stage 3][DRY-RUN] Would delete expired item: {item}")
                else:
                    if item.is_dir():
                        shutil.rmtree(item, ignore_errors=True)
                    else:
                        item.unlink(missing_ok=True)
                    deleted.append(str(item))
                    print(f"[Stage 3] Deleted expired item: {item}")

    print(
        f"[Stage 3] Cleanup complete (dry_run={is_dry_run}). "
        f"Proposed: {len(proposed)}, Deleted: {len(deleted)}."
    )
    return {"dry_run": is_dry_run, "proposed": proposed, "deleted": deleted}


if __name__ == "__main__":
    cleanup_old_files()
