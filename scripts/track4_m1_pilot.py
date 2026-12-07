#!/usr/bin/env python3
"""Track 4 M1 pilot: how much of the frontier's knowledge base does a small core hold?

Keep only the top k% of earlier research articles (the "core") and ask what share
of later frontier papers' references still land inside it. If a 10% core holds
nearly all of them, the rest contributes little to the frontier; if the frontier
draws heavily on the tail, it does not.

Design (time-separated, leave-frontier-out by construction):

    eligible  DOI, >= 1 indexed reference, OpenAlex type 'article' (plus 'review'
              with --include-reviews), not paratext
    pool      eligible papers 1980-2008, ranked within (field, year) by 5-year
              citations (citing year - cited year in [0, 5]); the window closes by
              2013, so no frontier citation enters the ranking. Ties broken by
              hash(id). Papers 2009-2013 are in neither set.
    frontier  eligible papers 2014-2018 in the top 1% of their (field, year) by
              5-year citations
    control   the same number of other eligible 2014-2018 papers per (field, year),
              drawn by hash order: ordinary citers matched on field and year

M1(k) = share of a group's references into the pool that hit the top-k% core.
A random k% subset of the pool gives M1 = k in expectation; it is reported as a
reference line, not as the test. The test is frontier vs control: does the
frontier lean on the tail more or less than ordinary papers do?

Reads data/processed/track4/{paper_features,work_types}.parquet and the `edges`
and `p_all` tables of track4.duckdb; writes m1_pilot.json.

Usage:
    uv run python scripts/track4_m1_pilot.py [--include-reviews]
"""

from __future__ import annotations

import argparse
import json
import logging
import time
from pathlib import Path

import duckdb

from scigraph.utils.logging import setup_logging

logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = ROOT / "data" / "processed" / "track4"

POOL_YEARS = (1980, 2008)
CITER_YEARS = (2014, 2018)
FRONTIER_TOP = 0.01
KS = [0.01, 0.05, 0.10, 0.25, 0.50]


def parse_args() -> argparse.Namespace:
    """Parse CLI arguments."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--include-reviews", action="store_true")
    parser.add_argument("--memory-limit", default="32GB")
    parser.add_argument("--threads", type=int, default=48)
    return parser.parse_args()


def build_tables(con: duckdb.DuckDBPyConnection, types: list[str]) -> None:
    """Create eligible, pool, citers and refs tables."""
    feats = OUT_DIR / "paper_features.parquet"
    wtypes = OUT_DIR / "work_types.parquet"
    type_list = ", ".join(f"'{t}'" for t in types)

    t = time.time()
    con.execute(
        f"""
        CREATE TABLE elig AS
        SELECT f.id, f.year, coalesce(f.field, '?') AS field, f.indeg_5y
        FROM '{feats}' f JOIN '{wtypes}' w USING (id)
        WHERE f.has_doi AND f.outdeg >= 1 AND w.type IN ({type_list})
          AND NOT coalesce(w.is_paratext, FALSE)
        """
    )
    logger.info("eligible: %s rows (%.0fs)", _count(con, "elig"), time.time() - t)

    t = time.time()
    con.execute(
        f"""
        CREATE TABLE pool AS
        SELECT id,
               CAST((row_number() OVER w - 1) AS FLOAT) / count(*) OVER p AS pct,
               CAST((row_number() OVER r - 1) AS FLOAT) / count(*) OVER p AS rpct
        FROM elig
        WHERE year BETWEEN {POOL_YEARS[0]} AND {POOL_YEARS[1]}
        WINDOW p AS (PARTITION BY field, year),
               w AS (PARTITION BY field, year ORDER BY indeg_5y DESC, hash(id)),
               r AS (PARTITION BY field, year ORDER BY hash(id + 20261206))
        """
    )
    logger.info("pool: %s rows (%.0fs)", _count(con, "pool"), time.time() - t)

    t = time.time()
    con.execute(
        f"""
        CREATE TABLE citers AS
        WITH ranked AS (
            SELECT id, field, year,
                   CAST((row_number() OVER w - 1) AS FLOAT) / count(*) OVER p AS pct
            FROM elig
            WHERE year BETWEEN {CITER_YEARS[0]} AND {CITER_YEARS[1]}
            WINDOW p AS (PARTITION BY field, year),
                   w AS (PARTITION BY field, year ORDER BY indeg_5y DESC, hash(id))
        ),
        n_front AS (
            SELECT field, year, count(*) AS n FROM ranked
            WHERE pct < {FRONTIER_TOP} GROUP BY ALL
        ),
        ctrl AS (
            SELECT id, field, year,
                   row_number() OVER (PARTITION BY field, year ORDER BY hash(id + 7)) AS h
            FROM ranked WHERE pct >= {FRONTIER_TOP}
        )
        SELECT id, field, year, 'frontier' AS grp FROM ranked WHERE pct < {FRONTIER_TOP}
        UNION ALL
        SELECT c.id, c.field, c.year, 'control'
        FROM ctrl c JOIN n_front n USING (field, year) WHERE c.h <= n.n
        """
    )
    logger.info(
        "citers: %s",
        con.execute("SELECT grp, count(*) FROM citers GROUP BY 1 ORDER BY 1").fetchall(),
    )

    t = time.time()
    con.execute(
        f"""
        CREATE TABLE refs AS
        SELECT c.grp, c.field AS citing_field, e.citing, e.cited,
               p.pct, p.rpct, a.year AS cited_year
        FROM t4.edges e
        JOIN citers c ON e.citing = c.id
        LEFT JOIN pool p ON e.cited = p.id
        LEFT JOIN t4.p_all a ON e.cited = a.id
        """
    )
    logger.info("refs: %s rows (%.0fs)", _count(con, "refs"), time.time() - t)


def _count(con: duckdb.DuckDBPyConnection, table: str) -> int:
    row = con.execute(f"SELECT count(*) FROM {table}").fetchone()
    return int(row[0]) if row else 0


def summarize(con: duckdb.DuckDBPyConnection) -> dict[str, object]:
    """Compute M1 curves, destination split and per-field curves."""
    dest = con.execute(
        f"""
        SELECT grp,
               CASE WHEN pct IS NOT NULL THEN 'pool'
                    WHEN cited_year IS NULL THEN 'unknown_year'
                    WHEN cited_year < {POOL_YEARS[0]} THEN 'pre_pool'
                    WHEN cited_year <= {POOL_YEARS[1]} THEN 'pool_years_ineligible'
                    WHEN cited_year < {CITER_YEARS[0]} THEN 'gap_years'
                    ELSE 'contemporaneous' END AS dest,
               count(*) AS n
        FROM refs GROUP BY ALL ORDER BY ALL
        """
    ).fetchall()

    k_cols = ", ".join(
        f"avg((pct < {k})::INT) AS e{i}, avg((rpct < {k})::INT) AS r{i}"
        for i, k in enumerate(KS)
    )
    paper_cols = ", ".join(f"avg((pct < {k})::INT) AS s{i}" for i, k in enumerate(KS))
    mean_cols = ", ".join(f"avg(s{i}) AS m{i}" for i in range(len(KS)))

    def curves(group_by: str) -> list[dict[str, object]]:
        edge = con.execute(
            f"""
            SELECT grp{group_by}, count(*) AS n_refs, {k_cols}
            FROM refs WHERE pct IS NOT NULL GROUP BY ALL ORDER BY ALL
            """
        ).df()
        paper = con.execute(
            f"""
            WITH per AS (
                SELECT grp{group_by}, citing, {paper_cols}
                FROM refs WHERE pct IS NOT NULL GROUP BY ALL
            )
            SELECT grp{group_by}, count(*) AS n_papers, {mean_cols}
            FROM per GROUP BY ALL ORDER BY ALL
            """
        ).df()
        keys = ["grp"] + ([group_by.strip(", ")] if group_by else [])
        merged = edge.merge(paper, on=keys)
        out = []
        for _, row in merged.iterrows():
            rec: dict[str, object] = {k: row[k] for k in keys}
            rec["n_refs"] = int(row["n_refs"])
            rec["n_papers"] = int(row["n_papers"])
            rec["edge_share"] = {str(k): float(row[f"e{i}"]) for i, k in enumerate(KS)}
            rec["paper_mean"] = {str(k): float(row[f"m{i}"]) for i, k in enumerate(KS)}
            rec["random_core"] = {str(k): float(row[f"r{i}"]) for i, k in enumerate(KS)}
            out.append(rec)
        return out

    no_pool = con.execute(
        """
        SELECT grp, count(*) FILTER (WHERE n_pool = 0) * 1.0 / count(*)
        FROM (SELECT grp, citing, count(pct) AS n_pool FROM refs GROUP BY ALL)
        GROUP BY 1 ORDER BY 1
        """
    ).fetchall()

    return {
        "destinations": [{"grp": g, "dest": d, "n": int(n)} for g, d, n in dest],
        "share_citers_without_pool_refs": {g: float(s) for g, s in no_pool},
        "overall": curves(""),
        "by_field": curves(", citing_field"),
    }


def main() -> None:
    """Entry point."""
    args = parse_args()
    setup_logging("INFO")
    types = ["article", "review"] if args.include_reviews else ["article"]
    con = duckdb.connect()
    con.execute(f"SET memory_limit='{args.memory_limit}'; SET threads={args.threads}")
    con.execute(f"SET temp_directory='{OUT_DIR / 'duckdb_tmp'}'")
    con.execute(f"ATTACH '{OUT_DIR / 'track4.duckdb'}' AS t4 (READ_ONLY)")

    started = time.time()
    build_tables(con, types)
    result = summarize(con)
    result["config"] = {
        "types": types,
        "pool_years": POOL_YEARS,
        "citer_years": CITER_YEARS,
        "frontier_top": FRONTIER_TOP,
        "ks": KS,
        "rank_window": "citing year - cited year in [0, 5]",
    }
    suffix = "_with_reviews" if args.include_reviews else ""
    out = OUT_DIR / f"m1_pilot{suffix}.json"
    out.write_text(json.dumps(result, indent=2, default=str))
    logger.info("DONE in %.0f min: wrote %s", (time.time() - started) / 60, out)

    print(f"\n{'group':<9} {'refs(M)':>8} " + " ".join(f"{'k=' + str(k):>8}" for k in KS))
    for rec in result["overall"]:  # type: ignore[union-attr]
        e, r, m = rec["edge_share"], rec["random_core"], rec["paper_mean"]
        print(f"{rec['grp']:<9} {rec['n_refs'] / 1e6:>8.2f} "
              + " ".join(f"{e[str(k)]:>8.1%}" for k in KS) + "   (edge share)")
        print(f"{'':<9} {'':>8} " + " ".join(f"{m[str(k)]:>8.1%}" for k in KS)
              + "   (per-paper mean)")
        print(f"{'':<9} {'':>8} " + " ".join(f"{r[str(k)]:>8.1%}" for k in KS)
              + "   (random core)")


if __name__ == "__main__":
    main()
