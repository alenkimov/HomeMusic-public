"""Tests for float32 geometry, incremental space_id threshold (anti-409 storm), and A/B bench comparison."""

import numpy as np
import pytest

from app.bench import compare_ab_embeddings
from app.config import Settings
from app.db import Store
from app.geometry import Geometry

from .support import store_vectors


def test_default_idle_unload_is_90s() -> None:
    assert Settings().idle_unload_s == 90.0


def test_incremental_additions_under_threshold_preserve_space_id_and_use_float32(tmp_path) -> None:
    store = Store(tmp_path / "vectors.sqlite")
    geom = Geometry(rebuild_frac=0.05)
    try:
        # 40 vectors -> 5% threshold = 2. Adding 1 vector stays within the cached space_id.
        base = {f"nd:{i}": [10.0, float(i % 5), float((i + 1) % 3)] for i in range(40)}
        store_vectors(store, base)
        space1 = geom.current(store, "fake")
        assert space1.vectors["nd:0"].dtype == np.float32

        store_vectors(store, {"nd:new_one": [10.0, 3.0, 0.0]})
        space2 = geom.current(store, "fake")
        assert space2.space_id == space1.space_id
        assert "nd:new_one" in space2.vectors
        assert space2.vectors["nd:new_one"].dtype == np.float32

        # Adding a second vector hits threshold (2 >= int(40 * 0.05)) -> rebuilds mean & space_id.
        store_vectors(store, {"nd:new_two": [10.0, -3.0, 2.0]})
        space3 = geom.current(store, "fake")
        assert space3.space_id != space1.space_id
        assert "nd:new_two" in space3.vectors
    finally:
        store.close()


def test_compare_ab_embeddings_metrics(tmp_path) -> None:
    store = Store(tmp_path / "ab.sqlite")
    try:
        rng = np.random.default_rng(7)
        vecs = {f"nd:{i}": rng.standard_normal(16).astype(np.float32).tolist() for i in range(30)}
        store_vectors(store, vecs)
        npz_path = tmp_path / "cand.npz"
        keys = np.array(sorted(vecs))
        mat = np.stack([np.asarray(vecs[k], dtype=np.float32) for k in keys])
        np.savez(npz_path, keys=keys, vectors=mat)

        report = compare_ab_embeddings(store, "fake", npz_path, queries=10, top_k=5)
        assert report["overlap_tracks"] == 30
        assert report["recall_at_k"] == pytest.approx(1.0)
        assert report["jaccard_at_k"] == pytest.approx(1.0)
        assert report["spearman_rank_corr"] == pytest.approx(1.0)
    finally:
        store.close()
