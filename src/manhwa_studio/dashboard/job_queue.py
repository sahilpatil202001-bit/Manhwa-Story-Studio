"""
Job Queue Engine & External Process Monitor for Manhwa Story Studio Pro.
Safely manages background CLI tasks, detects running external terminal commands,
prevents chapter/resource collisions, and streams real-time logs.
"""

from __future__ import annotations

import codecs
import datetime
import json
import os
import subprocess
import sys
import threading
import time
import uuid
from collections import deque
from pathlib import Path
from typing import Any, Deque, Dict, List, Optional


class JobRecord:
    """Represents a queued, running, or completed Studio CLI job."""

    def __init__(
        self,
        job_id: str,
        job_type: str,
        title: str,
        command_args: List[str],
        lane: str = "render",
        series_slug: Optional[str] = None,
        chapters: Optional[List[int]] = None,
        status: str = "queued",
        created_at: Optional[str] = None,
        gpu_target: str = "local",
        cloud_worker_id: Optional[str] = None,
    ):
        self.job_id = job_id
        self.job_type = job_type
        self.title = title
        self.command_args = command_args
        raw_gpu = (gpu_target or "local").strip()
        if raw_gpu.startswith("cloud:"):
            self.gpu_target = "cloud"
            self.cloud_worker_id: Optional[str] = raw_gpu.split(":", 1)[1].strip() or cloud_worker_id
        elif raw_gpu == "cloud":
            self.gpu_target = "cloud"
            self.cloud_worker_id = cloud_worker_id
        else:
            self.gpu_target = "local"
            self.cloud_worker_id = None
        if self.gpu_target == "cloud":
            self.lane = f"render_cloud:{self.cloud_worker_id}" if self.cloud_worker_id else "render_cloud"
        else:
            self.lane = lane
        self.series_slug = series_slug
        self.chapters = chapters or []
        self.status = status  # queued, running, succeeded, failed, cancelled
        self.created_at = created_at or datetime.datetime.now().isoformat()
        self.started_at: Optional[str] = None
        self.completed_at: Optional[str] = None
        self.return_code: Optional[int] = None
        self.pid: Optional[int] = None
        self.logs: Deque[str] = deque(maxlen=600)
        self.process: Optional[subprocess.Popen] = None

    @property
    def display_command(self) -> str:
        """Return copy-pasteable PowerShell command string."""
        quoted = []
        for a in self.command_args:
            if " " in a or "," in a:
                quoted.append(f'"{a}"')
            else:
                quoted.append(a)
        return ".\\.venv\\Scripts\\python -m manhwa_studio.cli " + " ".join(quoted)

    def to_dict(self, include_logs: bool = False) -> Dict[str, Any]:
        elapsed_sec: Optional[int] = None
        if self.started_at:
            try:
                t0 = datetime.datetime.fromisoformat(self.started_at)
                t1 = datetime.datetime.fromisoformat(self.completed_at) if self.completed_at else datetime.datetime.now()
                elapsed_sec = max(0, int((t1 - t0).total_seconds()))
            except Exception:
                elapsed_sec = None

        d = {
            "job_id": self.job_id,
            "job_type": self.job_type,
            "title": self.title,
            "command_args": self.command_args,
            "display_command": self.display_command,
            "lane": self.lane,
            "gpu_target": self.gpu_target,
            "cloud_worker_id": self.cloud_worker_id,
            "series_slug": self.series_slug,
            "chapters": self.chapters,
            "status": self.status,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "completed_at": self.completed_at,
            "elapsed_sec": elapsed_sec,
            "return_code": self.return_code,
            "pid": self.pid,
            "log_tail": list(self.logs)[-8:] if self.logs else [],
        }
        if include_logs:
            d["logs"] = list(self.logs)
        return d


class JobQueueManager:
    """
    Two-lane background job queue with external terminal process detection.
    - Lane 1 ('script'): process-inbox, clean-chapters, create-script (Gemini / I/O bound)
    - Lane 2 ('render'): pro-render, pro-render-range, marathon, speed-video (FFmpeg / CPU-GPU bound)
    """

    def __init__(self, root_dir: Optional[Path] = None):
        self.root_dir = (root_dir or Path.cwd()).resolve()
        self.state_file = self.root_dir / "data" / "dashboard_jobs.json"
        self.logs_dir = self.root_dir / "data" / "job_logs"
        self.logs_dir.mkdir(parents=True, exist_ok=True)

        self._lock = threading.RLock()
        self.jobs: Dict[str, JobRecord] = {}
        self.job_order: List[str] = []
        self.paused: bool = False
        self.wait_for_external: bool = True  # Wait if an external terminal command is using the same lane

        self._external_cache: List[Dict[str, Any]] = []
        self._external_cache_time: float = 0.0
        self._ext_lock = threading.Lock()
        self._ext_refresh_in_flight: bool = False

        self._load_persisted_jobs()

        self._stop_event = threading.Event()
        self._worker_thread = threading.Thread(target=self._scheduler_loop, daemon=True)
        self._worker_thread.start()

    def _load_persisted_jobs(self) -> None:
        """Load historical job records from data/dashboard_jobs.json."""
        if not self.state_file.exists():
            return
        try:
            raw = json.loads(self.state_file.read_text(encoding="utf-8"))
            for item in raw.get("jobs", [])[-50:]:
                status = item.get("status", "queued")
                if status == "running":
                    status = "failed"  # Interrupted when previous dashboard closed
                rec = JobRecord(
                    job_id=item["job_id"],
                    job_type=item["job_type"],
                    title=item["title"],
                    command_args=item["command_args"],
                    lane=item.get("lane", "render"),
                    series_slug=item.get("series_slug"),
                    chapters=item.get("chapters", []),
                    status=status,
                    created_at=item.get("created_at"),
                    gpu_target=item.get("gpu_target", "local"),
                    cloud_worker_id=item.get("cloud_worker_id"),
                )
                rec.started_at = item.get("started_at")
                rec.completed_at = item.get("completed_at")
                rec.return_code = item.get("return_code")
                for line in item.get("log_tail", []):
                    rec.logs.append(line)
                self.jobs[rec.job_id] = rec
                self.job_order.append(rec.job_id)
        except Exception:
            pass

    def _save_persisted_jobs(self) -> None:
        """Persist job queue state atomically."""
        try:
            self.state_file.parent.mkdir(parents=True, exist_ok=True)
            with self._lock:
                payload = {
                    "updated_at": datetime.datetime.now().isoformat(),
                    "jobs": [self.jobs[jid].to_dict(include_logs=False) for jid in self.job_order[-60:] if jid in self.jobs],
                }
            tmp = self.state_file.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
            tmp.replace(self.state_file)
        except Exception:
            pass

    def _refresh_external_async(self) -> None:
        """Kick off a background refresh of external processes without blocking callers."""
        with self._ext_lock:
            if self._ext_refresh_in_flight:
                return
            self._ext_refresh_in_flight = True

        def _worker() -> None:
            try:
                self.detect_external_processes(force_refresh=True)
            finally:
                with self._ext_lock:
                    self._ext_refresh_in_flight = False

        threading.Thread(target=_worker, daemon=True).start()

    def detect_external_processes(
        self,
        force_refresh: bool = False,
        non_blocking: bool = False,
    ) -> List[Dict[str, Any]]:
        """
        Detect any `manhwa_studio.cli` processes running outside the dashboard
        (e.g., started manually by the user in PowerShell terminals).
        """
        now = time.time()
        with self._ext_lock:
            cached = list(self._external_cache)
            is_fresh = (now - self._external_cache_time) < 3.5

        if not force_refresh and is_fresh:
            return cached

        if non_blocking and not force_refresh:
            self._refresh_external_async()
            return cached

        my_pid = os.getpid()
        with self._lock:
            managed_pids = {
                j.pid for j in self.jobs.values()
                if j.status == "running" and j.pid is not None
            }

        external_list: List[Dict[str, Any]] = []
        if os.name == "nt":
            try:
                ps_cmd = (
                    "Get-CimInstance Win32_Process -Filter \"Name LIKE 'python%'\" | "
                    "Where-Object { $_.CommandLine -like '*manhwa_studio.cli*' } | "
                    "Select-Object ProcessId, CommandLine, @{n='ElapsedSec';e={[int]((Get-Date) - $_.CreationDate).TotalSeconds}} | "
                    "ConvertTo-Json -Compress"
                )
                res = subprocess.run(
                    ["powershell", "-NoProfile", "-Command", ps_cmd],
                    capture_output=True,
                    text=True,
                    timeout=4,
                )
                if res.returncode == 0 and res.stdout.strip():
                    import re as _re

                    data = json.loads(res.stdout.strip())
                    if isinstance(data, dict):
                        data = [data]
                    for proc in data:
                        pid = int(proc.get("ProcessId", 0))
                        cmd_line = str(proc.get("CommandLine") or "")
                        elapsed_sec = max(0, int(proc.get("ElapsedSec") or 0))
                        if pid == my_pid or pid in managed_pids:
                            continue
                        if "dashboard" in cmd_line:
                            continue

                        # Classify command type & lane
                        subcommand = "unknown"
                        lane = "render"
                        parts = cmd_line.split("manhwa_studio.cli")
                        args_tail = parts[1].strip() if len(parts) > 1 else cmd_line
                        tokens = args_tail.split()
                        if tokens:
                            subcommand = tokens[0]

                        if subcommand in ("process-inbox", "clean-chapters", "create-script", "slice-strips"):
                            lane = "script"

                        series_slug = None
                        chapters: List[int] = []
                        m_proj = _re.search(r"data[/\\]+projects[/\\]+([^/\\\s\"']+)[/\\]+chapter_0*(\d+)", args_tail)
                        if m_proj:
                            series_slug = m_proj.group(1).strip()
                            chapters = [int(m_proj.group(2))]
                        else:
                            m_ser = _re.search(r"--series\s+[\"']?([^\"'\s]+)", args_tail)
                            if m_ser:
                                series_slug = m_ser.group(1).strip().lower().replace(" ", "_")
                            m_cs = _re.search(r"--chapter-start\s+(\d+)", args_tail)
                            m_ce = _re.search(r"--chapter-end\s+(\d+)", args_tail)
                            m_ch = _re.search(r"--chapter\s+(\d+)", args_tail)
                            if m_cs and m_ce:
                                chapters = list(range(int(m_cs.group(1)), int(m_ce.group(1)) + 1))
                            elif m_ch:
                                chapters = [int(m_ch.group(1))]

                        external_list.append({
                            "pid": pid,
                            "subcommand": subcommand,
                            "lane": lane,
                            "command_line": cmd_line,
                            "args_summary": args_tail,
                            "elapsed_sec": elapsed_sec,
                            "series_slug": series_slug,
                            "chapters": chapters,
                        })
            except Exception:
                pass

        with self._ext_lock:
            self._external_cache = external_list
            self._external_cache_time = time.time()
        return list(external_list)

    def enqueue_job(
        self,
        job_type: str,
        title: str,
        command_args: List[str],
        lane: Optional[str] = None,
        series_slug: Optional[str] = None,
        chapters: Optional[List[int]] = None,
        gpu_target: str = "local",
        cloud_worker_id: Optional[str] = None,
    ) -> JobRecord:
        """Add a new CLI job to the safe execution queue."""
        raw_gpu = (gpu_target or "local").strip()
        eff_worker_id = cloud_worker_id
        if raw_gpu.startswith("cloud:"):
            eff_gpu = "cloud"
            eff_worker_id = raw_gpu.split(":", 1)[1].strip() or eff_worker_id
        elif raw_gpu == "cloud":
            eff_gpu = "cloud"
        else:
            eff_gpu = "local"
            eff_worker_id = None

        if eff_gpu == "cloud":
            lane = f"render_cloud:{eff_worker_id}" if eff_worker_id else "render_cloud"
        elif not lane:
            if job_type in ("process-inbox", "clean-chapters", "create-script", "slice-strips"):
                lane = "script"
            else:
                lane = "render"

        job_id = f"job_{int(time.time() * 1000)}_{uuid.uuid4().hex[:4]}"
        record = JobRecord(
            job_id=job_id,
            job_type=job_type,
            title=title,
            command_args=command_args,
            lane=lane,
            series_slug=series_slug,
            chapters=chapters,
            status="queued",
            gpu_target=eff_gpu,
            cloud_worker_id=eff_worker_id,
        )
        with self._lock:
            self.jobs[job_id] = record
            self.job_order.append(job_id)
        self._save_persisted_jobs()
        return record

    def cancel_job(self, job_id: str) -> bool:
        """Cancel a queued job or terminate a running job."""
        with self._lock:
            job = self.jobs.get(job_id)
            if not job:
                return False
            if job.status == "queued":
                job.status = "cancelled"
                job.completed_at = datetime.datetime.now().isoformat()
                self._save_persisted_jobs()
                return True
            if job.status == "running" and job.process:
                try:
                    job.process.terminate()
                except Exception:
                    pass
                job.status = "cancelled"
                job.completed_at = datetime.datetime.now().isoformat()
                self._save_persisted_jobs()
                return True
        return False

    def clear_finished_jobs(self) -> int:
        """Remove completed/failed/cancelled jobs from the queue list."""
        removed = 0
        with self._lock:
            remaining_order = []
            for jid in self.job_order:
                j = self.jobs.get(jid)
                if j and j.status in ("queued", "running"):
                    remaining_order.append(jid)
                else:
                    self.jobs.pop(jid, None)
                    removed += 1
            self.job_order = remaining_order
        self._save_persisted_jobs()
        return removed

    def get_queue_snapshot(self) -> Dict[str, Any]:
        """Return full status of internal queue + external terminal jobs without blocking."""
        ext = self.detect_external_processes(non_blocking=True)
        with self._lock:
            job_list = [self.jobs[jid].to_dict(include_logs=False) for jid in reversed(self.job_order) if jid in self.jobs]
        return {
            "paused": self.paused,
            "wait_for_external": self.wait_for_external,
            "external_processes": ext,
            "jobs": job_list,
        }

    def get_job_details(self, job_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            job = self.jobs.get(job_id)
            if not job:
                return None
            return job.to_dict(include_logs=True)

    def _can_start_job(self, candidate: JobRecord, external_procs: List[Dict[str, Any]]) -> bool:
        """Check lane availability, multi-cloud worker slots, and chapter lock conflicts."""
        with self._lock:
            running_jobs = [j for j in self.jobs.values() if j.status == "running"]

        # 1. Prevent same series+chapter overlap across ALL lanes
        for rj in running_jobs:
            if rj.series_slug and candidate.series_slug and rj.series_slug == candidate.series_slug:
                if set(rj.chapters) & set(candidate.chapters):
                    return False

        # 2. Multi-worker Cloud GPU pool scheduling (1 job per enabled Cloud GPU)
        if candidate.gpu_target == "cloud":
            try:
                from manhwa_studio.dashboard.cloud_worker import load_cloud_workers

                enabled_workers = [
                    w for w in load_cloud_workers(self.root_dir)
                    if w.get("enabled", True) and w.get("url") and w.get("token")
                ]
            except Exception:
                enabled_workers = []

            if not enabled_workers:
                # No workers configured: allow 1 job to run so it logs the clear config error
                return not any(rj.gpu_target == "cloud" for rj in running_jobs)

            busy_worker_ids = {rj.cloud_worker_id for rj in running_jobs if rj.gpu_target == "cloud" and rj.cloud_worker_id}
            if candidate.cloud_worker_id:
                if candidate.cloud_worker_id in busy_worker_ids:
                    return False
                candidate.lane = f"render_cloud:{candidate.cloud_worker_id}"
                return True

            for w in enabled_workers:
                if w["id"] not in busy_worker_ids:
                    candidate.cloud_worker_id = w["id"]
                    candidate.lane = f"render_cloud:{w['id']}"
                    return True
            return False

        # 3. Local lane check
        for rj in running_jobs:
            if rj.lane == candidate.lane:
                return False

        # 4. If wait_for_external is enabled, yield if an external terminal command is occupying this lane
        if self.wait_for_external:
            for ext in external_procs:
                if ext.get("lane") == candidate.lane:
                    return False

        return True

    def _scheduler_loop(self) -> None:
        """Background loop that dispatches queued jobs when their lane is free."""
        while not self._stop_event.is_set():
            try:
                if not self.paused:
                    ext_procs = self.detect_external_processes()
                    with self._lock:
                        queued = [
                            self.jobs[jid] for jid in self.job_order
                            if jid in self.jobs and self.jobs[jid].status == "queued"
                        ]

                    for candidate in queued:
                        if self._can_start_job(candidate, ext_procs):
                            self._launch_job_thread(candidate)
            except Exception:
                pass
            time.sleep(1.5)

    def _launch_job_thread(self, job: JobRecord) -> None:
        with self._lock:
            job.status = "running"
            job.started_at = datetime.datetime.now().isoformat()
        self._save_persisted_jobs()

        t = threading.Thread(target=self._execute_job, args=(job,), daemon=True)
        t.start()

    def _append_job_log(self, job: JobRecord, line: str, replace_last: bool = False) -> None:
        """Append or update a job log line under lock."""
        with self._lock:
            if replace_last and job.logs:
                job.logs[-1] = line
            else:
                job.logs.append(line)

    def _stream_process_output(self, job: JobRecord, pipe: Any, log_file_handle: Any) -> None:
        """
        Read subprocess stdout incrementally without waiting for full newline buffering,
        handling both '\\n' and '\\r' (carriage-return progress updates) immediately.
        """
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        buf = ""
        last_was_cr = False
        skip_leading_lf = False

        while True:
            if hasattr(pipe, "read1"):
                chunk = pipe.read1(4096)
            else:
                chunk = pipe.read(1)
            if not chunk:
                break

            text = decoder.decode(chunk, final=False)
            if not text:
                continue

            if skip_leading_lf and text.startswith("\n"):
                text = text[1:]
                last_was_cr = False
            skip_leading_lf = False

            buf += text
            while True:
                idx_n = buf.find("\n")
                idx_r = buf.find("\r")
                if idx_n == -1 and idx_r == -1:
                    break

                if idx_r != -1 and (idx_n == -1 or idx_r < idx_n):
                    # Found '\r' before '\n'
                    line = buf[:idx_r]
                    if idx_r + 1 < len(buf) and buf[idx_r + 1] == "\n":
                        # '\r\n'
                        buf = buf[idx_r + 2:]
                        is_cr_only = False
                    else:
                        if idx_r + 1 == len(buf):
                            # '\r' at end of chunk; next chunk might start with '\n'
                            skip_leading_lf = True
                        buf = buf[idx_r + 1:]
                        is_cr_only = True
                else:
                    line = buf[:idx_n]
                    buf = buf[idx_n + 1:]
                    is_cr_only = False

                if line:
                    self._append_job_log(job, line, replace_last=last_was_cr)
                    if not is_cr_only:
                        log_file_handle.write(line + "\n")
                        log_file_handle.flush()
                last_was_cr = is_cr_only

        tail = decoder.decode(b"", final=True)
        buf += tail
        rem = buf.rstrip("\r\n")
        if rem:
            self._append_job_log(job, rem, replace_last=last_was_cr)
            log_file_handle.write(rem + "\n")
            log_file_handle.flush()

    def _execute_job(self, job: JobRecord) -> None:
        """Run the job either on the Remote Cloud GPU Worker or as a local CLI subprocess."""
        log_file = self.logs_dir / f"{job.job_id}.log"

        if job.gpu_target == "cloud" and job.job_type == "pro-render" and job.series_slug and job.chapters:
            from manhwa_studio.dashboard.cloud_worker import execute_cloud_pro_render

            self._append_job_log(job, f"[{datetime.datetime.now().strftime('%H:%M:%S')}] Starting on Cloud GPU (Colab): {job.title}")
            try:
                with open(log_file, "w", encoding="utf-8", errors="replace") as lf:
                    lf.write(f"Cloud GPU Job: {job.title}\nStarted: {job.started_at}\n" + ("-" * 60) + "\n")
                    lf.flush()

                    def _log(line: str) -> None:
                        self._append_job_log(job, line)
                        lf.write(line + "\n")
                        lf.flush()

                    ret = execute_cloud_pro_render(
                        root_dir=self.root_dir,
                        series_slug=job.series_slug,
                        chapter=job.chapters[0],
                        command_args=job.command_args,
                        log_cb=_log,
                        is_cancelled=lambda: job.status == "cancelled",
                        worker_id=job.cloud_worker_id,
                    )
                with self._lock:
                    job.return_code = ret
                    job.completed_at = datetime.datetime.now().isoformat()
                    if job.status != "cancelled":
                        job.status = "succeeded" if ret == 0 else "failed"
                    job.logs.append(f"[{datetime.datetime.now().strftime('%H:%M:%S')}] Cloud job finished with code {ret}")
            except Exception as exc:
                with self._lock:
                    job.completed_at = datetime.datetime.now().isoformat()
                    job.status = "failed"
                    job.logs.append(f"[CLOUD ERROR] {exc}")
            finally:
                self._save_persisted_jobs()
            return

        python_exe = sys.executable
        cmd = [python_exe, "-m", "manhwa_studio.cli"] + job.command_args

        env = os.environ.copy()
        env["PYTHONUNBUFFERED"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"

        self._append_job_log(job, f"[{datetime.datetime.now().strftime('%H:%M:%S')}] Starting: {job.display_command}")

        try:
            with open(log_file, "w", encoding="utf-8", errors="replace") as lf:
                lf.write(f"Command: {job.display_command}\n")
                lf.write(f"Started: {job.started_at}\n" + ("-" * 60) + "\n")
                lf.flush()

                proc = subprocess.Popen(
                    cmd,
                    cwd=str(self.root_dir),
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    env=env,
                    bufsize=0,
                )
                with self._lock:
                    job.process = proc
                    job.pid = proc.pid

                if proc.stdout:
                    self._stream_process_output(job, proc.stdout, lf)

                ret = proc.wait()
                with self._lock:
                    job.return_code = ret
                    job.completed_at = datetime.datetime.now().isoformat()
                    if job.status != "cancelled":
                        job.status = "succeeded" if ret == 0 else "failed"
                    job.logs.append(f"[{datetime.datetime.now().strftime('%H:%M:%S')}] Process exited with code {ret}")
        except Exception as exc:
            with self._lock:
                job.completed_at = datetime.datetime.now().isoformat()
                job.status = "failed"
                job.logs.append(f"[ERROR] Failed to execute job: {exc}")
        finally:
            self._save_persisted_jobs()

