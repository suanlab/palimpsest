#!/usr/bin/env python3
"""Track 4 pilot: how concentrated is citation influence, and is it changing?

Reads data/processed/track4/citation_histogram.parquet (track4_histogram.py: exact
(window, sample level, OpenAlex type, field, year, citations) counts) and reports,
per 5-year publication cohort and sample:

    all               every OpenAlex work in the cohort
    doi               works with a DOI
    proxy_article     DOI and >= 1 indexed reference (the pre-type proxy)
    type_article      OpenAlex type 'article', not paratext
    type_article_doi  ... with a DOI
    main              ... with a DOI and >= 1 indexed reference: the eligible set of
                      the M1-M3 analyses
    main_strict       ... with >= 10 indexed references

the share of uncited works, works with < 5 citations, the citation share held by
the top 1% / top 10% / bottom 50%, and the Gini coefficient, using a fixed
citation window (10 years for cohorts <= 2013, 5 years up to 2018) so that
cohorts are comparable. A field-normalised variant ranks papers within
(field, year) before taking the top 1%. For `main` it also reports the same
statistics per field and without Computer Science.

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
    "doi": "level >= 1",
    "proxy_article": "level >= 2",
    "type_article": "oa_type = 'article'",
    "type_article_doi": "oa_type = 'article' AND level >= 1",
    "main": "oa_type = 'article' AND level >= 2",
    "main_strict": "oa_type = 'article' AND level = 3",
}
MAIN = SAMPLES["main"]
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

    Collapses the stored histogram to (field, year, citations) in DuckDB, then
    computes exact statistics in pandas; no per-paper window functions are needed.
    """
    hist = con.execute(
        f"""
        SELECT field, year, c, sum(k) AS k
        FROM hist WHERE "window" = '{col}' AND year <= {max_year} AND {where}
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


def field_trends(
    con: duckdb.DuckDBPyConnection, col: str, max_year: int
) -> dict[str, list[dict[str, object]]]:
    """Per-field cohort statistics for the main sample."""
    hist = con.execute(
        f"""
        SELECT field, year - (year - 1980) % 5 AS cohort, c, sum(k) AS k
        FROM hist WHERE "window" = '{col}' AND year <= {max_year} AND {MAIN}
        GROUP BY ALL
        """
    ).df()
    return {
        str(field): [
            {"cohort": int(cohort), **_group_stats(h[["c", "k"]])}
            for cohort, h in g.groupby("cohort")
        ]
        for field, g in hist.groupby("field")
    }


def main() -> None:
    """Entry point."""
    args = parse_args()
    setup_logging("INFO")
    con = duckdb.connect()
    con.execute(f"SET memory_limit='{args.memory_limit}'")
    con.execute(f"SET threads={args.threads}")
    con.execute(f"SET temp_directory='{OUT_DIR / 'duckdb_tmp'}'")
    con.execute(
        f"CREATE TABLE hist AS SELECT * FROM '{OUT_DIR / 'citation_histogram.parquet'}'"
    )

    results: dict[str, dict[str, object]] = {}
    for col, max_year in WINDOWS.items():
        results[col] = {}
        for name, where in SAMPLES.items():
            logger.info("Computing %s / %s", col, name)
            results[col][name] = cohort_stats(con, col, max_year, where)
        results[col]["main_excl_cs"] = cohort_stats(
            con, col, max_year, f"{MAIN} AND field <> 'Computer Science'"
        )
        results[col]["main_by_field"] = field_trends(con, col, max_year)

    out = OUT_DIR / "concentration_pilot.json"
    out.write_text(json.dumps(results, indent=2, default=float))
    logger.info("Wrote %s", out)

    for col in WINDOWS:
        for name in [*SAMPLES, "main_excl_cs"]:
            print(f"\n== {col} / {name} ==")
            print(f"{'cohort':>6} {'n(M)':>7} {'uncit':>6} {'<5':>6} {'top1':>6} "
                  f"{'top10':>6} {'bot50':>6} {'t1fn':>6} {'gini':>5}")
            for r in results[col][name]:  # type: ignore[union-attr]
                print(
                    f"{r['cohort']:>6} {r['n'] / 1e6:>7.2f} {r['uncited']:>6.1%} "
                    f"{r['lt5']:>6.1%} {r['top1']:>6.1%} {r['top10']:>6.1%} "
                    f"{r['bottom50']:>6.1%} {r['top1_fieldnorm']:>6.1%} "
                    f"{r['gini']:>5.3f}"
                )


if __name__ == "__main__":
    main()
