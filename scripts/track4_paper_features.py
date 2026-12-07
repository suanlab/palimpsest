#!/usr/bin/env python3
"""Track 4: build the per-paper feature table for concentration-of-influence analysis.

Reads the OpenAlex graph snapshot (papers.parquet, citations.parquet) with DuckDB
and materialises one row per cohort paper:

    id, year, field, has_doi, outdeg, indeg_5y, indeg_10y, cited_by_count

`indeg_Ny` counts citations received from papers published within N years of the
cited paper (citing_year - cited_year in [0, N]), with citing years capped at
`--max-citing-year` so that the OpenAlex 2024 extraction artefact is excluded.

OpenAlex IDs ("W123") are mapped to BIGINT for the joins. The snapshot has no
work `type` column, so `outdeg` (number of indexed references) and `has_doi` are
kept for the "research article" proxy filter applied downstream.

Usage:
    uv run python scripts/track4_paper_features.py
"""

from __future__ import annotations

import argparse
import logging
import time
from pathlib import Path

import duckdb

from scigraph.utils.logging import setup_logging

logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parent.parent
GRAPH_DIR = ROOT / "data" / "processed" / "graph"
OUT_DIR = ROOT / "data" / "processed" / "track4"


def parse_args() -> argparse.Namespace:
    """Parse CLI arguments."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cohort-start", type=int, default=1980)
    parser.add_argument("--cohort-end", type=int, default=2018)
    parser.add_argument("--max-citing-year", type=int, default=2023)
    parser.add_argument("--memory-limit", default="36GB")
    parser.add_argument("--threads", type=int, default=48)
    parser.add_argument("--reuse-edges", action="store_true",
                        help="keep the existing edges table (already deduplicated)")
    return parser.parse_args()


def main() -> None:
    """Entry point."""
    args = parse_args()
    setup_logging("INFO")
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    tmp_dir = OUT_DIR / "duckdb_tmp"
    db_path = OUT_DIR / "track4.duckdb"

    con = duckdb.connect(str(db_path))
    con.execute(f"SET memory_limit='{args.memory_limit}'")
    con.execute(f"SET threads={args.threads}")
    con.execute(f"SET temp_directory='{tmp_dir}'")
    con.execute("SET preserve_insertion_order=false")

    papers = GRAPH_DIR / "papers.parquet"
    citations = GRAPH_DIR / "citations.parquet"
    max_cy = args.max_citing_year

    def step(name: str, sql: str) -> None:
        started = time.time()
        con.execute(sql)
        logger.info("%s done in %.0fs", name, time.time() - started)

    # papers.parquet repeats ~0.7M works as identical rows; DISTINCT keeps one so
    # that the joins below do not double those papers' outdeg and indeg.
    # All papers, slim projection with integer ids (needed for citing-year lookup).
    step(
        "p_all",
        f"""
        CREATE OR REPLACE TABLE p_all AS
        SELECT DISTINCT CAST(substr(openalex_id, 2) AS BIGINT) AS id,
               CAST(year AS SMALLINT) AS year
        FROM read_parquet('{papers}')
        WHERE openalex_id LIKE 'W%' AND year IS NOT NULL
        """,
    )
    # Cohort papers with descriptive attributes.
    step(
        "cohort",
        f"""
        CREATE OR REPLACE TABLE cohort AS
        SELECT DISTINCT CAST(substr(openalex_id, 2) AS BIGINT) AS id,
               CAST(year AS SMALLINT) AS year,
               primary_field_name AS field,
               doi IS NOT NULL AS has_doi,
               cited_by_count
        FROM read_parquet('{papers}')
        WHERE openalex_id LIKE 'W%'
          AND year BETWEEN {args.cohort_start} AND {args.cohort_end}
        """,
    )
    # Integer edge list, deduplicated, self-loops removed.
    if not args.reuse_edges:
        step(
            "edges",
            f"""
            CREATE OR REPLACE TABLE edges AS
            SELECT DISTINCT CAST(substr(citing_id, 2) AS BIGINT) AS citing,
                            CAST(substr(cited_id, 2) AS BIGINT) AS cited
            FROM read_parquet('{citations}')
            WHERE citing_id LIKE 'W%' AND cited_id LIKE 'W%' AND citing_id <> cited_id
            """,
        )
    step(
        "outdeg",
        """
        CREATE OR REPLACE TABLE outdeg AS
        SELECT e.citing AS id, count(*) AS outdeg
        FROM edges e JOIN cohort c ON e.citing = c.id
        GROUP BY e.citing
        """,
    )
    step(
        "indeg",
        f"""
        CREATE OR REPLACE TABLE indeg AS
        SELECT e.cited AS id,
               count(*) FILTER (WHERE pc.year - c.year BETWEEN 0 AND 5) AS indeg_5y,
               count(*) FILTER (WHERE pc.year - c.year BETWEEN 0 AND 10) AS indeg_10y
        FROM edges e
        JOIN cohort c ON e.cited = c.id
        JOIN p_all pc ON e.citing = pc.id
        WHERE pc.year <= {max_cy}
        GROUP BY e.cited
        """,
    )
    out = OUT_DIR / "paper_features.parquet"
    step(
        "features",
        f"""
        COPY (
            SELECT c.id, c.year, c.field, c.has_doi, c.cited_by_count,
                   coalesce(o.outdeg, 0) AS outdeg,
                   coalesce(i.indeg_5y, 0) AS indeg_5y,
                   coalesce(i.indeg_10y, 0) AS indeg_10y
            FROM cohort c
            LEFT JOIN outdeg o USING (id)
            LEFT JOIN indeg i USING (id)
        ) TO '{out}' (FORMAT parquet, COMPRESSION zstd)
        """,
    )
    n = con.execute(f"SELECT count(*) FROM '{out}'").fetchone()
    logger.info("Wrote %s rows to %s", n[0] if n else "?", out)


if __name__ == "__main__":
    main()
