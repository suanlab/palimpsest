#!/usr/bin/env python3
"""Track 4: extract OpenAlex work type for every work in the raw snapshot.

The Parquet graph snapshot has no `type` column, so Track 4 had to approximate
"research article" with DOI + references. This reads the raw OpenAlex works
JSONL (gzip, on the NAS) and writes one row per work:

    id (BIGINT, "W123" -> 123), type, is_paratext, publication_year

A work can appear in several updated_date partitions; the merge keeps the
record from the newest one. Each input file becomes one small Parquet part under `--parts-dir`, so an
interrupted run resumes where it stopped; the parts are then merged into
data/processed/track4/work_types.parquet.

Usage:
    uv run python scripts/track4_work_types.py [--workers 12]
"""

from __future__ import annotations

import argparse
import logging
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

import duckdb

from scigraph.utils.logging import setup_logging

logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = ROOT / "data" / "processed" / "track4"
DEFAULT_INPUT = Path("/mnt/nas/research_backup/raw/openalex/works")


def parse_args() -> argparse.Namespace:
    """Parse CLI arguments."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-root", type=Path, default=DEFAULT_INPUT)
    parser.add_argument("--parts-dir", type=Path, default=OUT_DIR / "work_types_parts")
    parser.add_argument("--workers", type=int, default=12)
    return parser.parse_args()


def extract_one(src: Path, dst: Path) -> int:
    """Project one gzip JSONL file to (id, type, is_paratext, year) Parquet."""
    tmp = dst.with_suffix(".tmp")
    con = duckdb.connect()
    con.execute("SET threads=2")
    con.execute(
        f"""
        COPY (
            SELECT CAST(substr(id, 23) AS BIGINT) AS id, type, is_paratext,
                   CAST(publication_year AS SMALLINT) AS publication_year,
                   '{src.parent.name.split("=")[1]}' AS updated_date
            FROM read_ndjson('{src}',
                columns={{id:'VARCHAR', type:'VARCHAR', is_paratext:'BOOLEAN',
                          publication_year:'BIGINT'}},
                compression='gzip', maximum_object_size=67108864)
            WHERE id LIKE 'https://openalex.org/W%'
        ) TO '{tmp}' (FORMAT parquet, COMPRESSION zstd)
        """
    )
    n = con.execute(f"SELECT count(*) FROM read_parquet('{tmp}')").fetchone()
    tmp.rename(dst)
    return n[0] if n else 0


def main() -> None:
    """Entry point."""
    args = parse_args()
    setup_logging("INFO")
    args.parts_dir.mkdir(parents=True, exist_ok=True)

    files = sorted(args.input_root.glob("updated_date=*/*.gz"))
    jobs = []
    for src in files:
        name = f"{src.parent.name.split('=')[1]}_{src.name.removesuffix('.gz')}.parquet"
        dst = args.parts_dir / name
        if not dst.exists():
            jobs.append((src, dst))
    logger.info("%d input files, %d already done, %d to go", len(files),
                len(files) - len(jobs), len(jobs))

    started, done, rows = time.time(), 0, 0
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        futures = {pool.submit(extract_one, s, d): s for s, d in jobs}
        for fut in as_completed(futures):
            rows += fut.result()
            done += 1
            if done % 25 == 0 or done == len(jobs):
                elapsed = time.time() - started
                eta = elapsed / done * (len(jobs) - done)
                logger.info("progress %d/%d files, %d rows, eta %.0f min",
                            done, len(jobs), rows, eta / 60)

    out = OUT_DIR / "work_types.parquet"
    con = duckdb.connect()
    con.execute("SET memory_limit='24GB'; SET threads=32")
    con.execute(
        f"""
        COPY (
            SELECT id,
                   arg_max(type, updated_date) AS type,
                   arg_max(is_paratext, updated_date) AS is_paratext,
                   arg_max(publication_year, updated_date) AS publication_year
            FROM '{args.parts_dir}/*.parquet' GROUP BY id
        ) TO '{out}' (FORMAT parquet, COMPRESSION zstd)
        """
    )
    total = con.execute(f"SELECT count(*) FROM '{out}'").fetchone()
    logger.info("DONE: wrote %s distinct works to %s", total[0] if total else "?", out)


if __name__ == "__main__":
    main()
