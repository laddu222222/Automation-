"""Standalone daily runner for the 7-agent YouTube automation pipeline.

Usage:
    cd backend && python3 automate.py
"""
from __future__ import annotations

import asyncio
import json
import sys

from app.pipeline_7agent import run_7agent_pipeline


def main() -> int:
    res = asyncio.run(run_7agent_pipeline(upload=True))
    print(json.dumps(res, indent=2, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
