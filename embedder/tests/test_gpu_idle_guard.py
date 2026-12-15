"""Tests for GPU idle guard anti-self-trigger behavior in `embedder.worker.Engine`."""

from __future__ import annotations

import asyncio
import time

import numpy as np

from app.config import Settings
from app.models import GpuBusy, GpuStatus
from app.worker import Engine


class _FakeCudaModel:
    name = "fake-cuda"
    dim = 4
    sr = 8000
    device = "cuda"

    def __init__(self) -> None:
        self.closed = False

    def embed_audio(self, wavs: list[np.ndarray]) -> np.ndarray:
        return np.ones((len(wavs), self.dim), dtype=np.float32)

    def embed_text(self, texts: list[str]) -> np.ndarray:
        return np.ones((len(texts), self.dim), dtype=np.float32)

    def close(self) -> None:
        self.closed = True


def test_engine_does_not_self_trigger_gpu_busy_between_batches(monkeypatch) -> None:
    """Back-to-back batches must not fail with `GpuBusy` on our own trailing `nvidia-smi` utilization."""
    calls: list[bool] = []

    def fake_ensure(settings, *, own_vram_mb=None, status_fn=None, check_min_free=False, check_util=True):
        calls.append(check_util)
        if check_util:
            raise GpuBusy("GPU utilization is 96% (> 25%): yielding to user")

    monkeypatch.setattr("app.worker.ensure_gpu_idle", fake_ensure)
    s = Settings(device="auto")
    model = _FakeCudaModel()
    eng = Engine(s, lambda _s: model, name="fake-cuda")
    eng.model = model
    eng.state = "ready"
    eng._last_util_check = time.monotonic()  # checked recently

    out = asyncio.run(eng.run(lambda m, w: m.embed_audio(w), [np.zeros(10, dtype=np.float32)]))
    assert out.shape == (1, 4)
    assert calls == [False]
    assert not model.closed


def test_engine_yields_when_other_app_takes_vram(monkeypatch) -> None:
    """Even between util-check intervals, VRAM pressure from another app must immediately unload."""
    monkeypatch.setattr("app.models.own_gpu_mb", lambda: 2000)
    monkeypatch.setattr(
        "app.models.gpu_status",
        lambda: GpuStatus(used_mb=9000, free_mb=7000, util_pct=90),
    )
    s = Settings(device="auto", max_other_gpu_mb=4000, max_gpu_util=25)
    model = _FakeCudaModel()
    eng = Engine(s, lambda _s: model, name="fake-cuda")
    eng.model = model
    eng.state = "ready"
    eng._last_util_check = time.monotonic()

    try:
        asyncio.run(eng.run(lambda m, w: m.embed_audio(w), [np.zeros(10, dtype=np.float32)]))
        raised = False
    except GpuBusy:
        raised = True
    assert raised
    assert model.closed
    assert eng.model is None
