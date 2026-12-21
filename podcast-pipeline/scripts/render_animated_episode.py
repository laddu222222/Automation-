#!/usr/bin/env python3
"""Wrapper invoking the root render_animated_episode.py from podcast-pipeline."""

import runpy
import sys
from pathlib import Path

_ROOT_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "render_animated_episode.py"
if not _ROOT_SCRIPT.is_file():
    print(f"Error: Missing root script at {_ROOT_SCRIPT}", file=sys.stderr)
    sys.exit(1)

sys.argv[0] = str(_ROOT_SCRIPT)
runpy.run_path(str(_ROOT_SCRIPT), run_name="__main__")
