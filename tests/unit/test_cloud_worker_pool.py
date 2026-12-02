"""Unit tests for Multi-Account Cloud GPU Pool, local-only storage, and voice/quality parity."""

from __future__ import annotations

import json
from pathlib import Path

from manhwa_studio.dashboard.cloud_worker import (
    _collect_local_render_env,
    load_cloud_worker_config,
    load_cloud_workers,
    remove_cloud_worker,
    save_cloud_workers,
    upsert_cloud_worker,
)
from manhwa_studio.dashboard.job_queue import JobQueueManager, JobRecord


def test_legacy_single_worker_config_migration(tmp_path: Path) -> None:
    cfg_dir = tmp_path / "data"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "cloud_worker_config.json").write_text(
        json.dumps({"url": "https://abc.trycloudflare.com/", "token": "tok123"}),
        encoding="utf-8",
    )

    workers = load_cloud_workers(tmp_path)
    assert len(workers) == 1
    assert workers[0]["url"] == "https://abc.trycloudflare.com"
    assert workers[0]["token"] == "tok123"
    assert workers[0]["enabled"] is True

    compat = load_cloud_worker_config(tmp_path)
    assert compat == {"url": "https://abc.trycloudflare.com", "token": "tok123"}


def test_multi_worker_upsert_and_remove(tmp_path: Path) -> None:
    w1 = upsert_cloud_worker(
        tmp_path,
        {"id": "colab_1", "name": "Colab Acc 1", "provider": "colab", "url": "https://c1.trycloudflare.com", "token": "t1"},
    )
    w2 = upsert_cloud_worker(
        tmp_path,
        {"id": "kaggle_1", "name": "Kaggle T4", "provider": "kaggle", "url": "https://k1.trycloudflare.com", "token": "t2"},
    )
    assert w1["id"] == "colab_1"
    assert w2["id"] == "kaggle_1"

    workers = load_cloud_workers(tmp_path)
    assert len(workers) == 2
    assert {w["provider"] for w in workers} == {"colab", "kaggle"}

    remaining = remove_cloud_worker(tmp_path, "colab_1")
    assert len(remaining) == 1
    assert remaining[0]["id"] == "kaggle_1"


def test_job_queue_multi_cloud_worker_parallel_slots(tmp_path: Path) -> None:
    save_cloud_workers(
        tmp_path,
        [
            {"id": "c1", "name": "Colab 1", "provider": "colab", "url": "https://c1.trycloudflare.com", "token": "t1", "enabled": True},
            {"id": "c2", "name": "Colab 2", "provider": "colab", "url": "https://c2.trycloudflare.com", "token": "t2", "enabled": True},
        ],
    )
    # Create manager without letting background thread auto-run
    mgr = JobQueueManager(root_dir=tmp_path)
    mgr.paused = True

    j1 = JobRecord("j1", "pro-render", "Ch 1", ["pro-render"], series_slug="nano", chapters=[1], gpu_target="cloud")
    j2 = JobRecord("j2", "pro-render", "Ch 2", ["pro-render"], series_slug="nano", chapters=[2], gpu_target="cloud")
    j3 = JobRecord("j3", "pro-render", "Ch 3", ["pro-render"], series_slug="nano", chapters=[3], gpu_target="cloud")
    j_loc = JobRecord("jl", "pro-render", "Ch 4", ["pro-render"], series_slug="nano", chapters=[4], gpu_target="local")

    assert mgr._can_start_job(j1, []) is True
    assert j1.cloud_worker_id == "c1"
    j1.status = "running"
    mgr.jobs["j1"] = j1

    # Second cloud job should automatically pick c2!
    assert mgr._can_start_job(j2, []) is True
    assert j2.cloud_worker_id == "c2"
    j2.status = "running"
    mgr.jobs["j2"] = j2

    # Third cloud job must wait because both c1 and c2 are busy
    assert mgr._can_start_job(j3, []) is False

    # Local GPU job can still run in parallel with both cloud GPUs!
    assert mgr._can_start_job(j_loc, []) is True


def test_collect_local_render_env_preserves_voice_and_quality(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("STUDIO_VIDEO_QUALITY", "18")
    monkeypatch.setenv("STUDIO_PANEL_LAYOUT", "hybrid")
    monkeypatch.setenv("STUDIO_DEFAULT_MALE_VOICE", "gemini:Charon")
    monkeypatch.setenv("TTS_PROVIDER", "f5_hindi")

    env = _collect_local_render_env(tmp_path)
    assert env["STUDIO_VIDEO_QUALITY"] == "18"
    assert env["STUDIO_PANEL_LAYOUT"] == "hybrid"
    assert env["STUDIO_DEFAULT_MALE_VOICE"] == "gemini:Charon"
    assert env["TTS_PROVIDER"] == "f5_hindi"
