from dataclasses import replace

import pytest

from app import models


@pytest.mark.parametrize(
    "setting,cuda,free,expected",
    [
        ("auto", True, 12000, "cuda"),
        ("auto", True, 700, models.GpuBusy),  # the card is busy with another job: wait, no CPU fallback
        ("auto", False, None, models.GpuBusy),
        ("cuda", True, 700, "cuda"),  # forced
        ("cpu", True, 12000, "cpu"),
    ],
    ids=["free-gpu", "busy-gpu", "no-gpu", "forced-cuda", "forced-cpu"],
)
def test_device_follows_free_gpu_memory(settings, monkeypatch, setting, cuda, free, expected):
    torch = pytest.importorskip("torch")
    monkeypatch.setattr(torch.cuda, "is_available", lambda: cuda)
    s = replace(settings, device=setting, min_free_gpu_mb=8000)
    if isinstance(expected, str):
        assert models.pick_device(s, free_mb=lambda: free) == expected
    else:
        with pytest.raises(expected):
            models.pick_device(s, free_mb=lambda: free)


def test_gpu_yields_to_games_on_vram_or_utilization(settings):
    s = replace(settings, device="auto", min_free_gpu_mb=5000, max_other_gpu_mb=2500, max_gpu_util=25)

    # Desktop + browser (600 MB VRAM, 8% util) -> idle, allowed
    models.ensure_gpu_idle(
        s, own_vram_mb=0, status_fn=lambda: models.GpuStatus(used_mb=600, free_mb=15500, util_pct=8), check_min_free=True,
    )

    # Embedder itself holds 3500 MB + desktop 600 MB = 4100 MB used, 5% util -> allowed (other_mb = 600)
    models.ensure_gpu_idle(
        s, own_vram_mb=3500, status_fn=lambda: models.GpuStatus(used_mb=4100, free_mb=12000, util_pct=5),
    )

    # Game takes 4000 MB VRAM while embedder holds 3000 MB -> other_mb = 4000 > 2500 -> GpuBusy!
    with pytest.raises(models.GpuBusy):
        models.ensure_gpu_idle(
            s, own_vram_mb=3000, status_fn=lambda: models.GpuStatus(used_mb=7000, free_mb=9000, util_pct=15),
        )

    # Light game takes only 1200 MB VRAM, but GPU compute is 65% -> GpuBusy!
    with pytest.raises(models.GpuBusy):
        models.ensure_gpu_idle(
            s, own_vram_mb=0, status_fn=lambda: models.GpuStatus(used_mb=1200, free_mb=15000, util_pct=65),
        )

    # Fast VRAM-only check skips utilization (still enforces VRAM limit immediately).
    models.ensure_gpu_idle(
        s, own_vram_mb=0, status_fn=lambda: models.GpuStatus(used_mb=1200, free_mb=15000, util_pct=65), check_util=False,
    )
    with pytest.raises(models.GpuBusy):
        models.ensure_gpu_idle(
            s, own_vram_mb=0, status_fn=lambda: models.GpuStatus(used_mb=4000, free_mb=12000, util_pct=10), check_util=False,
        )


def test_pick_amp_dtype_prefers_bf16_on_ampere_and_newer():
    class _Props:
        def __init__(self, major: int) -> None:
            self.major = major

    class _FakeCuda:
        def __init__(self, major: int, bf16_ok: bool) -> None:
            self._major = major
            self._bf16_ok = bf16_ok

        def get_device_properties(self, _dev):
            return _Props(self._major)

        def is_bf16_supported(self) -> bool:
            return self._bf16_ok

    class _FakeTorch:
        float16 = "fp16"
        bfloat16 = "bf16"

        def __init__(self, major: int, bf16_ok: bool) -> None:
            self.cuda = _FakeCuda(major, bf16_ok)

        def device(self, name: str) -> str:
            return name

    assert models._pick_amp_dtype(_FakeTorch(8, True), "cuda", "auto") == "bf16"
    assert models._pick_amp_dtype(_FakeTorch(7, True), "cuda", "auto") == "fp16"
    assert models._pick_amp_dtype(_FakeTorch(8, False), "cuda", "auto") == "fp16"
    assert models._pick_amp_dtype(_FakeTorch(8, True), "cuda", "fp16") == "fp16"
    assert models._pick_amp_dtype(_FakeTorch(8, True), "cuda", "fp32") is None
    assert models._pick_amp_dtype(_FakeTorch(8, True), "cpu", "auto") is None


def test_muq_close_runs_gc_before_empty_cache_and_trims(monkeypatch):
    order: list[str] = []

    class _FakeCuda:
        def empty_cache(self) -> None:
            order.append("empty_cache")

    class _FakeTorch:
        cuda = _FakeCuda()

    monkeypatch.setattr(models.gc, "collect", lambda: order.append("gc"))
    monkeypatch.setattr(models, "trim_process_memory", lambda: (order.append("trim") or True))

    inst = models.MuQMuLan.__new__(models.MuQMuLan)
    inst.device = "cuda"
    inst._torch = _FakeTorch()
    inst.model = object()
    inst.close()
    assert order == ["gc", "empty_cache", "trim"]
    assert not hasattr(inst, "model")


def test_without_autocast_breaks_bound_method_cycle():
    import weakref

    pytest.importorskip("torch")

    class _Mod:
        def step(self, x):
            return x

    m = _Mod()
    ref = weakref.ref(m)
    m.step = models._without_autocast(m.step)
    del m
    import gc

    gc.collect()
    assert ref() is None


def test_trim_process_memory_never_raises():
    assert isinstance(models.trim_process_memory(), bool)
