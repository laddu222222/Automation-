"""Stage 4: Cinematic Mass Editing Engine (Whisper Captions, Grading, Waveform, Short)."""

from pathlib import Path
from typing import Any

from flow_pipeline.mass_editor import run_mass_editing_pipeline


def edit_and_render_video(
    script_path: Path = Path("output/script.json"),
    metadata_path: Path = Path("output/metadata.json"),
    run_dir_file: Path = Path("output/current_run_dir.txt"),
    output_video: Path = Path("output/final_podcast_episode.mp4"),
    output_short: Path = Path("output/final_short.mp4"),
) -> Path:
    """Run mass editing pipeline and return path to final_podcast_episode.mp4."""
    result: dict[str, Any] = run_mass_editing_pipeline(
        script_path=script_path,
        metadata_path=metadata_path,
        run_dir_file=run_dir_file,
        output_video=output_video,
        output_short=output_short,
    )
    rendered = Path(result["output_video"])
    if not rendered.exists() or rendered.stat().st_size == 0:
        raise RuntimeError("Final mass-edited episode is missing or empty.")
    return rendered


if __name__ == "__main__":
    edit_and_render_video()
