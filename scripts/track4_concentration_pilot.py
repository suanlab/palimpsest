#!/usr/bin/env python3
"""Track 4 pilot: how concentrated is citation influence, and is it changing?

Reads data/processed/track4/paper_features.parquet (track4_paper_features.py) and
reports, per 5-year publication cohort and for three sample definitions:

    all          every OpenAlex work in the cohort
    doi          works with a DOI
    article      DOI and >= 1 indexed reference (proxy for research articles,
                 since the snapshot has no OpenAlex `type` column)

the share of uncited works, works with < 5 citations, the citation share held by
the top 1% / top 10% / bottom 50%, and the Gini coefficient, using a fixed
citation window (10 years for cohorts <= 2013, 5 years up to 2018) so that
cohorts are comparable. A field-normalised variant ranks papers within
(field, year) before taking the top 1%.

Usage:
    uv run python scripts/track4_concentration_pilot.py
"""

from __future__ import annotations

import argparse
import json
import logging
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

from scigraph.utils.logging import setup_logging

logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = ROOT / "data" / "processed" / "track4"

SAMPLES = {
    "all": "TRUE",
    "doi": "has_doi",
    "article": "has_doi AND outdeg >= 1",
}
WINDOWS = {"indeg_10y": 2013, "indeg_5y": 2018}


def parse_args() -> argparse.Namespace:
    """Parse CLI arguments."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--memory-limit", default="36GB")
    parser.add_argument("--threads", type=int, default=48)
    return parser.parse_args()


def _top_share(counts: np.ndarray, sizes: np.ndarray, k: float) -> float:
    """Citations held by the top ``k`` papers, given a histogram sorted descending."""
    taken = np.minimum(sizes, np.maximum(k - (np.cumsum(sizes) - sizes), 0))
    return float((taken * counts).sum())


def _group_stats(hist: pd.DataFrame) -> dict[str, float]:
    """Exact concentration statistics from a (c, k) histogram of one group.

    Ties are broken arbitrarily, exactly as a row_number() ranking would.
    """
    h = hist.sort_values("c", ascending=False)
    c = h["c"].to_numpy(dtype=float)
    k = h["k"].to_numpy(dtype=float)
    n, tot = k.sum(), (c * k).sum()
    asc_c, asc_k = c[::-1], k[::-1]
    # Ascending ranks r_start..r_end inside each bin; Gini = 2*sum(r*c)/(n*tot) - (n+1)/n
    r_end = np.cumsum(asc_k)
    rank_sum = (r_end - asc_k + 1 + r_end) * asc_k / 2
    return {
        "n": n,
        "uncited": float(k[c == 0].sum() / n),
        "lt5": float(k[c < 5].sum() / n),
        "top1": _top_share(c, k, np.ceil(0.01 * n)) / tot,
        "top10": _top_share(c, k, np.ceil(0.10 * n)) / tot,
        "bottom50": _top_share(asc_c, asc_k, np.floor(0.50 * n)) / tot,
        "gini": float(2 * (rank_sum * asc_c).sum() / (n * tot) - (n + 1) / n),
    }


def cohort_stats(
    con: duckdb.DuckDBPyConnection, col: str, max_year: int, where: str
) -> list[dict[str, object]]:
    """Concentration statistics per 5-year cohort for one window and sample.

    Aggregates to a (field, year, citations) histogram in DuckDB, then computes
    exact statistics in pandas; no per-paper window functions are needed.
    """
    hist = con.execute(
        f"""
        SELECT coalesce(field, '?') AS field, year, {col} AS c, count(*) AS k
        FROM feats WHERE year <= {max_year} AND {where}
        GROUP BY ALL
        """
    ).df()
    hist["cohort"] = hist["year"] - (hist["year"] - 1980) % 5

    # Field-normalised top 1%: top ceil(1%) within each (field, year), summed.
    fn_top = (
        hist.groupby(["field", "year"])
        .apply(
            lambda g: _top_share(
                g.sort_values("c", ascending=False)["c"].to_numpy(dtype=float),
                g.sort_values("c", ascending=False)["k"].to_numpy(dtype=float),
                np.ceil(0.01 * g["k"].sum()),
            ),
            include_groups=False,
        )
        .rename("fn_top")
        .reset_index()
    )
    fn_top["cohort"] = fn_top["year"] - (fn_top["year"] - 1980) % 5

    rows: list[dict[str, object]] = []
    for cohort, g in hist.groupby("cohort"):
        stats = _group_stats(g.groupby("c", as_index=False)["k"].sum())
        tot = float((g["c"] * g["k"]).sum())
        stats["top1_fieldnorm"] = float(
            fn_top.loc[fn_top["cohort"] == cohort, "fn_top"].sum() / tot
        )
        rows.append({"cohort": int(cohort), **stats})
    return rows


def main() -> None:
    """Entry point."""
    args = parse_args()
    setup_logging("INFO")
    con = duckdb.connect()
    con.execute(f"SET memory_limit='{args.memory_limit}'")
    con.execute(f"SET threads={args.threads}")
    con.execute(f"SET temp_directory='{OUT_DIR / 'duckdb_tmp'}'")
    con.execute(
        f"CREATE VIEW feats AS SELECT * FROM '{OUT_DIR / 'paper_features.parquet'}'"
    )

    results: dict[str, dict[str, list[dict[str, object]]]] = {}
    for col, max_year in WINDOWS.items():
        results[col] = {}
        for name, where in SAMPLES.items():
            logger.info("Computing %s / %s", col, name)
            results[col][name] = cohort_stats(con, col, max_year, where)

    out = OUT_DIR / "concentration_pilot.json"
    out.write_text(json.dumps(results, indent=2, default=float))
    logger.info("Wrote %s", out)

    for col in WINDOWS:
        for name in SAMPLES:
            print(f"\n== {col} / {name} ==")
            print(f"{'cohort':>6} {'n(M)':>7} {'uncit':>6} {'<5':>6} {'top1':>6} "
                  f"{'top10':>6} {'bot50':>6} {'t1fn':>6} {'gini':>5}")
            for r in results[col][name]:
                print(
                    f"{r['cohort']:>6} {r['n'] / 1e6:>7.2f} {r['uncited']:>6.1%} "
                    f"{r['lt5']:>6.1%} {r['top1']:>6.1%} {r['top10']:>6.1%} "
                    f"{r['bottom50']:>6.1%} {r['top1_fieldnorm']:>6.1%} "
                    f"{r['gini']:>5.3f}"
                )


if __name__ == "__main__":
    main()
