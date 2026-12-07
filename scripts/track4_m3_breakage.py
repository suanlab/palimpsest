#!/usr/bin/env python3
"""Track 4 M3: if the tail were deleted, would the frontier lose its routes to the core?

M1/M2 showed the tail is a small share of what the frontier cites and of its
two-step ancestry. M3 asks the structural question: how much of a citing paper's
two-step connection to the 1980-2008 core runs *only* through tail papers? Remove
intermediates by rank and count which (citer, pool ancestor) pairs keep at least
one path (direct citation, or via a surviving intermediate).

Sample: the M2 groups (frontier, control_matched, control_fy) read from
m2_citers.parquet, so results line up with M2. Citers themselves are never removed.

Ranks:
    pool (targets)   as M1/M2: eligible articles 1980-2008, pct within field x year
                     by 5-year citations; core = pct < 0.10.
    intermediates    eligible articles AND reviews 1980-2018, same ordering (reviews
                     are literature too, and the obvious bridges; this departs from
                     M1's article-only set). Hop-1 papers outside this set (no DOI,
                     other types, other years) are "unranked": never removed in the
                     main scenarios, removed in the `tail_lb` lower bound.

Scenarios, each at removed fraction q of ranked intermediates:
    tail     remove the bottom q (pct >= 1 - q)
    top      remove the top q (pct < q)
    random   remove a random q (hash rank): the null
    tail_lb  tail, with unranked intermediates also removed
    comb_*   remove the bottom q of the literature as targets AND intermediates
             (comb_random: a random q of both)

Survival is reported per ancestor band (pool core top 10%, top 50%, all) as a
pooled per-citer share with Poisson-bootstrap CIs over citers. Because tail papers
carry fewer pool links, `removed_pool_outdeg` reports the mean pool references of
the intermediates each scenario removes, per citer-reference.

Also extends M1 to every reference year: share of a citer's ranked references
(1980-2018) in the tail, split by the cited paper's period.

Leakage: 2009-2013 intermediates helped define the pool rank (M2: <= 4.8% of core
indeg_5y, symmetric); 2014-2018 intermediates' ranks include the sampled citers'
own citations (+1 each).

Writes data/processed/track4/m3_breakage.json and m3_citers.parquet.

Usage:
    uv run python scripts/track4_m3_breakage.py --memory-limit 12GB --threads 32
"""

from __future__ import annotations

import argparse
import json
import logging
import time
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

from scigraph.utils.logging import setup_logging

logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = ROOT / "data" / "processed" / "track4"

POOL_YEARS = (1980, 2008)
MID_YEARS = (1980, 2018)
QS = [0.10, 0.25, 0.50, 0.75, 0.90]
BANDS = {"core10": "p.pct < 0.10", "top50": "p.pct < 0.50", "all": "TRUE"}
GROUPS = ["frontier", "control_matched", "control_fy"]
CONTROLS = GROUPS[1:]
BOOT_CHUNK = 50
BOOT_SEED = 20261207


def parse_args() -> argparse.Namespace:
    """Parse CLI arguments."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--memory-limit", default="12GB")
    parser.add_argument("--threads", type=int, default=32)
    parser.add_argument("--boot", type=int, default=1000)
    return parser.parse_args()


def step(con: duckdb.DuckDBPyConnection, name: str, sql: str) -> None:
    """Run one CREATE TABLE statement and log its size and time."""
    t = time.time()
    con.execute(sql)
    row = con.execute(f"SELECT count(*) FROM {name}").fetchone()
    logger.info("%s: %s rows (%.0fs)", name, row[0] if row else 0, time.time() - t)


def rank_table(
    con: duckdb.DuckDBPyConnection, name: str, types: str, years: tuple[int, int]
) -> None:
    """Rank eligible papers within field x year by 5-year citations (pct) and at random (rpct).

    Built one publication year at a time: ranks are within (field, year) anyway, and a
    single window over ~50M rows does not fit the shared host's memory.
    """
    feats = OUT_DIR / "paper_features.parquet"
    wtypes = OUT_DIR / "work_types.parquet"
    t = time.time()
    con.execute(f"CREATE TABLE {name} (id BIGINT, year SMALLINT, pct FLOAT, rpct FLOAT)")
    for year in range(years[0], years[1] + 1):
        con.execute(f"""
            INSERT INTO {name}
            SELECT id, year,
                   CAST((row_number() OVER w - 1) AS FLOAT) / count(*) OVER p,
                   CAST((row_number() OVER r - 1) AS FLOAT) / count(*) OVER p
            FROM (
                SELECT f.id, f.year, coalesce(f.field, '?') AS field, f.indeg_5y
                FROM '{feats}' f JOIN '{wtypes}' w USING (id)
                WHERE f.has_doi AND f.outdeg >= 1 AND w.type IN ({types})
                  AND NOT coalesce(w.is_paratext, FALSE) AND f.year = {year}
            )
            WINDOW p AS (PARTITION BY field),
                   w AS (PARTITION BY field ORDER BY indeg_5y DESC, hash(id)),
                   r AS (PARTITION BY field ORDER BY hash(id + 20261206))
        """)
    row = con.execute(f"SELECT count(*) FROM {name}").fetchone()
    logger.info("%s: %s rows (%.0fs)", name, row[0] if row else 0, time.time() - t)


def build(con: duckdb.DuckDBPyConnection) -> None:
    """Create ranks, the M2 sample, hop tables and per-pair best intermediates."""
    rank_table(con, "pool", "'article'", POOL_YEARS)
    rank_table(con, "mrank", "'article', 'review'", MID_YEARS)
    step(con, "cit", f"""
        CREATE TABLE cit AS
        SELECT grp, id, s, outdeg FROM '{OUT_DIR / "m2_citers.parquet"}'
    """)
    step(con, "h1", """
        CREATE TABLE h1 AS
        SELECT DISTINCT e.citing AS citer, e.cited AS mid
        FROM t4.edges e SEMI JOIN cit c ON e.citing = c.id
    """)
    step(con, "h2", """
        CREATE TABLE h2 AS
        SELECT e.citing AS mid, e.cited
        FROM t4.edges e
        SEMI JOIN (SELECT DISTINCT mid FROM h1) m ON e.citing = m.mid
        SEMI JOIN pool p ON e.cited = p.id
    """)
    step(con, "mids", """
        CREATE TABLE mids AS
        SELECT m.mid, r.pct, r.rpct, coalesce(o.n_pool_out, 0) AS n_pool_out
        FROM (SELECT DISTINCT mid FROM h1) m
        LEFT JOIN mrank r ON r.id = m.mid
        LEFT JOIN (SELECT mid, count(*) AS n_pool_out FROM h2 GROUP BY 1) o USING (mid)
    """)
    # Best intermediate per (citer, ancestor) under each removal order. Sentinels:
    # an unranked intermediate survives every main scenario (-1 for min, 2 for max).
    step(con, "pairs", """
        CREATE TABLE pairs AS
        WITH ind AS (
            SELECT h1.citer, h2.cited,
                   min(coalesce(m.pct, -1)) AS min_p,
                   max(coalesce(m.pct, 2)) AS max_p,
                   min(coalesce(m.rpct, -1)) AS min_r,
                   min(m.pct) AS min_p_ranked
            FROM h1 JOIN h2 USING (mid) JOIN mids m USING (mid)
            GROUP BY ALL
        ),
        dir AS (SELECT citer, mid AS cited FROM h1 SEMI JOIN pool p ON h1.mid = p.id)
        SELECT coalesce(i.citer, d.citer) AS citer, coalesce(i.cited, d.cited) AS cited,
               d.citer IS NOT NULL AS direct,
               i.min_p, i.max_p, i.min_r, i.min_p_ranked
        FROM ind i FULL JOIN dir d ON i.citer = d.citer AND i.cited = d.cited
    """)


def survive_conditions(q: float) -> dict[str, str]:
    """SQL predicate, per scenario, for a pair surviving removal of fraction q."""
    keep = 1 - q
    return {
        "tail": f"a.direct OR a.min_p < {keep}",
        "top": f"a.direct OR a.max_p >= {q}",
        "random": f"a.direct OR a.min_r < {keep}",
        "tail_lb": f"a.direct OR a.min_p_ranked < {keep}",
        "comb_tail": f"p.pct < {keep} AND (a.direct OR a.min_p < {keep})",
        "comb_random": f"p.rpct < {keep} AND (a.direct OR a.min_r < {keep})",
    }


def per_citer(con: duckdb.DuckDBPyConnection) -> pd.DataFrame:
    """One row per (group, citer): ancestor counts, survivors, and reference ranks."""
    cols = [f"count(*) FILTER (WHERE {cond}) AS n_{b}" for b, cond in BANDS.items()]
    for qi, q in enumerate(QS):
        for sc, cond in survive_conditions(q).items():
            bands = {"all": "TRUE"} if sc.startswith("comb") else BANDS
            cols += [
                f"count(*) FILTER (WHERE ({bc}) AND ({cond})) AS s_{sc}_{b}_{qi}"
                for b, bc in bands.items()
            ]
    anc = con.execute(f"""
        SELECT a.citer AS id, {", ".join(cols)}
        FROM pairs a JOIN pool p ON a.cited = p.id
        GROUP BY 1
    """).df()

    ref_cols = ["count(*) AS r_all", "count(m.pct) AS r_ranked",
                "count(*) FILTER (WHERE m.pct >= 0.5) AS r_tail"]
    periods = {"pool": "y.year <= 2008", "gap": "y.year BETWEEN 2009 AND 2013",
               "contemp": "y.year >= 2014"}
    for name, cond in periods.items():
        ref_cols += [
            f"count(m.pct) FILTER (WHERE {cond}) AS r_ranked_{name}",
            f"count(*) FILTER (WHERE m.pct >= 0.5 AND {cond}) AS r_tail_{name}",
        ]
    for qi, q in enumerate(QS):
        for sc, col in (("tail", "pct"), ("random", "rpct")):
            ref_cols += [
                f"count(*) FILTER (WHERE m.{col} >= {1 - q}) AS x_{sc}_{qi}",
                f"sum(m.n_pool_out) FILTER (WHERE m.{col} >= {1 - q}) AS o_{sc}_{qi}",
            ]
    refs = con.execute(f"""
        SELECT h1.citer AS id, {", ".join(ref_cols)}
        FROM h1 JOIN mids m USING (mid)
        LEFT JOIN t4.p_all y ON y.id = h1.mid
        GROUP BY 1
    """).df()

    cit = con.execute("SELECT grp, id, s, outdeg FROM cit").df()
    df = cit.merge(anc, on="id", how="left").merge(refs, on="id", how="left")
    num = [c for c in df.columns if c not in ("grp", "id", "s", "outdeg")]
    df[num] = df[num].fillna(0).astype(float)
    return df


def stat_specs() -> list[tuple[str, str, str]]:
    """(name, numerator column, denominator column) for every pooled ratio."""
    specs = []
    for qi, q in enumerate(QS):
        for sc in survive_conditions(q):
            bands = ["all"] if sc.startswith("comb") else list(BANDS)
            specs += [(f"survive_{sc}_{b}@{q}", f"s_{sc}_{b}_{qi}", f"n_{b}") for b in bands]
        for sc in ("tail", "random"):
            specs += [
                (f"removed_pool_outdeg_{sc}@{q}", f"o_{sc}_{qi}", f"x_{sc}_{qi}"),
                (f"removed_ref_share_{sc}@{q}", f"x_{sc}_{qi}", "r_ranked"),
                # Core ancestors reachable only through the removed references, per
                # removed reference and per removed pool link: is a tail reference,
                # when cited, a unique bridge?
                (f"core_lost_per_removed_ref_{sc}@{q}", f"l_{sc}_{qi}", f"x_{sc}_{qi}"),
                (f"core_lost_per_removed_pool_link_{sc}@{q}", f"l_{sc}_{qi}", f"o_{sc}_{qi}"),
            ]
    specs += [
        ("refs_unranked_share", "r_unranked", "r_all"),
        ("refs_tail_share", "r_tail", "r_ranked"),
        *[(f"refs_tail_share_{p}", f"r_tail_{p}", f"r_ranked_{p}")
          for p in ("pool", "gap", "contemp")],
    ]
    return specs


def summarize(df: pd.DataFrame, n_boot: int) -> dict[str, object]:
    """Pooled ratios with bootstrap CIs per group and frontier-minus-control diffs."""
    derived = {"r_unranked": df["r_all"] - df["r_ranked"]}
    for qi in range(len(QS)):
        for sc in ("tail", "random"):
            derived[f"l_{sc}_{qi}"] = df["n_core10"] - df[f"s_{sc}_core10_{qi}"]
    df = pd.concat([df, pd.DataFrame(derived)], axis=1)
    specs = stat_specs()
    rng = np.random.default_rng(BOOT_SEED)

    def ratios(sub: pd.DataFrame, w: np.ndarray) -> np.ndarray:
        return np.stack(
            [(w @ sub[n].to_numpy()) / (w @ sub[d].to_numpy()) for _, n, d in specs], axis=1
        )

    est, boot = {}, {}
    for g in GROUPS:
        sub = df[df["grp"] == g]
        est[g] = ratios(sub, np.ones((1, len(sub))))[0]
        boot[g] = np.concatenate([
            ratios(sub, rng.poisson(1.0, size=(min(BOOT_CHUNK, n_boot - b), len(sub))))
            for b in range(0, n_boot, BOOT_CHUNK)
        ])

    def table(point: np.ndarray, b: np.ndarray) -> dict[str, dict[str, float]]:
        lo, hi = np.nanquantile(b, [0.025, 0.975], axis=0)
        return {name: {"est": float(point[i]), "lo": float(lo[i]), "hi": float(hi[i])}
                for i, (name, _, _) in enumerate(specs)}

    out: dict[str, object] = {
        g: {"n_papers": int((df["grp"] == g).sum()), **table(est[g], boot[g])} for g in GROUPS
    }
    for c in CONTROLS:
        out[f"frontier_minus_{c}"] = table(est["frontier"] - est[c], boot["frontier"] - boot[c])
    return out


def main() -> None:
    """Entry point."""
    args = parse_args()
    setup_logging("INFO")
    con = duckdb.connect()
    con.execute(f"SET memory_limit='{args.memory_limit}'; SET threads={args.threads}")
    con.execute(f"SET temp_directory='{OUT_DIR / 'duckdb_tmp'}'")
    con.execute("SET preserve_insertion_order=false")
    con.execute(f"ATTACH '{OUT_DIR / 'track4.duckdb'}' AS t4 (READ_ONLY)")

    started = time.time()
    build(con)
    df = per_citer(con)
    df.to_parquet(OUT_DIR / "m3_citers.parquet", index=False)
    # Release DuckDB's buffer pool before the bootstrap (see M2).
    con.close()

    result: dict[str, object] = {
        "config": {"pool_years": POOL_YEARS, "mid_years": MID_YEARS, "qs": QS,
                   "bands": BANDS, "boot": args.boot,
                   "mid_types": ["article", "review"], "pool_types": ["article"]},
        "summary": summarize(df, args.boot),
    }
    out = OUT_DIR / "m3_breakage.json"
    out.write_text(json.dumps(result, indent=2, default=str))
    logger.info("DONE in %.1f min: wrote %s", (time.time() - started) / 60, out)

    s = result["summary"]
    print(f"\n{'stat':<40}" + "".join(f"{g:>20}" for g in GROUPS))
    for name, _, _ in stat_specs():
        if "@" in name and not name.endswith(("@0.5", "@0.9")):
            continue
        fmt = ".2f" if "outdeg" in name or "per_removed_ref" in name else ".1%"
        cells = [f"{s[g][name]['est']:{fmt}} ±{(s[g][name]['hi'] - s[g][name]['lo']) / 2:{fmt}}"  # type: ignore[index]
                 for g in GROUPS]
        print(f"{name:<40}" + "".join(f"{c:>20}" for c in cells))


if __name__ == "__main__":
    main()
