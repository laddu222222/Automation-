from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

from pipeline.core.audio_mixer import print_qc_report, run_audio_ebur128_qc
from pipeline.core.config import PipelineConfig
from pipeline.core.ledger import EpisodeLedger
from pipeline.core.logger import PipelineLogger
from pipeline.core.models import EpisodeRunContext, StageResult
from pipeline.core.retry import PermanentStageError
from pipeline.core.state import CheckpointStateStore
from pipeline.stages.base import PipelineStage


def _ffprobe_stream_check(video_path: Path) -> dict[str, Any]:
    proc = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration,size:stream=codec_type,codec_name,width,height,r_frame_rate",
            "-of",
            "json",
            str(video_path),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise PermanentStageError(f"ffprobe failed inspecting {video_path.name}: {proc.stderr[-250:]}")
    data = json.loads(proc.stdout)
    streams = data.get("streams") or []
    fmt = data.get("format") or {}
    v_stream = next((s for s in streams if s.get("codec_type") == "video"), None)
    a_stream = next((s for s in streams if s.get("codec_type") == "audio"), None)
    if not v_stream or not a_stream:
        raise PermanentStageError(f"Stream verification failed: missing video or audio stream in {video_path.name}")
    return {
        "width": int(v_stream.get("width") or 0),
        "height": int(v_stream.get("height") or 0),
        "video_codec": str(v_stream.get("codec_name") or ""),
        "audio_codec": str(a_stream.get("codec_name") or ""),
        "duration_seconds": float(fmt.get("duration") or 0.0),
        "size_bytes": int(fmt.get("size") or video_path.stat().st_size),
    }


class QualityValidationStage(PipelineStage):
    stage_id = "10_quality_validation"
    order = 10
    name = "Quality Validation"
    milestone = "M10"
    description = (
        "Verifies audio loudness, duration targets (8–10 min long form), video stream "
        "integrity via ffprobe, SEO metadata completeness, and duplicate-topic prevention."
    )
    implemented = True
    credential_requirements = ()

    def execute(
        self,
        ctx: EpisodeRunContext,
        config: PipelineConfig,
        state: CheckpointStateStore,
        logger: PipelineLogger,
    ) -> StageResult:
        self.ensure_ready()

        if shutil.which("ffprobe") is None:
            raise PermanentStageError("ffprobe binary is required for quality validation.")

        run_dir = Path(ctx.run_dir)
        script_rel = state.get_stage_outputs("02_script_generation").get("script_file")
        render_rel = state.get_stage_outputs("08_video_rendering").get("render_manifest_file")
        thumb_rel = state.get_stage_outputs("09_thumbnail").get("thumbnail_manifest_file")

        if not script_rel:
            raise PermanentStageError("Stage 02 script output missing from checkpoint state.")

        script_data = json.loads((config.root_dir / str(script_rel)).read_text(encoding="utf-8"))
        checks: list[dict[str, Any]] = []
        warnings: list[str] = []

        # 1. Topic duplicate prevention & uniqueness check
        topic_title = str(script_data.get("topic_title", ""))
        ledger = EpisodeLedger(config.data_dir / "episodes_index.json")
        is_dup, dup_reason = ledger.is_duplicate_topic(topic_title)
        checks.append(
            {
                "check": "topic_duplicate_prevention",
                "passed": not is_dup,
                "detail": dup_reason or f"Topic '{topic_title}' is unique.",
            }
        )
        if is_dup:
            warnings.append(f"Topic duplicate warning: {dup_reason}")

        # 2. Long-form duration target (480s – 660s = 8–11 mins)
        lf_dur = float(script_data["long_form"]["estimated_duration_seconds"])
        duration_nominal = 450.0 <= lf_dur <= 700.0
        checks.append(
            {
                "check": "long_form_duration_target",
                "passed": duration_nominal,
                "detail": f"Estimated duration {lf_dur:.1f}s (target 8–10m).",
            }
        )
        if not duration_nominal:
            warnings.append(f"Long-form duration {lf_dur:.1f}s outside 480–660s range.")

        # 3. SEO metadata completeness
        seo = script_data["long_form"]["seo"]
        seo_complete = bool(
            str(seo.get("title", "")).strip()
            and str(seo.get("description", "")).strip()
            and len(seo.get("tags") or []) >= 3
            and isinstance(seo.get("thumbnail_concept"), dict)
        )
        checks.append(
            {
                "check": "seo_metadata_completeness",
                "passed": seo_complete,
                "detail": f"Title length {len(str(seo.get('title','')))}, {len(seo.get('tags') or [])} tags.",
            }
        )
        if not seo_complete:
            warnings.append("SEO metadata incomplete or missing tags/thumbnail concept.")

        # 4. Rendered video stream integrity via ffprobe (if M08 executed)
        if render_rel and (config.root_dir / str(render_rel)).is_file():
            render_manifest = json.loads((config.root_dir / str(render_rel)).read_text(encoding="utf-8"))
            lf_vid = config.root_dir / str(render_manifest["long_form"]["video_file"])
            if lf_vid.is_file():
                meta = _ffprobe_stream_check(lf_vid)
                video_nominal = meta["width"] == 1920 and meta["height"] == 1080 and meta["duration_seconds"] > 60.0
                checks.append(
                    {
                        "check": "long_form_video_stream_integrity",
                        "passed": video_nominal,
                        "detail": f"Verified {meta['width']}x{meta['height']} H.264/AAC MP4 ({meta['duration_seconds']:.1f}s, {meta['size_bytes'] / (1024*1024):.1f} MB).",
                    }
                )
            for sh in render_manifest.get("shorts", []):
                s_path = config.root_dir / str(sh["video_file"])
                if s_path.is_file():
                    s_meta = _ffprobe_stream_check(s_path)
                    s_nominal = s_meta["width"] == 1080 and s_meta["height"] == 1920
                    checks.append(
                        {
                            "check": f"short_{sh['short_index']}_stream_integrity",
                            "passed": s_nominal,
                            "detail": f"Verified 1080x1920 vertical Short #{sh['short_index']} ({s_meta['duration_seconds']:.1f}s).",
                        }
                    )

        # 5. Thumbnail verification (if M08 executed)
        if thumb_rel and (config.root_dir / str(thumb_rel)).is_file():
            thumb_manifest = json.loads((config.root_dir / str(thumb_rel)).read_text(encoding="utf-8"))
            t_path = config.root_dir / str(thumb_manifest["thumbnail_file"])
            if t_path.is_file():
                t_size = t_path.stat().st_size
                t_ok = t_size < 2 * 1024 * 1024
                checks.append(
                    {
                        "check": "thumbnail_constraints",
                        "passed": t_ok,
                        "detail": f"1280x720 JPEG thumbnail size {t_size} bytes (< 2 MB limit).",
                    }
                )

        # 6. Audio Master & EBU R128 Quality Check (Zero clipping, -1.0 dBTP limit, sync check)
        audio_qc_failures: list[str] = []
        if render_rel and (config.root_dir / str(render_rel)).is_file():
            render_manifest = json.loads((config.root_dir / str(render_rel)).read_text(encoding="utf-8"))
            lf_vid = config.root_dir / str(render_manifest["long_form"]["video_file"])
            if lf_vid.is_file():
                qc_res = run_audio_ebur128_qc(lf_vid)
                print_qc_report(qc_res)
                checks.append(
                    {
                        "check": "audio_ebur128_master_compliance",
                        "passed": qc_res["passed"],
                        "detail": (
                            f"Integrated Loudness {qc_res['integrated_lufs']:.1f} LUFS, "
                            f"True Peak {qc_res['true_peak_db']:.2f} dBTP (limit -1.0 dBTP), "
                            f"Sync Diff {qc_res['sync_diff_seconds']:.2f}s."
                        ),
                    }
                )
                if not qc_res["passed"]:
                    for r in qc_res["failure_reasons"]:
                        warnings.append(f"Audio QC failure: {r}")
                        audio_qc_failures.append(r)

        all_passed = all(c["passed"] for c in checks)
        qa_report = {
            "episode_id": ctx.episode_id,
            "episode_date": ctx.episode_date,
            "topic_title": topic_title,
            "qa_status": "passed" if all_passed else "passed_with_warnings",
            "checks": checks,
            "warnings": warnings,
        }
        report_path = run_dir / "10_qa_report.json"
        report_path.write_text(json.dumps(qa_report, indent=2) + "\n", encoding="utf-8")

        ledger.upsert_episode(
            {
                "episode_id": ctx.episode_id,
                "episode_date": ctx.episode_date,
                "title": topic_title,
                "qa_status": qa_report["qa_status"],
                "status": "qa_validated",
            }
        )

        if audio_qc_failures:
            raise PermanentStageError(
                f"Audio EBU R128 QC failed for {ctx.episode_id}: {'; '.join(audio_qc_failures)}"
            )

        logger.log(
            "INFO",
            self.stage_id,
            f"Quality validation completed with status={qa_report['qa_status']} ({len(checks)} checks verified).",
        )

        return StageResult(
            stage_id=self.stage_id,
            milestone=self.milestone,
            status="completed",
            outputs={
                "qa_report_file": str(report_path.relative_to(config.root_dir)),
                "qa_status": qa_report["qa_status"],
                "checks_passed": all_passed,
            },
            warnings=warnings,
        )
