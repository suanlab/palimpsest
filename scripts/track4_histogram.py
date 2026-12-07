#!/usr/bin/env python3
"""Track 4: persist (window, sample, field, year, citations) histograms.

Every cohort-level concentration statistic in Track 4 can be computed exactly
from these histograms, so follow-up analyses never rescan paper_features.parquet.

Samples are nested: all > doi (has DOI) > article (DOI, >=1 indexed reference)
> article_strict (DOI, >=10 indexed references).

When work_types.parquet (track4_work_types.py) exists, each row also carries
`oa_type`: the OpenAlex work type ('article', 'review', ...; 'paratext' when
is_paratext; '?' when the work is missing from the raw snapshot).

Usage:
    uv run python scripts/track4_histogram.py
"""

from __future__ import annotations

import argparse
import logging
from pathlib import Path

import duckdb

from scigraph.utils.logging import setup_logging

logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = ROOT / "data" / "processed" / "track4"


def parse_args() -> argparse.Namespace:
    """Parse CLI arguments."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--memory-limit", default="36GB")
    parser.add_argument("--threads", type=int, default=48)
    return parser.parse_args()


def main() -> None:
    """Entry point."""
    args = parse_args()
    setup_logging("INFO")
    con = duckdb.connect()
    con.execute(f"SET memory_limit='{args.memory_limit}'; SET threads={args.threads}")
    con.execute(f"SET temp_directory='{OUT_DIR / 'duckdb_tmp'}'")
    con.execute("SET preserve_insertion_order=false")
    feats = OUT_DIR / "paper_features.parquet"
    out = OUT_DIR / "citation_histogram.parquet"
    types = OUT_DIR / "work_types.parquet"
    if types.exists():
        type_expr = "CASE WHEN t.is_paratext THEN 'paratext' ELSE coalesce(t.type, '?') END"
        join = f"LEFT JOIN '{types}' t USING (id)"
    else:
        type_expr, join = "'?'", ""
    con.execute(
        f"""
        COPY (
            WITH f AS (
                SELECT coalesce(field, '?') AS field, year,
                       CASE WHEN has_doi AND outdeg >= 10 THEN 3
                            WHEN has_doi AND outdeg >= 1 THEN 2
                            WHEN has_doi THEN 1 ELSE 0 END AS level,
                       {type_expr} AS oa_type,
                       indeg_5y, indeg_10y
                FROM '{feats}' {join}
            )
            SELECT 'indeg_10y' AS window, level, oa_type, field, year, indeg_10y AS c,
                   count(*) AS k
            FROM f WHERE year <= 2013 GROUP BY ALL
            UNION ALL
            SELECT 'indeg_5y', level, oa_type, field, year, indeg_5y, count(*)
            FROM f WHERE year <= 2018 GROUP BY ALL
        ) TO '{out}' (FORMAT parquet)
        """
    )
    n = con.execute(f"SELECT count(*), sum(k) FROM '{out}'").fetchone()
    logger.info("Wrote %s histogram rows covering %s paper-windows to %s", *n, out)


if __name__ == "__main__":
    main()
