"""Test bootstrap: isolated DB in TMPDIR, migrated before any app import."""
from __future__ import annotations

import os
import sys
from pathlib import Path

TMP = Path(os.environ.get("TMPDIR", "/data/user/0/ai.antigem/files/usr/tmp")) / "psycholic_test"
TMP.mkdir(parents=True, exist_ok=True)

os.environ["DATA_DIR"] = str(TMP)
os.environ["APP_SECRET"] = "test-secret-key-for-unit-tests-only"
os.environ["ADMIN_USERNAME"] = "tester"
os.environ["ADMIN_PASSWORD"] = "tester-pass-123"
os.environ["GEMINI_API_KEY"] = ""
os.environ["GEMINI_API_KEY_2"] = ""
os.environ["GEMINI_API_KEY_3"] = ""
os.environ["GEMINI_API_KEYS"] = ""
os.environ["ELEVENLABS_API_KEY"] = ""
os.environ["PEXELS_API_KEY"] = ""
os.environ["PIXABAY_API_KEY"] = ""
os.environ["TELEGRAM_BOT_TOKEN"] = ""
os.environ["TELEGRAM_CHAT_ID"] = ""
# keep tests offline/deterministic: the local SEO plugin does live network calls
os.environ["YOUTUBE_SEO_PLUGIN_ENABLED"] = "0"
# local render extensions spawn Node/FFmpeg; unit tests mock them, the e2e
# pipeline keeps them off so its short render stays fast.
os.environ["BLENDER_FORGE_ENABLED"] = "0"
os.environ["TWO_D_STUDIO_ENABLED"] = "0"
# keep scheduled publications out of the way during tests
os.environ["SHORTS_PUBLISH_TIMES"] = ""
# short durations so the e2e pipeline test renders in seconds, not minutes
os.environ["MIN_LONGFORM_SECONDS"] = "6"
os.environ["TARGET_LONGFORM_SECONDS"] = "20"

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import db, security  # noqa: E402

# A previous interrupted test run can leave running/queued rows behind.
# Tests always start from a clean, migrated database.
for stale in TMP.glob("psycholic.db*"):
    stale.unlink(missing_ok=True)

db.migrate()
security.ensure_admin_user()
