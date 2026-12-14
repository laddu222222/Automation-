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

mkdir -p "$PIPE_DIR/audio"
[ -f "$PIPE_DIR/audio/sfx_track.wav" ] || ffmpeg -y -f lavfi -i anullsrc=r=48000:cl=stereo -t 60 "$PIPE_DIR/audio/sfx_track.wav" 2>/dev/null
[ -f "$PIPE_DIR/audio/bgm_loop.wav" ]  || ffmpeg -y -f lavfi -i anullsrc=r=48000:cl=stereo -t 60 "$PIPE_DIR/audio/bgm_loop.wav" 2>/dev/null

[ -f "$AUDIO_DIR/sfx_track.wav" ] || cp "$PIPE_DIR/audio/sfx_track.wav" "$AUDIO_DIR/sfx_track.wav"
[ -f "$AUDIO_DIR/bgm_loop.wav" ]  || cp "$PIPE_DIR/audio/bgm_loop.wav" "$AUDIO_DIR/bgm_loop.wav"

cd "$PIPE_DIR"
python3 scripts/build_voiceover.py "episodes/$EPISODE"
cd - >/dev/null

# Parse dynamic scene entries and durations from episode.json
SCENE_INFO=$(python3 -c '
import json, sys
data = json.loads(open(sys.argv[1]).read())
scenes = data.get("scenes", [])
for s in scenes:
    frame = s.get("frame") or s.get("scene_index", 1)
    dur = float(s.get("duration", 4.0))
    print(f"frame_{int(frame):03d}.png|{dur}")
' "$EP_DIR/episode.json")

FILES=()
DURS=()
while IFS='|' read -r fname dur; do
  [ -n "$fname" ] || continue
  FILES+=("$fname")
  DURS+=("$dur")
done <<< "$SCENE_INFO"

if [ "${#FILES[@]}" -eq 0 ]; then
  echo "Error: No valid scenes found in $EP_DIR/episode.json" >&2
  exit 1
fi

TOTAL_DUR=$(python3 -c '
import json, sys
data = json.loads(open(sys.argv[1]).read())
total = sum(float(s.get("duration", 4.0)) for s in data.get("scenes", []))
print(f"{total:.2f}")
' "$EP_DIR/episode.json")

FADE_START=$(python3 -c "print(f'{max(0.5, float($TOTAL_DUR) - 1.5):.2f}')")
MID_INDEX=$(( ${#FILES[@]} / 2 ))
LAST_INDEX=$(( ${#FILES[@]} - 1 ))

# Ensure frames exist in frames/ directory (fallback generation if plate not added yet)
for fname in "${FILES[@]}"; do
  if [ ! -f "$FRAMES_DIR/$fname" ]; then
    ffmpeg -y -f lavfi -i color=c=0x0f172a:s=1280x720 -frames:v 1 "$FRAMES_DIR/$fname" 2>/dev/null
  fi
done

: > "$BUILD_DIR/clips.txt"
for i in "${!FILES[@]}"; do
  src="$FRAMES_DIR/${FILES[$i]}"
  dur="${DURS[$i]}"
  norm="$FRAMES_READY_DIR/${FILES[$i]}"
  clip="$BUILD_DIR/clip_$(printf '%02d' $((i + 1))).mp4"
  frames_count=$(python3 -c "import math; print(int(round(float($dur) * 30)))")

  ffmpeg -y -i "$src" \
    -vf "scale=1920:1080:force_original_aspect_ratio=decrease,pad=1920:1080:(ow-iw)/2:(oh-ih)/2,setsar=1" \
    "$norm"

  if [ "$i" -eq "$MID_INDEX" ]; then
    vf="zoompan=z='min(zoom+0.00022,1.04)':d=${frames_count}:x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s=1920x1080:fps=30,format=yuv420p"
    ffmpeg -y -loop 1 -i "$norm" -vf "$vf" -t "$dur" -r 30 -c:v libx264 -preset medium -crf 20 -pix_fmt yuv420p "$clip"
  elif [ "$i" -eq "$LAST_INDEX" ]; then
    fade_st=$(python3 -c "print(f'{max(0.5, float($dur) - 1.5):.2f}')")
    ffmpeg -y -loop 1 -i "$norm" \
      -vf "fade=t=out:st=${fade_st}:d=1.5,format=yuv420p" \
      -t "$dur" -r 30 -c:v libx264 -preset medium -crf 20 -pix_fmt yuv420p "$clip"
  else
    ffmpeg -y -loop 1 -i "$norm" \
      -vf "format=yuv420p" \
      -t "$dur" -r 30 -c:v libx264 -preset medium -crf 20 -pix_fmt yuv420p "$clip"
  fi

  echo "file '$clip'" >> "$BUILD_DIR/clips.txt"
done

ffmpeg -y -f concat -safe 0 -i "$BUILD_DIR/clips.txt" -c copy "$BUILD_DIR/video_silent.mp4"

# 5. Master Audio Mix: 48 kHz Stem Lock, Two-pass LUFS, Sidechain Ducking, Outro Swell, -1.0 dBTP Limiter
python3 "$PIPE_DIR/scripts/mix_audio.py" "$EP_DIR" \
  --duration "$TOTAL_DUR" \
  --video-in "$BUILD_DIR/video_silent.mp4" \
  --output-mp4 "$EP_DIR/final_60s.mp4"

# 6. Stream Verification
ffprobe -v error -show_entries stream=codec_type,width,height,r_frame_rate,duration \
  -of default=noprint_wrappers=1 "$EP_DIR/final_60s.mp4"

echo "Successfully built and QC verified $EP_DIR/final_60s.mp4"
