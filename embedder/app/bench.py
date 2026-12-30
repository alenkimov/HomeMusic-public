"""Speed, memory, and offline A/B quality benchmark for embedder models:
docker compose run --rm embedder python -m app.bench --songs 64 [--device cpu|cuda]
docker compose run --rm embedder python -m app.bench --ab-npz /data/candidate.npz [--queries 200]"""

import argparse
import asyncio
import importlib
import json
import random
import sys
import time
from dataclasses import replace
from pathlib import Path

import numpy as np

from .audio import decode
from .config import Settings
from .db import Store
from .models import MuQMuLan

AUDIO = {".mp3", ".flac", ".m4a", ".ogg", ".opus", ".wav"}


def _l2_rows(mat: np.ndarray) -> np.ndarray:
    arr = np.asarray(mat, dtype=np.float32)
    norms = np.linalg.norm(arr, axis=1, keepdims=True)
    return arr / np.maximum(norms, 1e-12)


def compare_ab_embeddings(
    store: Store,
    baseline_model: str,
    candidate_npz: Path,
    *,
    queries: int = 200,
    top_k: int = 10,
    seed: int = 1,
) -> dict[str, object]:
    """Compare a candidate embedding matrix (`keys`, `vectors` in `.npz`) against stored `MuQ-MuLan` vectors.

    Measures Recall@K of nearest neighbors, Top-K Jaccard overlap, and cosine rank correlation on real library keys
    so CPU ONNX backends (e.g. Discogs-EffNet / LAION-CLAP INT8) can be verified quantitatively before replacing MuQ.
    """
    data = np.load(candidate_npz, allow_pickle=False)
    cand_keys = [str(k) for k in data["keys"].tolist()]
    cand_vecs = _l2_rows(data["vectors"])
    cand_map = {k: cand_vecs[i] for i, k in enumerate(cand_keys)}

    base_keys, base_mat = store.all_vectors(baseline_model)
    if base_mat is None or not base_keys:
        raise ValueError(f"no baseline vectors in store for model {baseline_model!r}")
    base_map = {k: base_mat[i] for i, k in enumerate(base_keys)}

    shared = sorted(k for k in cand_map if k in base_map)
    if len(shared) <= top_k:
        raise ValueError(f"need > {top_k} overlapping keys between baseline and candidate, got {len(shared)}")

    B = _l2_rows(np.stack([base_map[k] for k in shared]))
    C = _l2_rows(np.stack([cand_map[k] for k in shared]))
    rng = random.Random(seed)
    q_indices = rng.sample(range(len(shared)), min(queries, len(shared)))

    recalls: list[float] = []
    jaccards: list[float] = []
    corrs: list[float] = []
    for qi in q_indices:
        bsim = B @ B[qi]
        csim = C @ C[qi]
        bsim[qi] = -np.inf
        csim[qi] = -np.inf
        b_top = set(np.argsort(-bsim)[:top_k].tolist())
        c_top = set(np.argsort(-csim)[:top_k].tolist())
        recalls.append(len(b_top & c_top) / top_k)
        jaccards.append(len(b_top & c_top) / len(b_top | c_top))
        mask = np.isfinite(bsim) & np.isfinite(csim)
        b_rank = np.argsort(np.argsort(-bsim[mask])).astype(np.float32)
        c_rank = np.argsort(np.argsort(-csim[mask])).astype(np.float32)
        b_rank -= b_rank.mean()
        c_rank -= c_rank.mean()
        denom = float(np.linalg.norm(b_rank) * np.linalg.norm(c_rank))
        if denom > 1e-12:
            corrs.append(float((b_rank @ c_rank) / denom))

    return {
        "baseline_model": baseline_model,
        "candidate_file": str(candidate_npz),
        "overlap_tracks": len(shared),
        "queries": len(q_indices),
        "top_k": top_k,
        "recall_at_k": round(float(np.mean(recalls)), 4),
        "jaccard_at_k": round(float(np.mean(jaccards)), 4),
        "spearman_rank_corr": round(float(np.mean(corrs)), 4) if corrs else None,
        "baseline_dim": int(B.shape[1]),
        "candidate_dim": int(C.shape[1]),
    }


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--songs", type=int, default=64)
    ap.add_argument("--device", default=None)
    ap.add_argument("--batch", type=int, default=None)
    ap.add_argument("--ab-npz", type=Path, default=None, help="Compare candidate .npz (`keys`, `vectors`) vs stored MuQ")
    ap.add_argument("--queries", type=int, default=200)
    a = ap.parse_args()
    s = Settings()
    if a.ab_npz is not None:
        store = Store(s.db_path)
        try:
            print(json.dumps(compare_ab_embeddings(store, s.model_repo, a.ab_npz, queries=a.queries), indent=1))
        finally:
            store.close()
        return

    s = replace(s, device=a.device or s.device, batch=a.batch or s.batch)
    files = [p for p in s.music_root.rglob("*") if p.suffix.lower() in AUDIO]
    random.Random(1).shuffle(files)
    files = files[: a.songs]

    t = time.monotonic()
    wavs = await asyncio.gather(*(decode(f, sr=MuQMuLan.sr, clip_s=s.clip_s) for f in files))
    t_decode = time.monotonic() - t

    t = time.monotonic()
    model = MuQMuLan(s)
    t_load = time.monotonic() - t
    model.embed_audio(wavs[:1])  # warm-up
    import torch

    if model.device == "cuda":
        torch.cuda.reset_peak_memory_stats()
    t = time.monotonic()
    for i in range(0, len(wavs), s.batch):
        model.embed_audio(wavs[i : i + s.batch])
    t_model = time.monotonic() - t
    t = time.monotonic()
    model.embed_text(["energetic russian rock with male vocals"])
    t_text = time.monotonic() - t
    rusage_mod = importlib.import_module("resource") if sys.platform != "win32" else None
    ram_peak_mb = round(rusage_mod.getrusage(rusage_mod.RUSAGE_SELF).ru_maxrss / 1024) if rusage_mod else None
    print(json.dumps({
        "device": model.device,
        "gpu": torch.cuda.get_device_name() if model.device == "cuda" else None,
        "songs": len(wavs),
        "clip_s": s.clip_s,
        "batch": s.batch,
        "load_s": round(t_load, 1),
        "decode_songs_per_s": round(len(wavs) / t_decode, 1),
        "model_songs_per_s": round(len(wavs) / t_model, 2),
        "text_s": round(t_text, 3),
        "gpu_peak_mb": round(torch.cuda.max_memory_allocated() / 2**20) if model.device == "cuda" else None,
        "ram_peak_mb": ram_peak_mb,
    }, indent=1))


if __name__ == "__main__":
    asyncio.run(main())
