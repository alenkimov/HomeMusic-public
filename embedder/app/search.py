"""Vector math for the API: candidates against a weighted taste profile, text → nearest keys."""

from dataclasses import dataclass

import numpy as np

# sim = cos(to the positive center) − 0.5·cos(to the negative center)
NEG_WEIGHT = 0.5


@dataclass(slots=True)
class Near:
    key: str
    sim: float


@dataclass(slots=True)
class Scored:
    key: str
    pos: float | None
    neg: float | None
    score: float
    nearest: list[Near]
    nearest_neg: Near | None


def _center(vecs: np.ndarray, weights: np.ndarray) -> np.ndarray | None:
    if not len(vecs):
        return None
    c = (vecs * weights[:, None]).sum(axis=0)
    n = np.linalg.norm(c)
    return c / n if n > 1e-12 else None


def score(
    candidates: dict[str, np.ndarray], profile: dict[str, tuple[np.ndarray, float]], *, top: int
) -> list[Scored]:
    """Each candidate: cosine to the weighted center of the positive profile keys (`pos`) and of the negative ones
    (`neg`, weights taken by absolute value), `score = pos − 0.5·neg`, the `top` nearest positive keys and the
    nearest negative one. A candidate that is itself in the profile is not its own neighbour."""
    if not candidates:
        return []
    ckeys = list(candidates.keys())
    C = np.stack([candidates[k] for k in ckeys])
    pkeys = [k for k, (_, w) in profile.items() if w > 0]
    nkeys = [k for k, (_, w) in profile.items() if w < 0]
    P = np.stack([profile[k][0] for k in pkeys]) if pkeys else np.zeros((0, 1), np.float32)
    N = np.stack([profile[k][0] for k in nkeys]) if nkeys else np.zeros((0, 1), np.float32)
    cp = _center(P, np.array([profile[k][1] for k in pkeys])) if pkeys else None
    cn = _center(N, np.array([-profile[k][1] for k in nkeys])) if nkeys else None
    pos_all = (C @ cp).tolist() if cp is not None else None
    neg_all = (C @ cn).tolist() if cn is not None else None

    top_idx_list: list[list[int]] | None = None
    top_val_list: list[list[float]] | None = None
    if pkeys and top > 0:
        ps = C @ P.T
        p_idx = {k: i for i, k in enumerate(pkeys)}
        for r, key in enumerate(ckeys):
            if (j := p_idx.get(key)) is not None:
                ps[r, j] = -np.inf
        k_top = min(top, len(pkeys))
        if len(pkeys) > k_top:
            cand_idx = np.argpartition(ps, len(pkeys) - k_top, axis=1)[:, -k_top:]
            cand_vals = np.take_along_axis(ps, cand_idx, axis=1)
            sub_order = np.argsort(-cand_vals, axis=1)
            top_idx_list = np.take_along_axis(cand_idx, sub_order, axis=1).tolist()
            top_val_list = np.take_along_axis(cand_vals, sub_order, axis=1).tolist()
        else:
            order = np.argsort(-ps, axis=1)
            top_idx_list = order.tolist()
            top_val_list = np.take_along_axis(ps, order, axis=1).tolist()

    best_neg_idx_list: list[int] | None = None
    best_neg_val_list: list[float] | None = None
    if nkeys:
        ns = C @ N.T
        n_idx = {k: i for i, k in enumerate(nkeys)}
        for r, key in enumerate(ckeys):
            if (j := n_idx.get(key)) is not None:
                ns[r, j] = -np.inf
        best_neg_idx = np.argmax(ns, axis=1)
        best_neg_idx_list = best_neg_idx.tolist()
        best_neg_val_list = ns[np.arange(len(ckeys)), best_neg_idx].tolist()

    out: list[Scored] = []
    for r, key in enumerate(ckeys):
        pos = float(pos_all[r]) if pos_all is not None else None
        neg = float(neg_all[r]) if neg_all is not None else None
        nearest: list[Near] = (
            [Near(pkeys[i], sim) for i, sim in zip(top_idx_list[r], top_val_list[r], strict=True) if sim != -np.inf]
            if top_idx_list is not None and top_val_list is not None
            else []
        )
        nearest_neg: Near | None = (
            Near(nkeys[best_neg_idx_list[r]], best_neg_val_list[r])
            if best_neg_idx_list is not None and best_neg_val_list is not None and best_neg_val_list[r] != -np.inf
            else None
        )
        out.append(Scored(key, pos, neg, (pos or 0.0) - NEG_WEIGHT * (neg or 0.0), nearest, nearest_neg))
    return out


class Index:
    """All vectors of the model in memory for /text; rebuilt when the store has new vectors."""

    def __init__(self) -> None:
        self.version = -1
        self.keys: list[str] = []
        self.matrix: np.ndarray | None = None

    def refresh(self, store, model: str) -> None:
        if store.version != self.version:
            version = store.version
            self.keys, self.matrix = store.all_vectors(model)
            self.version = version

    def nearest(self, q: np.ndarray, *, limit: int, prefix: str | None, keys: set[str] | None) -> list[Near]:
        if self.matrix is None:
            return []
        sims = self.matrix @ q
        out = []
        for i in np.argsort(-sims):
            k = self.keys[i]
            if (prefix and not k.startswith(prefix)) or (keys is not None and k not in keys):
                continue
            out.append(Near(k, float(sims[i])))
            if len(out) >= limit:
                break
        return out
