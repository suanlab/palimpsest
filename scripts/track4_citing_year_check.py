#!/usr/bin/env python3
"""Track 4: describe citing records by publication year, to document the 2023 cap.

All citation windows in Track 4 close by 2023, and citing years are capped at 2023.
This script reports what the snapshot holds on the citing side for 2010-2026:

    works          records per publication year
    citing         records with >= 1 indexed reference, and their edges
    citing_types   the same for 2021-2025, by OpenAlex work type
    doi_articles   articles (not paratext, with DOI): count, share with >= 1
                   indexed reference, and total references

Reads track4.duckdb (p_all, edges), work_types.parquet and the graph
papers.parquet (for DOI). Writes data/processed/track4/citing_year_check.json.

Usage:
    uv run python scripts/track4_citing_year_check.py [--memory-limit 14GB]
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import duckdb

ROOT = Path(__file__).resolve().parent.parent
T4 = ROOT / "data" / "processed" / "track4"
PAPERS = ROOT / "data" / "processed" / "graph" / "papers.parquet"
TYPES = T4 / "work_types.parquet"
OUT = T4 / "citing_year_check.json"
OUTDEG = "o AS (SELECT citing, count(*) AS k FROM edges GROUP BY citing)"


def parse_args() -> argparse.Namespace:
    """Parse CLI arguments."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--memory-limit", default="14GB")
    parser.add_argument("--threads", type=int, default=16)
    return parser.parse_args()


def rows(con: duckdb.DuckDBPyConnection, sql: str) -> list[dict]:
    """Run a query and return its rows as dicts."""
    rel = con.sql(sql)
    return [dict(zip(rel.columns, r, strict=True)) for r in rel.fetchall()]


def main() -> None:
    """Tabulate citing records by year and write the JSON."""
    args = parse_args()
    con = duckdb.connect(str(T4 / "track4.duckdb"), read_only=True)
    con.execute(f"SET memory_limit='{args.memory_limit}'")
    con.execute(f"SET threads={args.threads}")
    con.execute(f"SET temp_directory='{T4 / 'duckdb_tmp'}'")
    con.execute("SET preserve_insertion_order=false")

    res = {
        "works": rows(con, """
            SELECT year, count(*) AS n FROM p_all
            WHERE year BETWEEN 2010 AND 2026 GROUP BY 1 ORDER BY 1"""),
        "citing": rows(con, f"""
            WITH {OUTDEG}
            SELECT p.year, count(*) AS citing_papers, sum(o.k) AS edges
            FROM o JOIN p_all p ON p.id = o.citing
            WHERE p.year BETWEEN 2010 AND 2026 GROUP BY 1 ORDER BY 1"""),
        "citing_types": rows(con, f"""
            WITH {OUTDEG}
            SELECT p.year, coalesce(w.type, 'unknown') AS type,
                   count(*) AS citing_papers, sum(o.k) AS edges
            FROM o JOIN p_all p ON p.id = o.citing
            LEFT JOIN read_parquet('{TYPES}') w ON w.id = o.citing
            WHERE p.year BETWEEN 2021 AND 2025 GROUP BY ALL ORDER BY 1, 3 DESC"""),
        "doi_articles": rows(con, f"""
            WITH d AS (SELECT DISTINCT CAST(substr(openalex_id, 2) AS BIGINT) AS id,
                              CAST(year AS SMALLINT) AS year
                       FROM read_parquet('{PAPERS}')
                       WHERE openalex_id LIKE 'W%' AND doi IS NOT NULL
                         AND year BETWEEN 2010 AND 2026),
                 a AS (SELECT d.* FROM d JOIN read_parquet('{TYPES}') w ON w.id = d.id
                       WHERE w.type = 'article' AND NOT coalesce(w.is_paratext, false)),
                 {OUTDEG}
            SELECT a.year, count(*) AS n, count(o.citing) AS n_with_ref,
                   sum(coalesce(o.k, 0)) AS refs
            FROM a LEFT JOIN o ON o.citing = a.id GROUP BY 1 ORDER BY 1"""),
    }
    OUT.write_text(json.dumps(res, indent=1))
    print(f"wrote {OUT}")
    for r in res["doi_articles"]:
        print(f"{r['year']}: DOI articles {r['n']:,}, with ref {r['n_with_ref'] / r['n']:.1%}")
    for r in res["citing_types"]:
        if r["type"] == "dataset":
            print(f"{r['year']}: dataset citing records {r['citing_papers']:,}, edges {r['edges']:,}")


if __name__ == "__main__":
    main()
