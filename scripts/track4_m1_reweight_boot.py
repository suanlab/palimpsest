#!/usr/bin/env python3
"""Track 4: M1 tail ratio R with post-stratification weights re-estimated per replicate.

`track4_m1_robustness.py` holds each control paper's post-stratification weight
(frontier count / control count in its cell) fixed and multiplies it by Poisson
bootstrap weights. Here each replicate draws Poisson counts for frontier and
control papers, recomputes every cell's weight from the resampled counts, and
recomputes R. Cells whose resampled control count is zero lose their frontier
papers in that replicate (reported as the mean share of frontier weight dropped).

Covers the post-stratified variants: outdeg_matched (the main matched control),
frontier_0.1 and frontier_5. The sample is built by the same `variant_sets` as
the robustness script, from m1_citers.parquet.

Writes data/processed/track4/m1_reweight_boot.json.

Usage:
    uv run python scripts/track4_m1_reweight_boot.py [--boot 1000]
"""

from __future__ import annotations

import argparse
import importlib.util
import json
from types import ModuleType
import time
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
T4 = ROOT / "data" / "processed" / "track4"
VARIANTS = {"outdeg_matched": ["field", "year", "obin"],
            "frontier_0.1": ["field", "year"], "frontier_5": ["field", "year"]}


def load_robustness_module() -> ModuleType:
    """Import scripts/track4_m1_robustness.py (scripts/ is not a package)."""
    path = Path(__file__).with_name("track4_m1_robustness.py")
    spec = importlib.util.spec_from_file_location("track4_m1_robustness", path)
    mod = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    return mod


def parse_args() -> argparse.Namespace:
    """Parse CLI arguments."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--boot", type=int, default=1000)
    parser.add_argument("--seed", type=int, default=20261210)
    return parser.parse_args()


def reweight_boot(rows: pd.DataFrame, cells: list[str], n_boot: int,
                  rng: np.random.Generator) -> dict[str, float]:
    """Point R, fixed-weight R interval, and re-estimated-weight R interval."""
    code = rows.groupby(cells, sort=False).ngroup().to_numpy()
    n_cells = int(code.max()) + 1
    front = (rows["grp"] == "frontier").to_numpy()
    den = rows["n_pool"].to_numpy(float)
    tail = den - rows["c4"].to_numpy(float)  # refs into the bottom 50% of the pool
    w_fixed = rows["w"].to_numpy(float)
    cf, cc = code[front], code[~front]
    df_, tf = den[front], tail[front]
    dc, tc = den[~front], tail[~front]
    wc_fixed = w_fixed[~front]

    point = (tf.sum() / df_.sum()) / ((wc_fixed * tc).sum() / (wc_fixed * dc).sum())
    r_fixed, r_re, dropped = [], [], []
    for _ in range(n_boot):
        vf = rng.poisson(1.0, cf.size).astype(float)
        vc = rng.poisson(1.0, cc.size).astype(float)
        # Fixed weights: as in track4_m1_robustness.py.
        r_fixed.append((vf @ tf / (vf @ df_)) / ((vc * wc_fixed) @ tc / ((vc * wc_fixed) @ dc)))
        # Re-estimated weights: cell counts from this replicate.
        nf = np.bincount(cf, weights=vf, minlength=n_cells)
        nc = np.bincount(cc, weights=vc, minlength=n_cells)
        ok = nc > 0
        wcell = np.divide(nf, nc, out=np.zeros(n_cells), where=ok)
        keep = ok[cf]
        dropped.append(float(vf[~keep].sum() / vf.sum()))
        vf_k = vf * keep
        wc = vc * wcell[cc]
        r_re.append((vf_k @ tf / (vf_k @ df_)) / (wc @ tc / (wc @ dc)))
    q = [0.025, 0.975]
    lo_f, hi_f = np.quantile(r_fixed, q)
    lo_r, hi_r = np.quantile(r_re, q)
    return {"R": float(point), "n_cells": n_cells,
            "fixed_lo": float(lo_f), "fixed_hi": float(hi_f),
            "reweight_lo": float(lo_r), "reweight_hi": float(hi_r),
            "reweight_mean_frontier_weight_dropped": float(np.mean(dropped)),
            "width_ratio": float((hi_r - lo_r) / (hi_f - lo_f))}


def main() -> None:
    """Run the comparison for each post-stratified variant and write the JSON."""
    args = parse_args()
    mod = load_robustness_module()
    df = pd.read_parquet(T4 / "m1_citers.parquet")
    sets = mod.variant_sets(df, {})
    rng = np.random.default_rng(args.seed)
    out: dict[str, object] = {"boot": args.boot, "seed": args.seed, "variants": {}}
    for name, cells in VARIANTS.items():
        t = time.time()
        rows, den, pre = sets[name]
        assert (den, pre) == ("n_pool", "c"), name
        res = reweight_boot(rows, cells, args.boot, rng)
        out["variants"][name] = res  # type: ignore[index]
        print(f"{name:<15} R {res['R']:.3f}  fixed [{res['fixed_lo']:.3f}-{res['fixed_hi']:.3f}]"
              f"  reweighted [{res['reweight_lo']:.3f}-{res['reweight_hi']:.3f}]"
              f"  width x{res['width_ratio']:.2f}"
              f"  dropped {res['reweight_mean_frontier_weight_dropped']:.4%}"
              f"  ({time.time() - t:.0f}s)", flush=True)
    path = T4 / "m1_reweight_boot.json"
    path.write_text(json.dumps(out, indent=2))
    print(f"wrote {path}")


if __name__ == "__main__":
    main()
