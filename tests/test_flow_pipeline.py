"""Unit tests for the 5-stage Google Flow Android Integration pipeline."""

import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from flow_pipeline.stage1_script import build_scene_manifest
from flow_pipeline.stage2_flow_videos import import_android_clips
from flow_pipeline.stage3_cleanup import cleanup_old_files
from flow_pipeline.stage4_edit_video import resolve_ordered_clips
from flow_pipeline.stage5_youtube_upload import approve_and_publish_video, upload_to_youtube


class TestFlowPipeline(unittest.TestCase):
    def test_manifest_generation_and_schema(self):
        data = {
            "title": "Test Episode",
            "scenes": [
                {"visual_prompt": "Scene 1 prompt", "duration_target_sec": 5},
                {"visual_prompt": "Scene 2 prompt", "duration_target_sec": 6},
            ],
        }
        manifest = build_scene_manifest(data, episode_id="ep_test")
        self.assertEqual(manifest["episode_id"], "ep_test")
        self.assertEqual(len(manifest["scenes"]), 2)
        self.assertEqual(manifest["scenes"][0]["scene_id"], "scene_001")
        self.assertEqual(manifest["scenes"][0]["expected_filename"], "scene_001.mp4")
        self.assertEqual(manifest["scenes"][1]["scene_order"], 2)

    @patch("flow_pipeline.stage2_flow_videos._probe_video_duration", return_value=5.0)
    def test_android_import_ordering_and_idempotency(self, _mock_probe):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest_path = root / "scene_manifest.json"
            import_dir = root / "android_import"
            import_dir.mkdir()
            report_path = root / "import_report.json"
            validated_path = root / "validated_clips.json"

            manifest = build_scene_manifest(
                {"title": "T", "scenes": [{"visual_prompt": "A"}, {"visual_prompt": "B"}]},
                episode_id="ep_1",
            )
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            (import_dir / "scene_002.mp4").write_bytes(b"video2")
            (import_dir / "scene_001.mp4").write_bytes(b"video1")

            report1 = import_android_clips(manifest_path, import_dir, report_path, validated_path)
            self.assertEqual(report1["status"], "passed")
            self.assertEqual(
                [Path(p).name for p in report1["validated_clips"]],
                ["scene_001.mp4", "scene_002.mp4"],
            )
            # Idempotent rerun
            report2 = import_android_clips(manifest_path, import_dir, report_path, validated_path)
            self.assertEqual(report2["validated_clips"], report1["validated_clips"])

    def test_android_import_detects_missing_and_duplicate(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest_path = root / "scene_manifest.json"
            import_dir = root / "android_import"
            import_dir.mkdir()
            manifest = build_scene_manifest({"title": "T", "scenes": [{"visual_prompt": "A"}, {"visual_prompt": "B"}]})
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

            (import_dir / "scene_001.mp4").write_bytes(b"v1")
            (import_dir / "scene_001.mov").write_bytes(b"v1dup")

            with self.assertRaises(RuntimeError) as ctx:
                import_android_clips(manifest_path, import_dir, root / "r.json", root / "v.json")
            self.assertIn("missing=['scene_002']", str(ctx.exception))
            self.assertIn("duplicates=['scene_001']", str(ctx.exception))

    def test_cleanup_protects_assets_and_supports_dry_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out_dir = root / "output"
            raw_dir = root / "raw_flow_videos"
            out_dir.mkdir()
            raw_dir.mkdir()

            protected = out_dir / "final_edited_video.mp4"
            protected.write_bytes(b"final")
            expired = out_dir / "old_temp.tmp"
            expired.write_bytes(b"old")
            old_time = time.time() - (5 * 24 * 3600)
            os.utime(protected, (old_time, old_time))
            os.utime(expired, (old_time, old_time))

            dry = cleanup_old_files((raw_dir, out_dir), max_age_seconds=3 * 24 * 3600, dry_run=True)
            self.assertTrue(expired.exists())
            self.assertEqual(len(dry["proposed"]), 1)

            real = cleanup_old_files((raw_dir, out_dir), max_age_seconds=3 * 24 * 3600, dry_run=False)
            self.assertFalse(expired.exists())
            self.assertTrue(protected.exists())
            self.assertEqual(len(real["deleted"]), 1)

    def test_editor_resolves_manifest_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            c1 = root / "scene_001.mp4"
            c2 = root / "scene_002.mp4"
            c1.write_bytes(b"1")
            c2.write_bytes(b"2")
            vpath = root / "validated_clips.json"
            vpath.write_text(json.dumps([str(c1), str(c2)]), encoding="utf-8")
            ordered = resolve_ordered_clips(validated_clips_path=vpath)
            self.assertEqual(ordered, [c1, c2])

    def test_youtube_upload_private_only_and_duplicate_prevention(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vid = root / "final_edited_video.mp4"
            vid.write_bytes(b"mp4data")
            meta = root / "metadata.json"
            meta.write_text(json.dumps({"title": "My Video", "description": "Desc", "tags": ["a"]}), encoding="utf-8")
            receipt = root / "receipt.json"

            # Reject public upload
            with self.assertRaises(RuntimeError):
                upload_to_youtube(vid, meta, receipt, privacy_status="public")

            # Reject unapproved publish
            with self.assertRaises(RuntimeError):
                approve_and_publish_video("vid123", explicit_user_approval=False)

            mock_yt = MagicMock()
            mock_req = MagicMock()
            mock_req.next_chunk.return_value = (None, {"id": "vid123"})
            mock_yt.videos.return_value.insert.return_value = mock_req
            mock_yt.videos.return_value.list.return_value.execute.return_value = {
                "items": [{"status": {"privacyStatus": "private"}}]
            }

            vid_id = upload_to_youtube(vid, meta, receipt, privacy_status="private", youtube_client=mock_yt)
            self.assertEqual(vid_id, "vid123")

            # Duplicate upload prevented
            vid_id_2 = upload_to_youtube(vid, meta, receipt, privacy_status="private", youtube_client=mock_yt)
            self.assertEqual(vid_id_2, "vid123")
            self.assertEqual(mock_yt.videos.return_value.insert.call_count, 1)


if __name__ == "__main__":
    unittest.main()
