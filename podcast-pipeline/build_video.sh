#!/usr/bin/env bash
set -euo pipefail

EPISODE="${1:-ep001}"
PIPE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
EP_DIR="$PIPE_DIR/episodes/$EPISODE"
FRAMES_DIR="$EP_DIR/frames"
AUDIO_DIR="$EP_DIR/audio"
BUILD_DIR="$EP_DIR/build"
FRAMES_READY_DIR="$EP_DIR/frames_ready"

if [ ! -f "$EP_DIR/episode.json" ]; then
  echo "Error: Episode file not found at $EP_DIR/episode.json" >&2
  exit 1
fi

mkdir -p "$FRAMES_READY_DIR" "$AUDIO_DIR" "$BUILD_DIR" "$FRAMES_DIR"

cd "$PIPE_DIR"
python3 scripts/build_voiceover.py "episodes/$EPISODE"
cd - >/dev/null

TOTAL_DUR=$(python3 -c '
import json, sys
data = json.loads(open(sys.argv[1]).read())
total = sum(float(s.get("duration", 4.0)) for s in data.get("scenes", []))
print(f"{total:.2f}")
' "$EP_DIR/episode.json")

# 4. Build animated studio scenes (camera motion, RMS speech-synced waveform, speaker badge, captions) + real BGM/SFX stems
python3 "$PIPE_DIR/scripts/render_animated_episode.py" "$EP_DIR" \
  --assets-dir "$PIPE_DIR/../assets/characters" \
  --silent-video-out "$BUILD_DIR/video_silent.mp4"

# 5. Master Audio Mix: 48 kHz Stem Lock, Two-pass LUFS, Sidechain Ducking, Outro Swell, -1.0 dBTP Limiter
python3 "$PIPE_DIR/scripts/mix_audio.py" "$EP_DIR" \
  --duration "$TOTAL_DUR" \
  --video-in "$BUILD_DIR/video_silent.mp4" \
  --output-mp4 "$EP_DIR/final_60s.mp4"

# 6. Stream Verification
ffprobe -v error -show_entries stream=codec_type,width,height,r_frame_rate,duration \
  -of default=noprint_wrappers=1 "$EP_DIR/final_60s.mp4"

echo "Successfully built and QC verified $EP_DIR/final_60s.mp4"
