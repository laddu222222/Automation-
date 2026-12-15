"""Run all 5 stages of the automated Dark Psychology YouTube pipeline sequentially."""

import os
from flow_pipeline.stage1_script import generate_script_and_prompts
from flow_pipeline.stage2_flow_videos import generate_flow_videos
from flow_pipeline.stage3_cleanup import cleanup_old_files
from flow_pipeline.stage4_edit_video import edit_and_render_video
from flow_pipeline.stage5_youtube_upload import upload_to_youtube


def main() -> None:
    generate_script_and_prompts(os.environ.get("CUSTOM_TOPIC", ""))
    generate_flow_videos()
    cleanup_old_files()
    edit_and_render_video()
    upload_to_youtube()


if __name__ == "__main__":
    main()
