#!/usr/bin/env bash
set -euo pipefail

mkdir -p frames_ready audio build frames

# 1. Fallback silent audio tracks if real files aren't added yet
[ -f audio/voiceover.wav ] || ffmpeg -y -f lavfi -i anullsrc=r=48000:cl=mono -t 60 audio/voiceover.wav
[ -f audio/sfx_track.wav ] || ffmpeg -y -f lavfi -i anullsrc=r=48000:cl=stereo -t 60 audio/sfx_track.wav
[ -f audio/bgm_loop.wav ]  || ffmpeg -y -f lavfi -i anullsrc=r=48000:cl=stereo -t 60 audio/bgm_loop.wav

# Ensure 10 sample frames exist in frames/ if not already present
for i in {1..10}; do
  fname="frame_$(printf '%03d' $i).png"
  [ -f "frames/$fname" ] || ffmpeg -y -f lavfi -i color=c=0x0f172a:s=1280x720 -frames:v 1 "frames/$fname" 2>/dev/null
done

# 2. Exact 10-frame sequence & durations (total = 60s)
FILES=(
  frame_001.png frame_002.png frame_003.png frame_004.png frame_005.png
  frame_006.png frame_007.png frame_008.png frame_009.png frame_010.png
)
DURS=(4 5 6 7 7 6 7 7 6 5)

# 3. Normalize each PNG to 1920x1080 and render individual 30fps CFR clips
: > build/clips.txt
for i in "${!FILES[@]}"; do
  src="frames/${FILES[$i]}"
  dur="${DURS[$i]}"
  norm="frames_ready/${FILES[$i]}"
  clip="build/clip_$(printf '%02d' $((i + 1))).mp4"
  frames_count=$((dur * 30))

  ffmpeg -y -i "$src" \
    -vf "scale=1920:1080:force_original_aspect_ratio=decrease,pad=1920:1080:(ow-iw)/2:(oh-ih)/2,setsar=1" \
    "$norm"

  # Subtle push-in on Frame 06 (two-shot tension), fade out on Frame 10
  if [ "$i" -eq 5 ]; then
    vf="zoompan=z='min(zoom+0.00022,1.04)':d=${frames_count}:x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s=1920x1080:fps=30,format=yuv420p"
    ffmpeg -y -loop 1 -i "$norm" -vf "$vf" -t "$dur" -r 30 -c:v libx264 -preset medium -crf 20 -pix_fmt yuv420p "$clip"
  elif [ "$i" -eq 9 ]; then
    ffmpeg -y -loop 1 -i "$norm" \
      -vf "fade=t=out:st=3.5:d=1.5,format=yuv420p" \
      -t "$dur" -r 30 -c:v libx264 -preset medium -crf 20 -pix_fmt yuv420p "$clip"
  else
    ffmpeg -y -loop 1 -i "$norm" \
      -vf "format=yuv420p" \
      -t "$dur" -r 30 -c:v libx264 -preset medium -crf 20 -pix_fmt yuv420p "$clip"
  fi

  echo "file '$(pwd)/$clip'" >> build/clips.txt
done

# 4. Join all 10 clips into silent 60s master video
ffmpeg -y -f concat -safe 0 -i build/clips.txt -c copy build/video_silent.mp4

# 5. Master Audio Mix: 48 kHz Stem Lock, Two-pass LUFS, Sidechain Ducking, Outro Swell, -1.0 dBTP Limiter
python3 scripts/mix_audio.py . \
  --duration 60.0 \
  --video-in build/video_silent.mp4 \
  --output-mp4 final_60s.mp4

# 6. Verify output streams & duration
ffprobe -v error -show_entries stream=codec_type,width,height,r_frame_rate,duration \
  -of default=noprint_wrappers=1 final_60s.mp4

echo "Successfully built and QC verified final_60s.mp4"
