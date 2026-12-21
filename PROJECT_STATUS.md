# Project Status: Master Milestone M01 (Dark Psychology + Self-Improvement Podcast Automation Platform)

## 1. Executive Summary
The Dark Psychology & Self-Improvement YouTube Podcast Automation platform is a fully modular, robust, Python-backed and React/Express-controlled system designed for automated daily generation of 8–10 minute long-form podcast episodes and 2 YouTube Shorts. It incorporates strict duplicate prevention, character consistency (Male Host "Liam", Female Guest "Elena", Charcoal Studio), local TTS/video rendering (edge-tts + ffmpeg), quality validation auditing (M10), YouTube Data API v3 private draft uploads with manual approval gates (M9), and GitHub Actions orchestration (M11).

## 2. Milestone Coverage & Architecture (M01 Master Release)
- **M01-M02:** Repository inspection, git connection, and authentication (GitHub OAuth & Secrets).
- **M03:** Modular 11-stage pipeline architecture (`pipeline/runner.py`, core modules, character & studio assets).
- **M04:** Topic selection with Jaccard/exact duplicate prevention & Gemini-powered script generation.
- **M05:** Scene-by-scene cinematic storyboard and director instructions.
- **M06:** Male & Female voice generation (`edge-tts` dual-speaker synthesis).
- **M07:** Image prep, animated clip planning, and gated lip-syncing.
- **M08:** FFmpeg 16:9 long-form video rendering and 9:16 Shorts rendering with subtitle overlays.
- **M09:** YouTube Data API v3 integration with secure OAuth and private draft upload.
- **M10:** Quality validation audit (`s10_quality_validation.py`, duration checks, ffprobe bitstream checks, JSON quality reports).
- **M11:** GitHub Actions automation workflows (`.github/workflows/podcast_pipeline.yml`).
- **M12 / M01 Master:** End-to-end testing, Android-friendly responsive control plane, and production readiness documentation.

## 3. Repository Integrity & Safety Rules
- Target Repository: `laddu222222/Automation-` (`main` branch).
- Preserved Files: `README.md` and `privacy.html` are strictly preserved byte-for-byte unmodified using GitHub Tree API anchored base tree commit references.
- All secrets (`GEMINI_API_KEY`, OAuth tokens) are kept securely in server-side environment variables and GitHub Actions secrets.

## 4. Operational Guidelines & Free-Tier Defaults
- Default TTS Engine: `edge-tts` (English multilingual speakers).
- Default Video Rendering Engine: `ffmpeg` (H.264 / AAC MP4).
- YouTube Upload Default Privacy: `private` (requiring explicit manual approval before public release).
