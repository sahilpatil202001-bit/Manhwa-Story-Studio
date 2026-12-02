import io
import time
from pathlib import Path
from unittest.mock import patch

from manhwa_studio.dashboard.job_queue import JobQueueManager, JobRecord


def test_get_queue_snapshot_non_blocking_when_external_slow(tmp_path: Path) -> None:
    """get_queue_snapshot() must return immediately even if PowerShell process detection is slow."""
    mgr = JobQueueManager(root_dir=tmp_path)
    try:
        mgr._external_cache = [{"pid": 1234, "lane": "render", "subcommand": "pro-render"}]
        mgr._external_cache_time = 0.0  # stale cache

        def slow_ps(*args, **kwargs):
            time.sleep(2.0)
            raise RuntimeError("should not block caller")

        with patch("manhwa_studio.dashboard.job_queue.subprocess.run", side_effect=slow_ps):
            t0 = time.monotonic()
            snap = mgr.get_queue_snapshot()
            elapsed = time.monotonic() - t0

        assert elapsed < 0.25
        assert len(snap["external_processes"]) == 1
        assert snap["external_processes"][0]["pid"] == 1234
    finally:
        mgr._stop_event.set()


def test_stream_process_output_handles_cr_and_lf_without_flooding(tmp_path: Path) -> None:
    """Carriage-return progress updates should overwrite the last line and flush immediately."""
    mgr = JobQueueManager(root_dir=tmp_path)
    try:
        job = JobRecord(
            job_id="job_test_1",
            job_type="pro-render",
            title="Test Render",
            command_args=["pro-render"],
        )
        raw_bytes = (
            b"Starting render...\n"
            b"frame=10 fps=30\rframe=20 fps=31\rframe=30 fps=32\r\n"
            b"Done!\n"
        )
        pipe = io.BytesIO(raw_bytes)
        log_buf = io.StringIO()

        mgr._stream_process_output(job, pipe, log_buf)

        assert list(job.logs) == [
            "Starting render...",
            "frame=30 fps=32",
            "Done!",
        ]
        assert "Starting render...\n" in log_buf.getvalue()
        assert "frame=30 fps=32\n" in log_buf.getvalue()
        assert "Done!\n" in log_buf.getvalue()
    finally:
        mgr._stop_event.set()
